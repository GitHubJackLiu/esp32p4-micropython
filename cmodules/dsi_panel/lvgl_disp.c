// dsi_panel 的 LVGL 适配层：把 LVGL 的 flush 直接接到 MIPI-DPI 面板。
//
// 设计原则（见 docs/ADR-001-display-architecture.md）：
//   * LVGL 核心在 C —— 800x800 RGB565 = 1.28 MB/帧，Python 逐像素不现实
//   * flush 也在 C —— 避免每帧多次跨界调用与内存拷贝
//   * Python 只负责 lv.init()、建控件、跑 lv.timer_handler()
//
// 本文件**总是**参与编译；未编入 LVGL 时主体被 #ifdef 关掉，只留两个桩实现，
// 保证 dsi_lvgl_deinit() / dsi_lvgl_init() 符号始终存在。
// 编译定义 DSI_PANEL_WITH_LVGL 由 cmodules/micropython.cmake 按需添加。

#include "dsi_internal.h"

// py/runtime.h 必须在 #ifdef 之外：未编入 LVGL 时的桩实现也要抛异常。
#include "py/runtime.h"

#ifdef DSI_PANEL_WITH_LVGL

#include "lvgl.h"

#include <string.h>

#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"

#define TAG "dsi.lvgl"

#define LVGL_HOR_RES 800
#define LVGL_VER_RES 800
#define LVGL_BUF_LINES_MIN 8
#define LVGL_BUF_LINES_DEFAULT 80   // 800x80x2 = 125 KB

static lv_display_t *s_disp = NULL;
static void *s_buf = NULL;
static int s_buf_lines = 0;

// ---- 双缓冲（FB_COUNT = 2）----
// s_fb[0..1] 由 DPI 驱动分配，各 1.28 MB 在 PSRAM，硬件逐帧扫描其中一块。
// 渲染流程：LVGL 画进内部 SRAM 的 s_buf -> 逐块拷进「后台」fb ->
// 帧末把后台 fb 的脏矩形指针交给驱动 -> 驱动回写 cache 并切换扫描缓冲。
// 这样「写」和「扫描」永远落在不同的 fb 上，不存在争用窗口。
static uint16_t *s_fb[2] = { NULL, NULL };
static int s_fb_back = 1;        // 下一帧写哪块；驱动初始扫描 fbs[0]，故从 1 开始
static bool s_bbox_valid = false;
static int s_bx0 = 0;
static int s_by0 = 0;
static int s_bx1 = 0;
static int s_by1 = 0;

#define FB_BYTES ((size_t)LVGL_HOR_RES * LVGL_VER_RES * sizeof(uint16_t))

// LVGL 时间基准：esp_timer 微秒 -> 毫秒
static uint32_t lv_tick_cb(void) {
    return (uint32_t)(esp_timer_get_time() / 1000);
}

