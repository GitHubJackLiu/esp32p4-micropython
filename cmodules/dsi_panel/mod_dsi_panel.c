// dsi_panel —— ESP32-P4 MIPI-DSI 面板驱动（阶段 3a 专用版）
//
// 目标：先把 JD9365 800x800 屏点亮，验证 DSI 链路与 DPI 时序。
// 本版参数全部硬编码（移植自 Waveshare BSP），后续再抽到 Python 层。
//
// 硬件参数（来自 referCode 的 BSP）：
//   LCD_RST      = GPIO27
//   LCD_BACKLIGHT= GPIO26   ★ 低电平有效（BSP 用 LEDC output_invert=1）
//   MIPI PHY     = LDO 通道 3 @ 2500 mV
//   DSI          = 2 lane @ 1500 Mbps，DPI 80 MHz，RGB565，num_fbs=2（双缓冲）
//   时序         = hbp20/hpw20/hfp40，vbp12/vpw4/vfp24
//
// 注意：本文件所有字符串字面量必须保持 ASCII。
// MicroPython 的 ROM text compression 遇到非 ASCII 会直接编译失败。

#include "py/runtime.h"
#include "py/obj.h"

#include "driver/gpio.h"
#include "driver/ledc.h"
#include "esp_err.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_lcd_mipi_dsi.h"
#include "esp_lcd_panel_io.h"   // esp_lcd_panel_io_del
#include "esp_lcd_panel_ops.h"
#include "esp_ldo_regulator.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#include "esp_lcd_jd9365.h"
#include "jd9365_init_cmds.h"
#include "dsi_internal.h"

#define PANEL_W        800
#define PANEL_H        800
#define PIN_LCD_RST    27
#define PIN_LCD_BL     26
#define LDO_CHAN_NO    3
#define LDO_VOLTAGE_MV 2500
#define DSI_LANES      2
#define DSI_MBPS       1500
#define DPI_CLK_MHZ    80
// 帧缓冲数。保持 1，与 C 工程 CONFIG_BSP_LCD_DPI_BUFFER_NUMS=1 一致。
// 实测 2（LVGL DIRECT 双缓冲，直接拿两块 fb 当绘制缓冲）在这块板子上
// 帧率从 71 掉到 30：三条数据流抢同一条 PSRAM 总线 —— 渲染直接写 fb
// (1.28MB/帧) + LVGL sync_areas 每帧再拷一份脏区 + DSI 扫描读 fb。
// 自建双缓冲（只写后台 fb）则会让两块内容分叉，画面回退/控件闪烁。
// 所以单 fb 是当前唯一同时满足「正确 + 帧率」的选择。
#define FB_COUNT       1

// 背光 PWM（对应 BSP 的 LEDC 配置）
//   LEDC 10-bit / 5 kHz。BSP 用 output_invert=1，即 duty 值与引脚电平反相；
//   这里不用 invert 标志，改为在 duty 计算上取反，效果完全等价且少依赖一个 API 字段：
//     非反相 LEDC：duty=1023 -> 引脚持续高 -> 背光灭（低有效）
//                  duty=0    -> 引脚持续低 -> 背光最亮
//   故 brightness pct -> duty = 1023 * (100 - pct) / 100
//   通道用 7 / timer 3：MicroPython 的 machine.PWM 从通道 0 开始分配，
//   取高位通道可尽量避免与用户 PWM 抢占（占用 8 路 PWM 后才会冲突）。
#define BL_LEDC_MODE   LEDC_LOW_SPEED_MODE
#define BL_LEDC_TIMER  LEDC_TIMER_3
#define BL_LEDC_CHAN   LEDC_CHANNEL_7
#define BL_DUTY_MAX    1023

#define CMD_COUNT (sizeof(jd9365_800x800_init_cmds) / sizeof(jd9365_800x800_init_cmds[0]))

static const char *TAG = "dsi_panel";

