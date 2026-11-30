// audio_duplex —— ESP32-P4 全双工 I2S（TX=ES8311 std, RX=ES7210 TDM）
//
// 为什么需要这个 C 模块：
//   machine.I2S 按 i2s_id 存单例，同 id 建第二个实例会 deinit 第一个，
//   所以纯 Python 无法同时开 TX 与 RX。
//   小智 box_audio_codec 的做法是同一 I2S channel 一次 i2s_new_channel()
//   拿到 tx+rx 两个 handle：TX 配 std mode（给 ES8311），RX 配 TDM mode
//   （给 ES7210 四路 ADC）。这里照搬该结构。
//
// 硬件（板级参数由 init() 传入，不硬编码）：
//   MCLK = GPIO13, BCLK = GPIO12, WS = GPIO10
//   DOUT = GPIO9  (P4 -> ES8311 SDIN)
//   DIN  = GPIO11 (ES7210 SDOUT -> P4)
//
// RX 的 4 个 TDM slot 顺序（小智源码 + ES7210 datasheet Fig 2e）：
//   slot0=MIC1(真实麦1), slot1=MIC3(AEC回采), slot2=MIC2(真实麦2), slot3=MIC4(悬空)
// readinto() 直接返回原始 TDM 帧：每帧 4 个 int16 = 8 字节，按 slot0..3 排列。
//
// 注意：本文件所有字符串字面量必须 ASCII（ROM text compression 限制）。

#include "py/runtime.h"
#include "py/obj.h"
#include "py/stream.h"

#include "driver/gpio.h"
#include "esp_err.h"
#include "esp_log.h"
#include "driver/i2s_std.h"
#include "driver/i2s_tdm.h"

#define TAG "audio_duplex"

#define AUD_DEFAULT_RATE        24000
#define AUD_DEFAULT_MCLK_GPIO   13
#define AUD_DEFAULT_BCLK_GPIO   12
#define AUD_DEFAULT_WS_GPIO     10
#define AUD_DEFAULT_DOUT_GPIO   9
#define AUD_DEFAULT_DIN_GPIO    11
#define AUD_TDM_SLOTS           4
#define AUD_BITS                16
#define AUD_DMA_DESC_NUM        8
#define AUD_DMA_FRAME_NUM       256

typedef struct _audio_duplex_obj_t {
    mp_obj_base_t base;
    i2s_chan_handle_t tx_handle;
    i2s_chan_handle_t rx_handle;
    bool inited;
} audio_duplex_obj_t;

STATIC audio_duplex_obj_t audio_duplex_obj;

STATIC audio_duplex_obj_t *audio_duplex_get(void) {
    audio_duplex_obj_t *self = &audio_duplex_obj;
    if (!self->inited) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("call init() first"));
    }
    return self;
}

// 把 IDF 错误码转成可诊断的 RuntimeError（带 esp_err 名字）
STATIC void audio_duplex_check(esp_err_t err, const char *what) {
    if (err != ESP_OK) {
        mp_raise_msg_varg(&mp_type_RuntimeError,
            MP_ERROR_TEXT("%s failed: 0x%x"), what, (unsigned int)err);
    }
}

// 两种 mode 初始化的 channel 都用 i2s_channel_del 删除（IDF 5.x 统一入口）
STATIC void audio_duplex_del_channels(audio_duplex_obj_t *self) {
    if (self->tx_handle) {
        i2s_del_channel(self->tx_handle);
        self->tx_handle = NULL;
    }
    if (self->rx_handle) {
        i2s_del_channel(self->rx_handle);
        self->rx_handle = NULL;
    }
}

