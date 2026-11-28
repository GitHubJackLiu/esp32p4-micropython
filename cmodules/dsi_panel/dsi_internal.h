// dsi_panel 内部接口：仅供本组件的多个 .c 互相调用，不对外暴露给 Python。
#pragma once

#include <stdbool.h>

#include "esp_err.h"
#include "py/obj.h"

// 带重试的 esp_lcd_panel_draw_bitmap。
// DPI 面板开了 use_dma2d，帧缓冲拷贝是异步的，连续调用会返回
// ESP_ERR_INVALID_STATE；本函数内部等 1ms 重试，上限 200ms。
// 详见 mod_dsi_panel.c 中该函数的实现注释。
esp_err_t dsi_draw_bitmap_sync(int x0, int y0, int x1, int y1, const void *buf);

// 面板是否已完成 init()
bool dsi_panel_is_ready(void);

// 释放 LVGL 相关资源。未编入 LVGL 时为空实现（定义在 lvgl_disp.c）。
void dsi_lvgl_deinit(void);

#ifdef DSI_PANEL_WITH_LVGL
// 创建 800x800 RGB565 的 LVGL display，并把 flush 接到 DPI 面板。
// 参数：0 或 1 个，绘制缓冲行数（默认 80 行 ≈ 125 KB）。
// 前置条件：Python 侧必须先调用 lv.init()。
mp_obj_t dsi_lvgl_init(size_t n_args, const mp_obj_t *args);
#endif