static struct {
    bool ready;
    bool bl_ready;
    int bl_pct;              // 当前亮度 0..100，-1 表示尚未设置
    uint16_t *fillbuf;       // 复用的全屏填充缓冲（PSRAM，1.28 MB）
    esp_lcd_dsi_bus_handle_t bus;
    esp_lcd_panel_io_handle_t io;
    esp_lcd_panel_handle_t panel;
    esp_ldo_channel_handle_t ldo;
} s_ctx = { .bl_pct = -1 };

// 背光 PWM 初始化。duty 先给最大值 = 引脚高电平 = 灭，避免上电白屏。
static esp_err_t bl_init(void) {
    ledc_timer_config_t tcfg = {
        .speed_mode = BL_LEDC_MODE,
        .duty_resolution = LEDC_TIMER_10_BIT,
        .timer_num = BL_LEDC_TIMER,
        .freq_hz = 5000,
        .clk_cfg = LEDC_AUTO_CLK,
    };
    esp_err_t err = ledc_timer_config(&tcfg);
    if (err != ESP_OK) {
        return err;
    }

    ledc_channel_config_t ccfg = {
        .gpio_num = PIN_LCD_BL,
        .speed_mode = BL_LEDC_MODE,
        .channel = BL_LEDC_CHAN,
        .intr_type = LEDC_INTR_DISABLE,
        .timer_sel = BL_LEDC_TIMER,
        .duty = BL_DUTY_MAX,      // 引脚高 -> 背光灭
        .hpoint = 0,
    };
    err = ledc_channel_config(&ccfg);
    if (err != ESP_OK) {
        return err;
    }
    s_ctx.bl_ready = true;
    s_ctx.bl_pct = 0;
    return ESP_OK;
}

// 设置亮度 0..100（0 = 全灭，100 = 最亮）
static esp_err_t bl_set_pct(int pct) {
    if (!s_ctx.bl_ready) {
        return ESP_ERR_INVALID_STATE;
    }
    if (pct < 0) {
        pct = 0;
    } else if (pct > 100) {
        pct = 100;
    }
    uint32_t duty = ((uint32_t)BL_DUTY_MAX * (uint32_t)(100 - pct)) / 100u;
    esp_err_t err = ledc_set_duty(BL_LEDC_MODE, BL_LEDC_CHAN, duty);
    if (err == ESP_OK) {
        err = ledc_update_duty(BL_LEDC_MODE, BL_LEDC_CHAN);
    }
    if (err == ESP_OK) {
        s_ctx.bl_pct = pct;
    }
    return err;
}

static void panel_release(void) {
    // 先拆 LVGL display：它会停掉刷新定时器并释放绘制缓冲，
    // 之后再删面板句柄，避免 LVGL 侧还持有已失效的 flush 目标。
    dsi_lvgl_deinit();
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
    bl_set_pct(0);
    if (s_ctx.fillbuf) {
        heap_caps_free(s_ctx.fillbuf);
        s_ctx.fillbuf = NULL;
    }
    s_ctx.ready = false;
}

bool dsi_panel_is_ready(void) {
    return s_ctx.ready;
}

// 统一失败处理：打日志 + 释放资源 + 抛 Python 异常
static void fail(esp_err_t err, const char *step) {
    ESP_LOGE(TAG, "[FAIL] %s -> err=0x%x (%s)", step, (unsigned)err, esp_err_to_name(err));
    panel_release();
    mp_raise_msg_varg(&mp_type_RuntimeError,
                      MP_ERROR_TEXT("dsi_panel: %s failed (0x%x)"), step, (unsigned)err);
}