// LVGL 渲染完一块后回调：area 是目标区域（闭区间），px_map 是紧凑 RGB565 数据。
// 注意 x2/y2 是闭区间，draw_bitmap 要的是开区间，所以 +1。
static void lv_flush_cb(lv_display_t *disp, const lv_area_t *area, uint8_t *px_map) {
    int x0 = area->x1;
    int y0 = area->y1;
    int x1 = area->x2 + 1;
    int y1 = area->y2 + 1;

    if (s_fb[1] != NULL) {
        // 双缓冲：拷进后台 fb（PSRAM），攒到本帧最后一块再一次性切过去。
        uint16_t *dst = s_fb[s_fb_back];
        const uint16_t *src = (const uint16_t *)px_map;
        int cols = x1 - x0;
        for (int y = y0; y < y1; y++) {
            memcpy(dst + (size_t)y * LVGL_HOR_RES + x0,
                   src + (size_t)(y - y0) * cols, (size_t)cols * 2);
        }

        if (!s_bbox_valid) {
            s_bx0 = x0; s_by0 = y0; s_bx1 = x1; s_by1 = y1;
            s_bbox_valid = true;
        } else {
            if (x0 < s_bx0) { s_bx0 = x0; }
            if (y0 < s_by0) { s_by0 = y0; }
            if (x1 > s_bx1) { s_bx1 = x1; }
            if (y1 > s_by1) { s_by1 = y1; }
        }

        if (lv_display_flush_is_last(disp)) {
            uint16_t *back = s_fb[s_fb_back];
            // 传「后台 fb + 脏矩形左上角偏移」，驱动走「指针在 fb 内」分支：
            // 只回写这段 cache 并把扫描切到这块 fb。偏移必须按行跨距算。
            uint16_t *sub = back + (size_t)s_by0 * LVGL_HOR_RES + s_bx0;
            esp_err_t err = dsi_draw_bitmap_sync(s_bx0, s_by0, s_bx1, s_by1, sub);
            if (err != ESP_OK) {
                ESP_LOGE(TAG, "[FAIL] fb switch (%d,%d)-(%d,%d) -> 0x%x",
                         s_bx0, s_by0, s_bx1, s_by1, (unsigned)err);
            }
            s_bbox_valid = false;
            s_fb_back = 1 - s_fb_back;
        }
    } else {
        esp_err_t err = dsi_draw_bitmap_sync(x0, y0, x1, y1, px_map);
        if (err != ESP_OK) {
            ESP_LOGE(TAG, "[FAIL] flush (%d,%d)-(%d,%d) -> 0x%x", x0, y0, x1, y1, (unsigned)err);
        }
    }
    // 必须无条件调用，否则 LVGL 认为显示总线永远忙，界面会卡死
    lv_display_flush_ready(disp);
}

