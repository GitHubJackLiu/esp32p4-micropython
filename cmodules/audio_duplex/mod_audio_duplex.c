// audio_duplex —— ESP32-P4 全双工 I2S（TX/RX 都用 std 32bit stereo）
//
// 为什么需要这个 C 模块：
//   machine.I2S 按 i2s_id 存单例，同 id 建第二个实例会 deinit 第一个，
//   所以纯 Python 无法同时开 TX 与 RX。
//   这里一次 i2s_new_channel() 拿 tx+rx 两个 handle，共一个 channel。
//
// 为什么不用小智的 TX=std / RX=TDM 配置：
//   小智 master 模式下给 TDM 配 bclk_div=8，但 IDF 5.5.2 的注释明确说
//   bclk_div 只对 slave 生效。实测 master 下 TDM RX 按 4slot 自己算 BCLK，
//   与 std TX 的 BCLK 不一致 → RX 无数据、readinto() 永久阻塞。
//   改用两边都 std 32bit stereo：64 bit/frame 物理上等价于 ES7210 的
//   4slot × 16bit TDM，BCLK 两边自然一致（单工已验证此骗法可行）。
//   TX 侧 write() 把 16bit PCM 左移 16 位转成 32bit，ES8311 Philips 取高 16 位。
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
#include "esp_heap_caps.h"
#include "driver/i2s_std.h"

#define TAG "audio_duplex"

#define AUD_DEFAULT_RATE        24000
#define AUD_DEFAULT_MCLK_GPIO   13
#define AUD_DEFAULT_BCLK_GPIO   12
#define AUD_DEFAULT_WS_GPIO     10
#define AUD_DEFAULT_DOUT_GPIO   9
#define AUD_DEFAULT_DIN_GPIO    11
#define AUD_BITS                16
#define AUD_DMA_DESC_NUM        8
#define AUD_DMA_FRAME_NUM       256

typedef struct _audio_duplex_obj_t {
    mp_obj_base_t base;
    i2s_chan_handle_t tx_handle;
    i2s_chan_handle_t rx_handle;
    bool inited;
} audio_duplex_obj_t;

static audio_duplex_obj_t audio_duplex_obj;

static audio_duplex_obj_t *audio_duplex_get(void) {
    audio_duplex_obj_t *self = &audio_duplex_obj;
    if (!self->inited) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("call init() first"));
    }
    return self;
}

// 把 IDF 错误码转成可诊断的 RuntimeError（带 esp_err 名字）
static void audio_duplex_check(esp_err_t err, const char *what) {
    if (err != ESP_OK) {
        mp_raise_msg_varg(&mp_type_RuntimeError,
            MP_ERROR_TEXT("%s failed: 0x%x"), what, (unsigned int)err);
    }
}

