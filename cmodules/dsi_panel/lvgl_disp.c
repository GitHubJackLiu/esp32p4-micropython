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
#define LVGL_BUF_LINES_DEFAULT 80   // 800x80x2 = 125 KB（仅单缓冲回退路径使用）

#define FB_BYTES ((size_t)LVGL_HOR_RES * LVGL_VER_RES * sizeof(uint16_t))

static lv_display_t *s_disp = NULL;
static void *s_buf = NULL;
static int s_buf_lines = 0;

// LVGL 时间基准：esp_timer 微秒 -> 毫秒
static uint32_t lv_tick_cb(void) {
    return (uint32_t)(esp_timer_get_time() / 1000);
}

// LVGL 渲染完一块后回调。
// DIRECT 模式下 px_map 指向「整块渲染 buffer 的起始」，area 是本次脏区；
// PARTIAL 回退时 px_map 是脏区的紧凑数据，area 同样有效。
// x2/y2 是闭区间，draw_bitmap 要开区间，所以 +1。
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
        // ---- 主路径：DIRECT 双缓冲，直接用 DPI 的两块帧缓冲 ----
        // LVGL 9 的 DIRECT 模式要求 draw buffer 与屏幕同尺寸；双缓冲时内部
        // 有 sync_areas 机制（lv_refr.c），每帧渲染前会把「本帧不重绘的区域」
        // 从正在显示的那块 lv_draw_buf_copy() 到即将渲染的那块，两块内容始终
        // 一致 —— 这正是自建双缓冲容易漏掉的一步，漏了就会出现画面回退、
        // 控件反复闪烁。flush 时只需把当前 buffer 指针交给驱动：驱动发现指针
        // 落在 fb 范围内，就只做 cache 回写并把扫描切到这块 fb，切换在 DMA
        // 帧边界生效，所以既不撕裂也不闪青。
        // DPI 的两块 fb 各 1.28 MB 在 PSRAM，直接当 draw buffer 用，
        // 同时省下内部 SRAM 那块 125 KB。
        void *fb0 = NULL;
        void *fb1 = NULL;
        esp_err_t ferr = dsi_get_fbs(&fb0, &fb1);

        lv_tick_set_cb(lv_tick_cb);

        s_disp = lv_display_create(LVGL_HOR_RES, LVGL_VER_RES);
        if (s_disp == NULL) {
            mp_raise_msg(&mp_type_RuntimeError,
                         MP_ERROR_TEXT("lv_display_create failed"));
        }
        lv_display_set_color_format(s_disp, LV_COLOR_FORMAT_RGB565);
        lv_display_set_flush_cb(s_disp, lv_flush_cb);

        if (ferr == ESP_OK && fb0 != NULL && fb1 != NULL) {
            // 两块的初始内容都清掉，首帧切换时不会露出未初始化内存
            memset(fb0, 0, FB_BYTES);
            memset(fb1, 0, FB_BYTES);

            s_buf = NULL;
            s_buf_lines = LVGL_VER_RES;
            lv_display_set_buffers(s_disp, fb0, fb1, (uint32_t)FB_BYTES,
                                   LV_DISPLAY_RENDER_MODE_DIRECT);
            ESP_LOGI(TAG, "direct double buffer: %p / %p, %d bytes each (PSRAM)",
                     fb0, fb1, (int)FB_BYTES);
        } else {
            // 回退：单缓冲 PARTIAL。拿不到两块 fb 时仍能正常显示，
            // 缓冲放内部 SRAM（PSRAM 缓冲会让 flash 写期间 DSI 断流，
            // 但 XIP 配置已在 sdkconfig 里解决 cache 问题，这里只是兜底）。
            size_t bytes = (size_t)LVGL_HOR_RES * (size_t)lines * sizeof(uint16_t);

            s_buf = heap_caps_malloc(bytes, MALLOC_CAP_INTERNAL);
            if (s_buf == NULL) {
                ESP_LOGW(TAG, "internal alloc %d bytes failed (free=%d), fallback PSRAM",
                         (int)bytes, (int)heap_caps_get_free_size(MALLOC_CAP_INTERNAL));
                s_buf = heap_caps_malloc(bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
            }
            if (s_buf == NULL) {
                lv_display_delete(s_disp);
                s_disp = NULL;
                mp_raise_msg(&mp_type_MemoryError,
                             MP_ERROR_TEXT("LVGL draw buffer alloc failed"));
            }
            s_buf_lines = lines;
            lv_display_set_buffers(s_disp, s_buf, NULL, (uint32_t)bytes,
                                   LV_DISPLAY_RENDER_MODE_PARTIAL);
            ESP_LOGW(TAG, "single fb fallback (get_fb=0x%x): %d lines @ %p",
                     (unsigned)ferr, lines, s_buf);
        }

        ESP_LOGI(TAG, "display created: %dx%d RGB565",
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
