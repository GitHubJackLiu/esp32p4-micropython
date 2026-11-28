// dsi_panel —— ESP32-P4 MIPI-DSI 面板驱动（阶段 3a 专用版）
//
// 目标：先把 JD9365 800x800 屏点亮，验证 DSI 链路与 DPI 时序。
// 本版参数全部硬编码（移植自 Waveshare BSP），后续再抽到 Python 层做成
// 可配置的面板描述表。
//
// 硬件参数（来自 referCode 的 BSP）：
//   LCD_RST      = GPIO27
//   LCD_BACKLIGHT= GPIO26
//   MIPI PHY     = LDO 通道 3 @ 2500 mV
//   DSI          = 2 lane @ 1500 Mbps，DPI 80 MHz，RGB565
//   时序         = hbp20/hpw20/hfp40，vbp12/vpw4/vfp24

#include "py/runtime.h"
#include "py/obj.h"

#include "driver/gpio.h"
#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_lcd_mipi_dsi.h"
#include "esp_lcd_panel_ops.h"
#include "esp_ldo_regulator.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "esp_lcd_jd9365.h"
#include "jd9365_init_cmds.h"

#define PANEL_W        800
#define PANEL_H        800
#define PIN_LCD_RST    27
#define PIN_LCD_BL     26
#define LDO_CHAN_NO    3
#define LDO_VOLTAGE_MV 2500
#define DSI_LANES      2
#define DSI_MBPS       1500
#define DPI_CLK_MHZ    80

static const char *TAG = "dsi_panel";

static struct {
    bool ready;
    esp_lcd_dsi_bus_handle_t bus;
    esp_lcd_panel_io_handle_t io;
    esp_lcd_panel_handle_t panel;
    esp_ldo_channel_handle_t ldo;
} s_ctx;

static void panel_release(void) {
    if (s_ctx.panel) {
        esp_lcd_panel_del(s_ctx.panel);
        s_ctx.panel = NULL;
    }
    if (s_ctx.io) {
        esp_lcd_panel_io_del(s_ctx.io);
        s_ctx.io = NULL;
    }
    if (s_ctx.bus) {
        esp_lcd_del_dsi_bus(s_ctx.bus);
        s_ctx.bus = NULL;
    }
    if (s_ctx.ldo) {
        esp_ldo_release_channel(s_ctx.ldo);
        s_ctx.ldo = NULL;
    }
    s_ctx.ready = false;
}