// 两种 mode 初始化的 channel 都用 i2s_channel_del 删除（IDF 5.x 统一入口）
static void audio_duplex_del_channels(audio_duplex_obj_t *self) {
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
static mp_obj_t audio_duplex_init(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum {
        ARG_rate,
        ARG_mclk,
        ARG_bclk,
        ARG_ws,
        ARG_dout,
        ARG_din,
        ARG_mclk_multiple,
    };
    static const mp_arg_t allowed_args[] = {
        { MP_QSTR_rate,           MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_RATE} },
        { MP_QSTR_mclk_gpio,      MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_MCLK_GPIO} },
        { MP_QSTR_bclk_gpio,      MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_BCLK_GPIO} },
        { MP_QSTR_ws_gpio,        MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_WS_GPIO} },
        { MP_QSTR_dout_gpio,      MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_DOUT_GPIO} },
        { MP_QSTR_din_gpio,       MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AUD_DEFAULT_DIN_GPIO} },
        // 512 (=12.288MHz @24k) 与现有 ES8311 驱动默认系数一致。
        { MP_QSTR_mclk_multiple,  MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = 512} },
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

    // ---- TX: std Philips 32bit stereo -> ES8311 ----
    // 32bit stereo 的 64 bit/frame 与 RX 侧一致，共用 BCLK 不会冲突。
    i2s_std_config_t std_tx_cfg = {
        .clk_cfg = {
            .sample_rate_hz = (uint32_t)rate,
            .clk_src = I2S_CLK_SRC_DEFAULT,
            .mclk_multiple = (i2s_mclk_multiple_t)multiple,
        },
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(
            I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO),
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
    err = i2s_channel_init_std_mode(self->tx_handle, &std_tx_cfg);
    if (err != ESP_OK) {
        audio_duplex_del_channels(self);
        audio_duplex_check(err, "i2s_channel_init_std_mode(tx)");
    }

    // ---- RX: std Philips 32bit stereo <- ES7210 的 4slot TDM ----
    i2s_std_config_t std_rx_cfg = {
        .clk_cfg = {
            .sample_rate_hz = (uint32_t)rate,
            .clk_src = I2S_CLK_SRC_DEFAULT,
            .mclk_multiple = (i2s_mclk_multiple_t)multiple,
        },
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(
            I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_STEREO),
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
    err = i2s_channel_init_std_mode(self->rx_handle, &std_rx_cfg);
    if (err != ESP_OK) {
        audio_duplex_del_channels(self);
        audio_duplex_check(err, "i2s_channel_init_std_mode(rx)");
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
    ESP_LOGI(TAG, "init ok: rate=%d mclk_mult=%d tx(std32)->GPIO%d rx(std32)<-GPIO%d",
             rate, multiple, dout, din);
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_KW(audio_duplex_init_obj, 0, audio_duplex_init);

// audio_duplex.write(buf) -> bytes written
static mp_obj_t audio_duplex_write(mp_obj_t buf_in) {
    audio_duplex_obj_t *self = audio_duplex_get();
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(buf_in, &bufinfo, MP_BUFFER_READ);

    // 输入是 int16 stereo PCM；转成 int32 stereo（样本左移 16 位）。
    // ES8311 在 Philips 32bit slot 里取高 16 位，正好还原原样本。
    size_t nsamples = bufinfo.len / 2;
    size_t out_len = nsamples * 4;
    uint8_t *out = (uint8_t *)heap_caps_malloc(out_len, MALLOC_CAP_8BIT);
    if (out == NULL) {
        mp_raise_msg(&mp_type_MemoryError, MP_ERROR_TEXT("i2s tx transform buffer"));
    }
    const int16_t *src = (const int16_t *)bufinfo.buf;
    int32_t *dst = (int32_t *)out;
    for (size_t i = 0; i < nsamples; i++) {
        dst[i] = ((int32_t)src[i]) << 16;
    }

    size_t written = 0;
    esp_err_t err = i2s_channel_write(self->tx_handle, out, out_len,
                                      &written, portMAX_DELAY);
    heap_caps_free(out);
    audio_duplex_check(err, "i2s_channel_write");
    // 返回消耗的 16bit 字节数，保持与 Python 侧 tone() 长度一致
    return MP_OBJ_NEW_SMALL_INT(written / 2);
}
static MP_DEFINE_CONST_FUN_OBJ_1(audio_duplex_write_obj, audio_duplex_write);

// audio_duplex.readinto(buf) -> bytes read
static mp_obj_t audio_duplex_readinto(mp_obj_t buf_in) {
    audio_duplex_obj_t *self = audio_duplex_get();
    mp_buffer_info_t bufinfo;
    mp_get_buffer_raise(buf_in, &bufinfo, MP_BUFFER_WRITE);

    size_t got = 0;
    esp_err_t err = i2s_channel_read(self->rx_handle, bufinfo.buf, bufinfo.len,
                                     &got, portMAX_DELAY);
    audio_duplex_check(err, "i2s_channel_read");
    return MP_OBJ_NEW_SMALL_INT(got);
}
static MP_DEFINE_CONST_FUN_OBJ_1(audio_duplex_readinto_obj, audio_duplex_readinto);

// audio_duplex.deinit()
static mp_obj_t audio_duplex_deinit(void) {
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
static MP_DEFINE_CONST_FUN_OBJ_0(audio_duplex_deinit_obj, audio_duplex_deinit);

// audio_duplex.info() -> dict
static mp_obj_t audio_duplex_info(void) {
    mp_obj_t d = mp_obj_new_dict(4);
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_ready),
        mp_obj_new_bool(audio_duplex_obj.inited));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_tx_mode), MP_ROM_QSTR(MP_QSTR_std32));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_rx_mode), MP_ROM_QSTR(MP_QSTR_std32));
    mp_obj_dict_store(d, MP_ROM_QSTR(MP_QSTR_bits), MP_OBJ_NEW_SMALL_INT(AUD_BITS));
    return d;
}
static MP_DEFINE_CONST_FUN_OBJ_0(audio_duplex_info_obj, audio_duplex_info);

static const mp_rom_map_elem_t audio_duplex_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__),        MP_ROM_QSTR(MP_QSTR_audio_duplex) },
    { MP_ROM_QSTR(MP_QSTR_init),            MP_ROM_PTR(&audio_duplex_init_obj) },
    { MP_ROM_QSTR(MP_QSTR_write),           MP_ROM_PTR(&audio_duplex_write_obj) },
    { MP_ROM_QSTR(MP_QSTR_readinto),        MP_ROM_PTR(&audio_duplex_readinto_obj) },
    { MP_ROM_QSTR(MP_QSTR_deinit),          MP_ROM_PTR(&audio_duplex_deinit_obj) },
    { MP_ROM_QSTR(MP_QSTR_info),            MP_ROM_PTR(&audio_duplex_info_obj) },
};
static MP_DEFINE_CONST_DICT(audio_duplex_globals, audio_duplex_globals_table);

const mp_obj_module_t audio_duplex_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&audio_duplex_globals,
};

MP_REGISTER_MODULE(MP_QSTR_audio_duplex, audio_duplex_module);
