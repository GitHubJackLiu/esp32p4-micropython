// aec —— esp-sr 纯 AEC（声学回声消除）的 MicroPython 薄封装
//
// 只用 esp-sr 的独立 AEC API（esp_aec.h），不碰 AFE 框架、唤醒词、model 分区。
//
// 关键约束（来自 esp_aec.h）：
//   1. sample_rate 必须 16000
//   2. filter_length 推荐 4
//   3. aec_process 的 mic/ref/out 必须是 16bit signed，
//      且要用 heap_caps_aligned_alloc() 分配对齐内存
//   4. 每帧样本数由 aec_get_chunksize() 给出，不能自己定
//
// Python 接口：
//   h = aec.create(mode=aec.FD_LOW_COST, nlp=aec.VERYAGGR)
//   n = h.chunksize()                  # 每帧样本数
//   out = h.process(mic_bytes, ref_bytes)   # 返回消回声后的 int16 bytes
//   h.destroy()
//
// 注意：本文件所有字符串字面量必须 ASCII（ROM text compression 限制）。

#include <string.h>

#include "py/runtime.h"
#include "py/obj.h"

#include "esp_aec.h"
#include "esp_heap_caps.h"
#include "esp_log.h"

#define TAG "mp_aec"

#define AEC_DEFAULT_RATE        16000
#define AEC_DEFAULT_FILTER_LEN  4
#define AEC_DEFAULT_CHANNELS    1
// 对齐要求：AEC 内部用 SIMD，16 字节对齐保险
#define AEC_ALIGN               16

typedef struct _mp_aec_obj_t {
    mp_obj_base_t base;
    aec_handle_t *handle;
    int frame_samples;
    int16_t *mic_buf;
    int16_t *ref_buf;
    int16_t *out_buf;
    size_t buf_bytes;
} mp_aec_obj_t;

// 前向声明：create() 里 mp_obj_malloc 要用，type 定义在文件末尾。
// MP_DEFINE_CONST_OBJ_TYPE 生成的是非 static 定义，所以这里也非 static。
const mp_obj_type_t mp_aec_type;
static mp_obj_t mp_aec_destroy(mp_obj_t self_in);
static void mp_aec_check(mp_aec_obj_t *self) {
    if (self->handle == NULL) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("aec handle destroyed"));
    }
}

// 分配 16 字节对齐的 int16 buffer
static int16_t *aec_alloc_buf(size_t bytes) {
    return (int16_t *)heap_caps_aligned_alloc(AEC_ALIGN, bytes, MALLOC_CAP_8BIT);
}

// aec.create(mode, nlp, filter_length) -> aec obj
static mp_obj_t mp_aec_create(size_t n_args, const mp_obj_t *pos_args, mp_map_t *kw_args) {
    enum { ARG_mode, ARG_nlp, ARG_filter };
    static const mp_arg_t allowed_args[] = {
        { MP_QSTR_mode,   MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AEC_MODE_FD_LOW_COST} },
        { MP_QSTR_nlp,    MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AEC_NLP_LEVEL_VERYAGGR} },
        { MP_QSTR_filter, MP_ARG_KW_ONLY | MP_ARG_INT, {.u_int = AEC_DEFAULT_FILTER_LEN} },
    };
    mp_arg_val_t args[MP_ARRAY_SIZE(allowed_args)];
    mp_arg_parse_all(n_args, pos_args, kw_args, MP_ARRAY_SIZE(allowed_args), allowed_args, args);

    aec_config_t cfg = {
        .mic_num = AEC_DEFAULT_CHANNELS,
        .ref_num = 1,
        .out_num = AEC_DEFAULT_CHANNELS,
        .filter_length = args[ARG_filter].u_int,
        .sample_rate = AEC_DEFAULT_RATE,
        .caps = MALLOC_CAP_8BIT,
        .mode = (aec_mode_t)args[ARG_mode].u_int,
        .nlp_level = (aec_nlp_level_t)args[ARG_nlp].u_int,
    };

    aec_handle_t *h = aec_create_from_config(&cfg);
    if (h == NULL) {
        mp_raise_msg(&mp_type_RuntimeError, MP_ERROR_TEXT("aec_create_from_config failed"));
    }

    mp_aec_obj_t *self = mp_obj_malloc(mp_aec_obj_t, &mp_aec_type);
    self->handle = h;
    self->frame_samples = aec_get_chunksize(h);
    self->buf_bytes = self->frame_samples * sizeof(int16_t);
    self->mic_buf = aec_alloc_buf(self->buf_bytes);
    self->ref_buf = aec_alloc_buf(self->buf_bytes);
    self->out_buf = aec_alloc_buf(self->buf_bytes);
    if (self->mic_buf == NULL || self->ref_buf == NULL || self->out_buf == NULL) {
        mp_aec_destroy(MP_OBJ_FROM_PTR(self));
        mp_raise_msg(&mp_type_MemoryError, MP_ERROR_TEXT("aec aligned buffers"));
    }

    ESP_LOGI(TAG, "created: mode=%d nlp=%d frame=%d samples",
             cfg.mode, cfg.nlp_level, self->frame_samples);
    return MP_OBJ_FROM_PTR(self);
}
static MP_DEFINE_CONST_FUN_OBJ_KW(mp_aec_create_obj, 0, mp_aec_create);