mp_obj_t dsi_lvgl_init(size_t n_args, const mp_obj_t *args) {
    if (!dsi_panel_is_ready()) {
        mp_raise_msg(&mp_type_RuntimeError,
                     MP_ERROR_TEXT("call dsi_panel.init() first"));
    }
    if (!lv_is_initialized()) {
        mp_raise_msg(&mp_type_RuntimeError,
                     MP_ERROR_TEXT("call lv.init() first"));
    }

    int lines = (n_args > 0) ? mp_obj_get_int(args[0]) : LVGL_BUF_LINES_DEFAULT;
    if (lines < LVGL_BUF_LINES_MIN) {
        lines = LVGL_BUF_LINES_MIN;
    } else if (lines > LVGL_VER_RES) {
        lines = LVGL_VER_RES;
    }

    if (s_disp != NULL) {
        ESP_LOGW(TAG, "display already created, reuse it");
    } else {
        size_t bytes = (size_t)LVGL_HOR_RES * (size_t)lines * sizeof(uint16_t);

        // 必须放内部 SRAM，不能放 PSRAM。
        // DSI 是 video mode，硬件持续扫描这块内存往外送，CPU 不参与。
        // 写 flash 时 IDF 会关中断和 cache，PSRAM 随之不可访问；缓冲若在
        // PSRAM，DMA 立刻断流 -> 面板整屏青色（DSI underrun）。
        // 参照 C 工程：buff_spiram = false，800x50 缓冲在内部 DMA RAM。
        s_buf = heap_caps_malloc(bytes, MALLOC_CAP_INTERNAL);
        if (s_buf != NULL) {
            ESP_LOGI(TAG, "draw buffer %d lines, %d bytes @ %p (internal, free=%d)",
                     lines, (int)bytes, s_buf,
                     (int)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
        } else {
            ESP_LOGW(TAG, "internal alloc %d bytes failed (free=%d), fallback PSRAM",
                     (int)bytes, (int)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
            s_buf = heap_caps_malloc(bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
            if (s_buf == NULL) {
                ESP_LOGE(TAG, "[FAIL] PSRAM alloc %d bytes failed, free=%d", (int)bytes,
                         (int)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
                mp_raise_msg(&mp_type_MemoryError,
                             MP_ERROR_TEXT("LVGL draw buffer alloc failed"));
            }
            ESP_LOGW(TAG, "draw buffer in PSRAM, flash write will tear the panel");
        }
        s_buf_lines = lines;

        lv_tick_set_cb(lv_tick_cb);

        s_disp = lv_display_create(LVGL_HOR_RES, LVGL_VER_RES);
        if (s_disp == NULL) {
            heap_caps_free(s_buf);
            s_buf = NULL;
            mp_raise_msg(&mp_type_RuntimeError,
                         MP_ERROR_TEXT("lv_display_create failed"));
        }

        lv_display_set_color_format(s_disp, LV_COLOR_FORMAT_RGB565);
        lv_display_set_buffers(s_disp, s_buf, NULL, (uint32_t)bytes,
                               LV_DISPLAY_RENDER_MODE_PARTIAL);
        lv_display_set_flush_cb(s_disp, lv_flush_cb);

        // 取双缓冲：拿不到就自动退回单缓冲（flush_cb 按 s_fb[1] 是否为空分支）
        void *fb0 = NULL;
        void *fb1 = NULL;
        esp_err_t ferr = dsi_get_fbs(&fb0, &fb1);
        if (ferr == ESP_OK && fb0 != NULL && fb1 != NULL) {
            s_fb[0] = (uint16_t *)fb0;
            s_fb[1] = (uint16_t *)fb1;
            s_fb_back = 1;
            s_bbox_valid = false;
            // 清零避免首帧露出未初始化内存；随后强制整屏失效，
            // 保证第一帧就是全屏，两块 fb 内容一致。
            memset(s_fb[0], 0, FB_BYTES);
            memset(s_fb[1], 0, FB_BYTES);
            // 连做两次整屏刷新：第一帧画进 fb1，第二帧画进 fb0。
            // 两块 fb 各得一幅完整画面，之后每帧只画脏区也不会露出旧内容。
            // 全程走驱动自己的 cache 回写（切 fb 时按脏矩形 msync），
            // 所以不需要引 esp_cache.h（那会多一个 priv_requires 依赖）。
            lv_obj_invalidate(lv_screen_active());
            lv_refr_now(s_disp);
            lv_obj_invalidate(lv_screen_active());
            lv_refr_now(s_disp);
            ESP_LOGI(TAG, "dual fb: %p / %p, %.1f MB PSRAM",
                     (void *)s_fb[0], (void *)s_fb[1],
                     (double)(2.0 * FB_BYTES / (1024.0 * 1024.0)));
        } else {
            s_fb[0] = NULL;
            s_fb[1] = NULL;
            ESP_LOGW(TAG, "get_frame_buffer failed (0x%x), stay single fb",
                     (unsigned)ferr);
        }

        ESP_LOGI(TAG, "display created: %dx%d RGB565, partial render",
                 LVGL_HOR_RES, LVGL_VER_RES);
    }

    return dsi_make_lvgl_info_dict(LVGL_HOR_RES, LVGL_VER_RES, s_buf_lines);
}

void dsi_lvgl_deinit(void) {
    if (s_disp != NULL) {
        lv_display_delete(s_disp);
        s_disp = NULL;
    }
    if (s_buf != NULL) {
        heap_caps_free(s_buf);
        s_buf = NULL;
    }
    s_buf_lines = 0;
}

#else  // !DSI_PANEL_WITH_LVGL
//
// 未编入 LVGL 时仍需提供这两个符号：
//   - dsi_lvgl_deinit() 被 panel_release() 调用
//   - dsi_lvgl_init()   被模块表注册（注册动作在 mod_dsi_panel.c，无条件编译）
// 这里不能出现 MP_QSTR_xxx：qstr 提取器预处理时看不到 DSI_PANEL_WITH_LVGL，
// 收集不到就会报 undeclared。

void dsi_lvgl_deinit(void) {
}

mp_obj_t dsi_lvgl_init(size_t n_args, const mp_obj_t *args) {
    (void)n_args;
    (void)args;
    mp_raise_msg(&mp_type_RuntimeError,
                 MP_ERROR_TEXT("firmware was built without LVGL"));
}

#endif  // DSI_PANEL_WITH_LVGL