// audio_duplex.init(rate, mclk_gpio, bclk_gpio, ws_gpio, dout_gpio, din_gpio, mclk_multiple)
STATIC mp_obj_t audio_duplex_init(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum {
        ARG_rate,
        ARG_mclk,
        ARG_bclk,
        ARG_ws,
        ARG_dout,
        ARG_din,
        ARG_mclk_multiple,
    };
    STATIC const mp_arg_t allowed_args[] = {
        { MP_QSTR_rate,           MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_RATE} },
        { MP_QSTR_mclk_gpio,      MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_MCLK_GPIO} },
        { MP_QSTR_bclk_gpio,      MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_BCLK_GPIO} },
        { MP_QSTR_ws_gpio,        MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_WS_GPIO} },
        { MP_QSTR_dout_gpio,      MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_DOUT_GPIO} },
        { MP_QSTR_din_gpio,       MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_DIN_GPIO} },
        // 256 (=6.144MHz @24k) 对齐小智实测配置：TDM bclk_div=8 得 768kHz，
        // 与 TX std stereo 的 24k*16*2=768kHz 一致，两者共用 BCLK 引脚。
        { MP_QSTR_mclk_multiple,  MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = 256} },
    };
    mp_arg_val_t args[MP_ARRAY_SIZE(allowed_args)];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed_args), allowed_args, args);

    audio_duplex_obj_t *self = &audio_duplex_obj;
    if (self->inited) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("already inited, call deinit() first"));
    }

    int rate = args[ARG_rate].u_int;
    int mclk = args[ARG_mclk].u_int;
    int bclk = args[ARG_bclk].u_int;
    int ws = args[ARG_ws].u_int;
    int dout = args[ARG_dout].u_int;
    int din = args[ARG_din].u_int;
    int multiple = args[ARG_mclk_multiple].u_int;

    i2s_chan_config_t chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
    chan_cfg.dma_desc_num = AUD_DMA_DESC_NUM;
    chan_cfg.dma_frame_num = AUD_DMA_FRAME_NUM;
    chan_cfg.auto_clear = true;

    esp_err_t err = i2s_new_channel(&chan_cfg, &self->tx_handle, &self->rx_handle);
    audio_duplex_check(err, "i2s_new_channel");

    // ---- TX: std Philips stereo -> ES8311 ----
    i2s_std_config_t std_cfg = {
        .clk_cfg = {
            .sample_rate_hz = (uint32_t)rate,
            .clk_src = I2S_CLK_SRC_DEFAULT,
            .mclk_multiple = (i2s_mclk_multiple_t)multiple,
        },
        .slot_cfg = I2S_STD_PHILIP_SLOT_DEFAULT_CONFIG(
            I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO),
        .gpio_cfg = {
            .mclk = (gpio_num_t)mclk,
            .bclk = (gpio_num_t)bclk,
            .ws = (gpio_num_t)ws,
            .dout = (gpio_num_t)dout,
            .din = I2S_GPIO_UNUSED,
            .invert_flags = {
                .mclk_inv = false,
                .bclk_inv = false,
                .ws_inv = false,
            },
        },
    };
    err = i2s_channel_init_std_mode(self->tx_handle, &std_cfg);
    if (err != ESP_OK) {
        audio_duplex_del_channels(self);
        audio_duplex_check(err, "i2s_channel_init_std_mode");
    }

    // ---- RX: TDM Philips 4 slots -> ES7210 ----
    // slot mask 0x0F = slot0..3 全开（MIC1/MIC3/MIC2/MIC4）
    // 直接给数值而不用 I2S_TDM_SLOTx 宏：该宏在 IDF 5.5.2 的公开头里
    // 位置不固定，0x0F 是 i2s_tdm_slot_mask_t 的位定义，等价且稳定。
    i2s_tdm_config_t tdm_cfg = {
        .clk_cfg = {
            .sample_rate_hz = (uint32_t)rate,
            .clk_src = I2S_CLK_SRC_DEFAULT,
            .mclk_multiple = (i2s_mclk_multiple_t)multiple,
            .bclk_div = 8,
        },
        .slot_cfg = I2S_TDM_PHILIPS_SLOT_DEFAULT_CONFIG(
            I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO,
            (i2s_tdm_slot_mask_t)0x0F),
        .gpio_cfg = {
            .mclk = (gpio_num_t)mclk,
            .bclk = (gpio_num_t)bclk,
            .ws = (gpio_num_t)ws,
            .dout = I2S_GPIO_UNUSED,
            .din = (gpio_num_t)din,
            .invert_flags = {
                .mclk_inv = false,
                .bclk_inv = false,
                .ws_inv = false,
            },
        },
    };
    err = i2s_channel_init_tdm_mode(self->rx_handle, &tdm_cfg);
    if (err != ESP_OK) {
        audio_duplex_del_channels(self);
        audio_duplex_check(err, "i2s_channel_init_tdm_mode");
    }

    err = i2s_channel_enable(self->tx_handle);
    if (err != ESP_OK) {
        audio_duplex_del_channels(self);
        audio_duplex_check(err, "i2s_channel_enable(tx)");
    }
    err = i2s_channel_enable(self->rx_handle);
    if (err != ESP_OK) {
        i2s_channel_disable(self->tx_handle);
        audio_duplex_del_channels(self);
        audio_duplex_check(err, "i2s_channel_enable(rx)");
    }

    self->inited = true;
    ESP_LOGI(TAG, "init ok: rate=%d mclk_mult=%d tx(std)->GPIO%d rx(tdm4)<-GPIO%d",
             rate, multiple, dout, din);
    return mp_const_none;
}
STATIC MP_DEFINE_CONST_FUN_OBJ_KW(audio_duplex_init_obj, 0, audio_duplex_init);