// dsi_panel.init()
static mp_obj_t dsi_init(void) {
    esp_err_t err;

    if (s_ctx.ready) {
        ESP_LOGW(TAG, "already initialized");
        return mp_const_none;
    }

    ESP_LOGI(TAG, "=== init start: JD9365 %dx%d, %d lanes @%dMbps, DPI %dMHz ===",
             PANEL_W, PANEL_H, DSI_LANES, DSI_MBPS, DPI_CLK_MHZ);
    ESP_LOGI(TAG, "     init_cmds=%d, fb_count=%d, rst=GPIO%d, bl=GPIO%d(active-low)",
             (int)CMD_COUNT, FB_COUNT, PIN_LCD_RST, PIN_LCD_BL);

    // 关掉 IDF DPI 驱动的这条日志：
    //   E lcd.dsi: dpi_panel_draw_bitmap(547): previous draw operation is not finished
    // 它对应 draw_bitmap 返回 ESP_ERR_INVALID_STATE，是我们**主动重试**的情形
    // （见 dsi_draw_bitmap_sync）。每行约 60 字符，115200 波特下占 5ms，
    // UI 连续刷新时这段 UART 输出会明显拖慢帧率，故按 tag 静音。
    esp_log_level_set("lcd.dsi", ESP_LOG_NONE);

    // 步骤 1：背光 PWM，duty 给满（= 灭），避免上电白屏
    ESP_LOGI(TAG, "[1/6] backlight PWM GPIO%d (LEDC ch%d, 10bit@5kHz) -> 0%%", PIN_LCD_BL,
             BL_LEDC_CHAN);
    err = bl_init();
    if (err != ESP_OK) {
        fail(err, "backlight_pwm_init");
    }
    ESP_LOGI(TAG, "      pwm ok, backlight off");

    // 步骤 2：MIPI DPHY 供电，让 PHY 从 No Power 进入 Shutdown
    ESP_LOGI(TAG, "[2/6] MIPI PHY power: LDO ch%d @%dmV", LDO_CHAN_NO, LDO_VOLTAGE_MV);
    esp_ldo_channel_config_t ldo_cfg = {
        .chan_id = LDO_CHAN_NO,
        .voltage_mv = LDO_VOLTAGE_MV,
    };
    err = esp_ldo_acquire_channel(&ldo_cfg, &s_ctx.ldo);
    if (err != ESP_OK) {
        s_ctx.ldo = NULL;
        fail(err, "ldo_acquire");
    }
    ESP_LOGI(TAG, "      LDO ok, handle=%p", (void *)s_ctx.ldo);

    // 步骤 3：DSI 总线（同时初始化 DSI PHY）
    ESP_LOGI(TAG, "[3/6] DSI bus create");
    esp_lcd_dsi_bus_config_t bus_cfg = {
        .bus_id = 0,
        .num_data_lanes = DSI_LANES,
        .phy_clk_src = MIPI_DSI_PHY_CLK_SRC_DEFAULT,
        .lane_bit_rate_mbps = DSI_MBPS,
    };
    err = esp_lcd_new_dsi_bus(&bus_cfg, &s_ctx.bus);
    if (err != ESP_OK) {
        fail(err, "dsi_bus");
    }
    ESP_LOGI(TAG, "      bus ok, handle=%p", (void *)s_ctx.bus);

    // 步骤 4：DBI 通道，用于下发 DCS 命令
    ESP_LOGI(TAG, "[4/6] DBI panel io create (cmd=8bit, param=8bit)");
    esp_lcd_dbi_io_config_t dbi_cfg = {
        .virtual_channel = 0,
        .lcd_cmd_bits = 8,
        .lcd_param_bits = 8,
    };
    err = esp_lcd_new_panel_io_dbi(s_ctx.bus, &dbi_cfg, &s_ctx.io);
    if (err != ESP_OK) {
        fail(err, "dbi_io");
    }
    ESP_LOGI(TAG, "      io ok, handle=%p", (void *)s_ctx.io);

    // 步骤 5：DPI 视频模式 + 面板创建
    ESP_LOGI(TAG, "[5/6] JD9365 panel create (dpi %dMHz, RGB565, fbs=%d)",
             DPI_CLK_MHZ, FB_COUNT);
    ESP_LOGI(TAG, "      timing: hbp20 hpw20 hfp40 / vbp12 vpw4 vfp24");

    esp_lcd_dpi_panel_config_t dpi_cfg = {
        .dpi_clk_src = MIPI_DSI_DPI_CLK_SRC_DEFAULT,
        .dpi_clock_freq_mhz = DPI_CLK_MHZ,
        .virtual_channel = 0,
        .pixel_format = LCD_COLOR_PIXEL_FORMAT_RGB565,
        .num_fbs = FB_COUNT,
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
        .init_cmds_size = (uint16_t)CMD_COUNT,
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
        fail(err, "panel_create");
    }
    ESP_LOGI(TAG, "      panel ok, handle=%p", (void *)s_ctx.panel);

    // 步骤 6：复位 + 下发 197 条初始化命令
    ESP_LOGI(TAG, "[6/6] panel reset");
    err = esp_lcd_panel_reset(s_ctx.panel);
    if (err != ESP_OK) {
        fail(err, "panel_reset");
    }

    ESP_LOGI(TAG, "      panel init (sending %d cmds, may take ~200ms)", (int)CMD_COUNT);
    err = esp_lcd_panel_init(s_ctx.panel);
    if (err != ESP_OK) {
        fail(err, "panel_init");
    }

    s_ctx.ready = true;
    ESP_LOGI(TAG, "=== init done, backlight still OFF (call backlight(True)) ===");
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(dsi_init_obj, dsi_init);

// 取全屏填充缓冲（首次调用时从 PSRAM 分配，之后复用，避免每次 fill 都 malloc 1.28MB）
static uint16_t *get_fillbuf(void) {
    if (s_ctx.fillbuf == NULL) {
        size_t bytes = (size_t)PANEL_W * PANEL_H * sizeof(uint16_t);
        s_ctx.fillbuf = heap_caps_malloc(bytes, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        if (s_ctx.fillbuf == NULL) {
            ESP_LOGE(TAG, "[FAIL] PSRAM alloc %d bytes failed, free=%d", (int)bytes,
                     (int)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
            mp_raise_msg(&mp_type_MemoryError,
                         MP_ERROR_TEXT("PSRAM alloc failed (need 1.28MB)"));
        }
        ESP_LOGI(TAG, "fillbuf allocated at %p (reused afterwards)", (void *)s_ctx.fillbuf);
    }
    return s_ctx.fillbuf;
}

// 同步版 draw_bitmap。
//
// DPI 面板开了 use_dma2d，帧缓冲拷贝是**异步**的：驱动内部用一把 draw_sem，
// 每次拷贝前 xSemaphoreTake(sem, 0)（零超时）。如果上一次拷贝还没完成，
// 会直接返回 ESP_ERR_INVALID_STATE(0x103)，而不是等待。
//
// 表现：单次调用完全正常，但连续快速调用（画网格、LVGL 每帧多次 flush）
// 就会随机失败。这里改成「失败即等 1ms 重试」，最多 200ms。
// 实现见 dsi_internal.h 的声明；LVGL 适配层（lvgl_disp.c）也调用它。
esp_err_t dsi_draw_bitmap_sync(int x0, int y0, int x1, int y1, const void *buf) {
    esp_err_t err = ESP_OK;
    for (int i = 0; i < 200; i++) {
        err = esp_lcd_panel_draw_bitmap(s_ctx.panel, x0, y0, x1, y1, buf);
        if (err != ESP_ERR_INVALID_STATE) {
            return err;   // 成功，或遇到非「上一帧未完成」类的真错误
        }
        vTaskDelay(pdMS_TO_TICKS(1));
    }
    ESP_LOGE(TAG, "draw_bitmap wait timeout at (%d,%d)-(%d,%d)", x0, y0, x1, y1);
    return err;
}

// 取 DPI 帧缓冲指针。当前 FB_COUNT = 1，只填 *fb0。
//
// 【保留此接口的原因】
// IDF 的 dpi_panel_draw_bitmap 有两种路径：
//   1. 传进来的 buf 不在任何 fb 范围内 -> 拷贝进 fbs[cur_fb_index]，
//      也就是拷进**正在被扫描**的那块
//   2. buf 落在某个 fb 范围内 -> 只做 cache 回写，并把 cur_fb_index 指到那块，
//      真正的切换发生在 DMA 传输完成中断（帧边界），所以不撕裂
// 将来若要改多 fb，需要走路径 2，且脏区必须同时写进所有 fb，否则会分叉。
esp_err_t dsi_get_fbs(void **fb0, void **fb1) {
    if (!s_ctx.ready) {
        return ESP_ERR_INVALID_STATE;
    }
    return esp_lcd_dpi_panel_get_frame_buffer(s_ctx.panel, FB_COUNT, fb0, fb1);
}

// dsi_panel.fill(color) —— 全屏填充 RGB565
static mp_obj_t dsi_fill(mp_obj_t color_obj) {
    if (!s_ctx.ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("call init() first"));
    }

    uint16_t color = (uint16_t)mp_obj_get_int(color_obj);
    size_t npx = (size_t)PANEL_W * PANEL_H;
    uint16_t *buf = get_fillbuf();

    ESP_LOGI(TAG, "fill color=0x%04x, %d px", (unsigned)color, (int)npx);

    for (size_t i = 0; i < npx; i++) {
        buf[i] = color;
    }

    esp_err_t err = dsi_draw_bitmap_sync(0, 0, PANEL_W, PANEL_H, buf);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "[FAIL] draw_bitmap -> 0x%x", (unsigned)err);
        mp_raise_msg_varg(&mp_type_RuntimeError,
                          MP_ERROR_TEXT("draw_bitmap failed (0x%x)"), (unsigned)err);
    }

    vTaskDelay(pdMS_TO_TICKS(30));
    ESP_LOGI(TAG, "      fill done");
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(dsi_fill_obj, dsi_fill);

// dsi_panel.blit(x, y, w, h, buf) —— 把一块 RGB565 数据贴到指定区域
// buf 支持 bytes / bytearray / memoryview，长度须 >= w*h*2，字节序小端。
// LVGL 的 flush 回调最终就是调这个。
static mp_obj_t dsi_blit(size_t n_args, const mp_obj_t *args) {
    if (!s_ctx.ready) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("call init() first"));
    }

    int x = mp_obj_get_int(args[0]);
    int y = mp_obj_get_int(args[1]);
    int w = mp_obj_get_int(args[2]);
    int h = mp_obj_get_int(args[3]);

    mp_buffer_info_t bi;
    mp_get_buffer_raise(args[4], &bi, MP_BUFFER_READ);

    if (x < 0 || y < 0 || w <= 0 || h <= 0 || x + w > PANEL_W || y + h > PANEL_H) {
        mp_raise_msg_varg(&mp_type_ValueError,
                          MP_ERROR_TEXT("blit area out of range: x=%d y=%d w=%d h=%d (max %dx%d)"),
                          x, y, w, h, PANEL_W, PANEL_H);
    }
    size_t need = (size_t)w * (size_t)h * sizeof(uint16_t);
    if (bi.len < need) {
        mp_raise_msg_varg(&mp_type_ValueError,
                          MP_ERROR_TEXT("blit buffer too small: need %d, got %d"),
                          (int)need, (int)bi.len);
    }

    esp_err_t err = dsi_draw_bitmap_sync(x, y, x + w, y + h, bi.buf);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "[FAIL] blit draw_bitmap(%d,%d,%d,%d) -> 0x%x", x, y, w, h, (unsigned)err);
        mp_raise_msg_varg(&mp_type_RuntimeError,
                          MP_ERROR_TEXT("blit failed (0x%x)"), (unsigned)err);
    }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(dsi_blit_obj, 5, 5, dsi_blit);