// dsi_panel.init()
static mp_obj_t dsi_init(void) {
    esp_err_t err;

    if (s_ctx.ready) {
        return mp_const_none;
    }

    // 背光引脚先拉低，避免上电瞬间白屏
    gpio_config_t bl_cfg = {
        .pin_bit_mask = 1ULL << PIN_LCD_BL,
        .mode = GPIO_MODE_OUTPUT,
        .pull_up_en = GPIO_PULLUP_DISABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE,
    };
    gpio_config(&bl_cfg);
    gpio_set_level(PIN_LCD_BL, 0);

    // 1) MIPI DPHY 供电（LDO3 2500mV），让 PHY 从 No Power 进入 Shutdown
    esp_ldo_channel_config_t ldo_cfg = {
        .chan_id = LDO_CHAN_NO,
        .voltage_mv = LDO_VOLTAGE_MV,
    };
    err = esp_ldo_acquire_channel(&ldo_cfg, &s_ctx.ldo);
    if (err != ESP_OK) {
        mp_raise_msg_varg(&mp_type_RuntimeError,
                          MP_ERROR_TEXT("MIPI PHY power failed (LDO%d): 0x%x"), LDO_CHAN_NO, err);
    }

    // 2) DSI 总线（同时初始化 DSI PHY）
    esp_lcd_dsi_bus_config_t bus_cfg = {
        .bus_id = 0,
        .num_data_lanes = DSI_LANES,
        .phy_clk_src = MIPI_DSI_PHY_CLK_SRC_DEFAULT,
        .lane_bit_rate_mbps = DSI_MBPS,
    };
    err = esp_lcd_new_dsi_bus(&bus_cfg, &s_ctx.bus);
    if (err != ESP_OK) {
        panel_release();
        mp_raise_msg_varg(&mp_type_RuntimeError, MP_ERROR_TEXT("DSI bus create failed: 0x%x"), err);
    }

    // 3) DBI 通道，用于下发 DCS 命令
    esp_lcd_dbi_io_config_t dbi_cfg = {
        .virtual_channel = 0,
        .lcd_cmd_bits = 8,
        .lcd_param_bits = 8,
    };
    err = esp_lcd_new_panel_io_dbi(s_ctx.bus, &dbi_cfg, &s_ctx.io);
    if (err != ESP_OK) {
        panel_release();
        mp_raise_msg_varg(&mp_type_RuntimeError, MP_ERROR_TEXT("DBI IO create failed: 0x%x"), err);
    }

    // 4) DPI 视频模式配置（帧缓冲由驱动按 num_fbs 自行分配）
    esp_lcd_dpi_panel_config_t dpi_cfg = {
        .dpi_clk_src = MIPI_DSI_DPI_CLK_SRC_DEFAULT,
        .dpi_clock_freq_mhz = DPI_CLK_MHZ,
        .virtual_channel = 0,
        .pixel_format = LCD_COLOR_PIXEL_FORMAT_RGB565,
        .num_fbs = 1,
        .video_timing = {
            .h_size = PANEL_W,
            .v_size = PANEL_H,
            .hsync_back_porch = 20,
            .hsync_pulse_width = 20,
            .hsync_front_porch = 40,
            .vsync_back_porch = 12,
            .vsync_pulse_width = 4,
            .vsync_front_porch = 24,
        },
        .flags.use_dma2d = true,
    };

    jd9365_vendor_config_t vendor_cfg = {
        .init_cmds = jd9365_800x800_init_cmds,
        .init_cmds_size = sizeof(jd9365_800x800_init_cmds) / sizeof(jd9365_800x800_init_cmds[0]),
        .mipi_config = {
            .dsi_bus = s_ctx.bus,
            .dpi_config = &dpi_cfg,
            .lane_num = DSI_LANES,
        },
    };

    esp_lcd_panel_dev_config_t panel_cfg = {
        .reset_gpio_num = PIN_LCD_RST,
        .rgb_ele_order = LCD_RGB_ELEMENT_ORDER_RGB,
        .bits_per_pixel = 16,
        .vendor_config = &vendor_cfg,
    };

    err = esp_lcd_new_panel_jd9365(s_ctx.io, &panel_cfg, &s_ctx.panel);
    if (err != ESP_OK) {
        panel_release();
        mp_raise_msg_varg(&mp_type_RuntimeError, MP_ERROR_TEXT("JD9365 panel create failed: 0x%x"), err);
    }

    err = esp_lcd_panel_reset(s_ctx.panel);
    if (err != ESP_OK) {
        panel_release();
        mp_raise_msg_varg(&mp_type_RuntimeError, MP_ERROR_TEXT("panel reset failed: 0x%x"), err);
    }

    // 下发 394 条初始化命令
    err = esp_lcd_panel_init(s_ctx.panel);
    if (err != ESP_OK) {
        panel_release();
        mp_raise_msg_varg(&mp_type_RuntimeError, MP_ERROR_TEXT("panel init failed: 0x%x"), err);
    }

    s_ctx.ready = true;
    ESP_LOGI(TAG, "JD9365 %dx%d init done", PANEL_W, PANEL_H);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(dsi_init_obj, dsi_init);

// dsi_panel.fill(color)  —— 全屏填充 RGB565 颜色
static mp_obj_t dsi_fill(mp_obj_t color_obj) {
    if (!s_ctx.ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("call init() first"));
    }

    uint16_t color = (uint16_t)mp_obj_get_int(color_obj);
    size_t npx = (size_t)PANEL_W * PANEL_H;
    uint16_t *buf = heap_caps_malloc(npx * sizeof(uint16_t), MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (buf == NULL) {
        mp_raise_msg(&mp_type_MemoryError, MP_ERROR_TEXT("PSRAM alloc failed (need 1.28MB)"));
    }

    for (size_t i = 0; i < npx; i++) {
        buf[i] = color;
    }

    esp_err_t err = esp_lcd_panel_draw_bitmap(s_ctx.panel, 0, 0, PANEL_W, PANEL_H, buf);
    heap_caps_free(buf);

    if (err != ESP_OK) {
        mp_raise_msg_varg(&mp_type_RuntimeError, MP_ERROR_TEXT("draw_bitmap failed: 0x%x"), err);
    }
    // 等一帧刷出去，方便紧接着读背光状态
    vTaskDelay(pdMS_TO_TICKS(30));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(dsi_fill_obj, dsi_fill);

// dsi_panel.backlight(True/False)
static mp_obj_t dsi_backlight(mp_obj_t on_obj) {
    gpio_set_level(PIN_LCD_BL, mp_obj_is_true(on_obj) ? 1 : 0);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(dsi_backlight_obj, dsi_backlight);

// dsi_panel.deinit()
static mp_obj_t dsi_deinit(void) {
    gpio_set_level(PIN_LCD_BL, 0);
    panel_release();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(dsi_deinit_obj, dsi_deinit);

// dsi_panel.info() -> dict
static mp_obj_t dsi_info(void) {
    mp_obj_t d = mp_obj_new_dict(10);
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_ready), mp_obj_new_bool(s_ctx.ready));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_width), MP_ROM_INT(PANEL_W));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_height), MP_ROM_INT(PANEL_H));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_driver), MP_ROM_QSTR(MP_QSTR_JD9365));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_lanes), MP_ROM_INT(DSI_LANES));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_lane_mbps), MP_ROM_INT(DSI_MBPS));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_dpi_mhz), MP_ROM_INT(DPI_CLK_MHZ));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_init_cmds),
                      MP_ROM_INT(sizeof(jd9365_800x800_init_cmds) / sizeof(jd9365_800x800_init_cmds[0])));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(dsi_info_obj, dsi_info);

static const mp_rom_map_elem_t dsi_panel_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_dsi_panel) },
    { MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&dsi_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_fill), MP_ROM_PTR(&dsi_fill_obj) },
    { MP_ROM_QSTR(MP_QSTR_backlight), MP_ROM_PTR(&dsi_backlight_obj) },
    { MP_ROM_QSTR(MP_QSTR_deinit), MP_ROM_PTR(&dsi_deinit_obj) },
    { MP_ROM_QSTR(MP_QSTR_info), MP_ROM_PTR(&dsi_info_obj) },
};
static MP_DEFINE_CONST_DICT(dsi_panel_module_globals, dsi_panel_module_globals_table);

const mp_obj_module_t dsi_panel_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&dsi_panel_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR_dsi_panel, dsi_panel_module);
