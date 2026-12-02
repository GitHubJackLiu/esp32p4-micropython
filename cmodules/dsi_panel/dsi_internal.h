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

// 取 DPI 帧缓冲指针。当前 FB_COUNT = 1，只有 *fb0 有效，*fb1 保持调用方传入值
// （通常为 NULL）。保留该接口以便将来改多 fb 时使用：把内容写进「后台」fb 后，
// 调 dsi_draw_bitmap_sync(x0,y0,x1,y1, 后台fb+偏移)，驱动会走「指针在 fb 内」
// 的分支：只回写 cache 并切换 cur_fb_index，帧边界生效。
// 注意：多 fb 时脏区必须同时写进所有 fb，否则两块内容分叉会导致画面回退。
esp_err_t dsi_get_fbs(void **fb0, void **fb1);

// 面板是否已完成 init()
bool dsi_panel_is_ready(void);

// 释放 LVGL 相关资源。未编入 LVGL 时为空实现（定义在 lvgl_disp.c）。
void dsi_lvgl_deinit(void);

// 创建 LVGL display 并把 flush 接到 DPI 面板。
// 参数：0 或 1 个，绘制缓冲行数（默认 80 行 ≈ 125 KB）。
// 前置条件：Python 侧必须先调用 lv.init()。
// 未编入 LVGL 时，lvgl_disp.c 提供一个直接抛异常的桩实现。
mp_obj_t dsi_lvgl_init(size_t n_args, const mp_obj_t *args);

// 构造 lvgl_init() 的返回 dict。
//
// 【为什么放在 mod_dsi_panel.c 而不是 lvgl_disp.c】
// MicroPython 的 qstr 提取器在预处理阶段**不会**带上 DSI_PANEL_WITH_LVGL
// 这类由 CMake INTERFACE 定义注入的宏，因此写在 #ifdef 内的 MP_QSTR_xxx
// 不会进入 qstr 池，编译时报 "MP_QSTR_xxx undeclared"。
// 把这些 MP_QSTR_ 引用放到无条件编译的文件里，提取器才看得到。
mp_obj_t dsi_make_lvgl_info_dict(int width, int height, int buf_lines);