// audio_duplex.write(buf) -> bytes written
STATIC mp_obj_t audio_duplex_write(mp_obj_t buf_in) {
    audio_duplex_obj_t *self = audio_duplex_get();
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(buf_in, &bufinfo, MP_BUFFER_READ);

    size_t written = 0;
    esp_err_t err = i2s_channel_write(self->tx_handle, bufinfo.buf, bufinfo.len,
                                      &written, portMAX_DELAY);
    audio_duplex_check(err, "i2s_channel_write");
    return MP_OBJ_NEW_SMALL_INT(written);
}
STATIC MP_DEFINE_CONST_FUN_OBJ_1(audio_duplex_write_obj, audio_duplex_write);

// audio_duplex.readinto(buf) -> bytes read
STATIC mp_obj_t audio_duplex_readinto(mp_obj_t buf_in) {
    audio_duplex_obj_t *self = audio_duplex_get();
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(buf_in, &bufinfo, MP_BUFFER_WRITE);

    size_t got = 0;
    esp_err_t err = i2s_channel_read(self->rx_handle, bufinfo.buf, bufinfo.len,
                                     &got, portMAX_DELAY);
    audio_duplex_check(err, "i2s_channel_read");
    return MP_OBJ_NEW_SMALL_INT(got);
}
STATIC MP_DEFINE_CONST_FUN_OBJ_1(audio_duplex_readinto_obj, audio_duplex_readinto);

// audio_duplex.deinit()
STATIC mp_obj_t audio_duplex_deinit(void) {
    audio_duplex_obj_t *self = &audio_duplex_obj;
    if (!self->inited) {
        return mp_const_none;
    }
    if (self->tx_handle) {
        i2s_channel_disable(self->tx_handle);
    }
    if (self->rx_handle) {
        i2s_channel_disable(self->rx_handle);
    }
    audio_duplex_del_channels(self);
    self->inited = false;
    return mp_const_none;
}
STATIC MP_DEFINE_CONST_FUN_OBJ_0(audio_duplex_deinit_obj, audio_duplex_deinit);

// audio_duplex.info() -> dict
STATIC mp_obj_t audio_duplex_info(void) {
    mp_obj_t d = mp_obj_new_dict(4);
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_ready),
        mp_obj_new_bool(audio_duplex_obj.inited));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_tx_mode), MP_ROM_QSTR(MP_QSTR_std));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_rx_mode), MP_ROM_QSTR(MP_QSTR_tdm4));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_bits), MP_OBJ_NEW_SMALL_INT(AUD_BITS));
    return d;
}
STATIC MP_DEFINE_CONST_FUN_OBJ_0(audio_duplex_info_obj, audio_duplex_info);

STATIC const mp_rom_map_elem_t audio_duplex_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),        MP_ROM_QSTR(MP_QSTR_audio_duplex) },
    { MP_ROM_QSTR(MP_QSTR_init),            MP_ROM_PTR(&audio_duplex_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_write),           MP_ROM_PTR(&audio_duplex_write_obj) },
    { MP_ROM_QSTR(MP_QSTR_readinto),        MP_ROM_PTR(&audio_duplex_readinto_obj) },
    { MP_ROM_QSTR(MP_QSTR_deinit),          MP_ROM_PTR(&audio_duplex_deinit_obj) },
    { MP_ROM_QSTR(MP_QSTR_info),            MP_ROM_PTR(&audio_duplex_info_obj) },
};
STATIC MP_DEFINE_CONST_DICT(audio_duplex_globals, audio_duplex_globals_table);

const mp_obj_module_t audio_duplex_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&audio_duplex_globals,
};

MP_REGISTER_MODULE(MP_QSTR_audio_duplex, audio_duplex_module);
