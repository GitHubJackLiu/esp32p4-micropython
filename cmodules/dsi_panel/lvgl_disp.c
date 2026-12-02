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

    esp_err_t err = dsi_draw_bitmap_sync(x0, y0, x1, y1, px_map);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "[FAIL] flush (%d,%d)-(%d,%d) -> 0x%x", x0, y0, x1, y1, (unsigned)err);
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