// h.chunksize() -> int
static mp_obj_t mp_aec_chunksize(mp_obj_t self_in) {
    mp_aec_obj_t *self = MP_OBJ_TO_PTR(self_in);
    mp_aec_check(self);
    return MP_OBJ_NEW_SMALL_INT(self->frame_samples);
}
static MP_DEFINE_CONST_FUN_OBJ_1(mp_aec_chunksize_obj, mp_aec_chunksize);

// h.process(mic_bytes, ref_bytes) -> bytes
// 两个输入都必须是 frame_samples*2 字节的 int16 PCM
static mp_obj_t mp_aec_process(mp_obj_t self_in, mp_obj_t mic_in, mp_obj_t ref_in) {
    mp_aec_obj_t *self = MP_OBJ_TO_PTR(self_in);
    mp_aec_check(self);

    mp_buffer_info_t mic, ref;
    mp_get_buffer_raise(mic_in, &mic, MP_BUFFER_READ);
    mp_get_buffer_raise(ref_in, &ref, MP_BUFFER_READ);
    if (mic.len < self->buf_bytes || ref.len < self->buf_bytes) {
        mp_raise_msg_varg(&mp_type_ValueError,
            MP_ERROR_TEXT("need %d bytes per input"), (int)self->buf_bytes);
    }

    memcpy(self->mic_buf, mic.buf, self->buf_bytes);
    memcpy(self->ref_buf, ref.buf, self->buf_bytes);

    // aec_process 内部完成线性 AEC + NLP，out_buf 即干净近端信号
    aec_process(self->handle, self->mic_buf, self->ref_buf, self->out_buf);

    return mp_obj_new_bytes((const byte *)self->out_buf, self->buf_bytes);
}
static MP_DEFINE_CONST_FUN_OBJ_3(mp_aec_process_obj, mp_aec_process);

// h.destroy()
static mp_obj_t mp_aec_destroy(mp_obj_t self_in) {
    mp_aec_obj_t *self = MP_OBJ_TO_PTR(self_in);
    if (self->handle != NULL) {
        aec_destroy(self->handle);
        self->handle = NULL;
    }
    if (self->mic_buf) { heap_caps_free(self->mic_buf); self->mic_buf = NULL; }
    if (self->ref_buf) { heap_caps_free(self->ref_buf); self->ref_buf = NULL; }
    if (self->out_buf) { heap_caps_free(self->out_buf); self->out_buf = NULL; }
    return mp_const_none;
}
static MP_DEFINE_CONST_FUN_OBJ_1(mp_aec_destroy_obj, mp_aec_destroy);

static const mp_rom_map_elem_t mp_aec_locals_dict_table[] = {
    { MP_ROM_QSTR(MP_QSTR_chunksize), MP_ROM_PTR(&mp_aec_chunksize_obj) },
    { MP_ROM_QSTR(MP_QSTR_process),   MP_ROM_PTR(&mp_aec_process_obj) },
    { MP_ROM_QSTR(MP_QSTR_destroy),   MP_ROM_PTR(&mp_aec_destroy_obj) },
};
static MP_DEFINE_CONST_DICT(mp_aec_locals_dict, mp_aec_locals_dict_table);

MP_DEFINE_CONST_OBJ_TYPE(
    mp_aec_type,
    MP_QSTR_aec,
    MP_TYPE_FLAG_NONE,
    locals_dict, &mp_aec_locals_dict
    );

static const mp_rom_map_elem_t aec_globals_table[] = {
    { MP_ROM_QSTR(MP_QSTR___name__), MP_ROM_QSTR(MP_QSTR_aec) },
    { MP_ROM_QSTR(MP_QSTR_create),   MP_ROM_PTR(&mp_aec_create_obj) },
    // 常量（小智同款配置）
    { MP_ROM_QSTR(MP_QSTR_FD_LOW_COST),  MP_OBJ_NEW_SMALL_INT(AEC_MODE_FD_LOW_COST) },
    { MP_ROM_QSTR(MP_QSTR_FD_HIGH_PERF), MP_OBJ_NEW_SMALL_INT(AEC_MODE_FD_HIGH_PERF) },
    { MP_ROM_QSTR(MP_QSTR_SR_LOW_COST),  MP_OBJ_NEW_SMALL_INT(AEC_MODE_SR_LOW_COST) },
    { MP_ROM_QSTR(MP_QSTR_SR_HIGH_PERF), MP_OBJ_NEW_SMALL_INT(AEC_MODE_SR_HIGH_PERF) },
    { MP_ROM_QSTR(MP_QSTR_NLP_NORMAL),   MP_OBJ_NEW_SMALL_INT(AEC_NLP_LEVEL_NORMAL) },
    { MP_ROM_QSTR(MP_QSTR_NLP_AGGR),     MP_OBJ_NEW_SMALL_INT(AEC_NLP_LEVEL_AGGR) },
    { MP_ROM_QSTR(MP_QSTR_NLP_VERYAGGR), MP_OBJ_NEW_SMALL_INT(AEC_NLP_LEVEL_VERYAGGR) },
};
static MP_DEFINE_CONST_DICT(aec_globals, aec_globals_table);

const mp_obj_module_t aec_module = {
    .base = { &mp_type_module },
    .globals = (mp_obj_dict_t *)&aec_globals,
};

MP_REGISTER_MODULE(MP_QSTR_aec, aec_module);