// dsi_panel.backlight(True/False/0..100)
//   True / False 保持兼容；整数按亮度百分比处理。
static mp_obj_t dsi_backlight(mp_obj_t arg) {
    int pct;
    if (mp_obj_is_int(arg)) {
        pct = mp_obj_get_int(arg);
    } else {
        pct = mp_obj_is_true(arg) ? 100 : 0;
    }
    if (pct < 0) {
        pct = 0;
    } else if (pct > 100) {
        pct = 100;
    }

    esp_err_t err = bl_set_pct(pct);
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "[FAIL] backlight set %d%% -> 0x%x", pct, (unsigned)err);
        mp_raise_msg_varg(&mp_type_RuntimeError,
                          MP_ERROR_TEXT("backlight failed (0x%x)"), (unsigned)err);
    }
    ESP_LOGI(TAG, "backlight %d%% (duty=%d)", pct,
             (int)(((uint32_t)BL_DUTY_MAX * (uint32_t)(100 - pct)) / 100u));
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(dsi_backlight_obj, dsi_backlight);

// dsi_panel.deinit()
static mp_obj_t dsi_deinit(void) {
    ESP_LOGI(TAG, "deinit");
    panel_release();
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_0(dsi_deinit_obj, dsi_deinit);

// dsi_panel.info() -> dict
static mp_obj_t dsi_info(void) {
    mp_obj_t d = mp_obj_new_dict(13);
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_ready), mp_obj_new_bool(s_ctx.ready));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_width), MP_ROM_INT(PANEL_W));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_height), MP_ROM_INT(PANEL_H));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_driver), MP_ROM_QSTR(MP_QSTR_JD9365));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_lanes), MP_ROM_INT(DSI_LANES));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_lane_mbps), MP_ROM_INT(DSI_MBPS));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_dpi_mhz), MP_ROM_INT(DPI_CLK_MHZ));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_fb_count), MP_ROM_INT(FB_COUNT));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_init_cmds), MP_ROM_INT(CMD_COUNT));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_rst_pin), MP_ROM_INT(PIN_LCD_RST));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_bl_pin), MP_ROM_INT(PIN_LCD_BL));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_brightness), MP_ROM_INT(s_ctx.bl_pct));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(dsi_info_obj, dsi_info);

// lvgl_init() 的返回 dict。故意放在本文件（无条件编译）而不是 lvgl_disp.c：
// qstr 提取器预处理时不会带 DSI_PANEL_WITH_LVGL 宏，写在 #ifdef 里的
// MP_QSTR_xxx 收集不到，会报 MP_QSTR_buf_lines undeclared。
mp_obj_t dsi_make_lvgl_info_dict(int width, int height, int buf_lines) {
    mp_obj_t d = mp_obj_new_dict(6);
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_width), MP_ROM_INT(width));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_height), MP_ROM_INT(height));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_color_format), MP_ROM_QSTR(MP_QSTR_RGB565));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_buf_lines), MP_ROM_INT(buf_lines));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_buf_bytes),
                      MP_ROM_INT(width * buf_lines * 2));
    return d;
}

// dsi_panel.lvgl_init([buf_lines])
// 实现在 lvgl_disp.c；未编入 LVGL 时是抛异常的桩，但函数必须始终注册，
// 这样 MP_QSTR_lvgl_init 才会出现在无条件编译的代码里被 qstr 提取器看到。
static MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(dsi_lvgl_init_obj, 0, 1, dsi_lvgl_init);

static const mp_rom_map_elem_t dsi_panel_module_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_dsi_panel) },
    { MP_ROM_QSTR(MP_QSTR_init), MP_ROM_PTR(&dsi_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_fill), MP_ROM_PTR(&dsi_fill_obj) },
    { MP_ROM_QSTR(MP_QSTR_blit), MP_ROM_PTR(&dsi_blit_obj) },
    { MP_ROM_QSTR(MP_QSTR_backlight), MP_ROM_PTR(&dsi_backlight_obj) },
    { MP_ROM_QSTR(MP_QSTR_deinit), MP_ROM_PTR(&dsi_deinit_obj) },
    { MP_ROM_QSTR(MP_QSTR_info), MP_ROM_PTR(&dsi_info_obj) },
    { MP_ROM_QSTR(MP_QSTR_lvgl_init), MP_ROM_PTR(&dsi_lvgl_init_obj) },
};
static MP_DEFINE_CONST_DICT(dsi_panel_module_globals, dsi_panel_module_globals_table);

const mp_obj_module_t dsi_panel_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&dsi_panel_module_globals,
};

MP_REGISTER_MODULE(MP_QSTR_dsi_panel, dsi_panel_module);
