// lv_binding_micropython 与 MicroPython ≥1.29 的兼容垫片。
//
// 背景：
//   绑定生成的 lv_mp.c 里有这样一调用（gen_mpy.py 第 1835 行产生）：
//       mp_obj_int_to_bytes_impl(obj, big_endian, sizeof(val), (byte *)&val);
//   但 MicroPython 1.29 已删除该函数，取而代之的是参数顺序完全不同的：
//       void mp_obj_int_to_bytes(mp_obj_t self_in, size_t buf_len, byte *buf,
//                                bool big_endian, bool is_signed, bool overflow_check);
//   编译报错：
//       error: implicit declaration of function 'mp_obj_int_to_bytes_impl';
//              did you mean 'mp_obj_int_from_bytes_impl'?
//
// 语义对齐：
//   旧实现是「把整数按二进制补码写满 len 字节，不检查溢出」，
//   对应新接口的 is_signed=true / overflow_check=false。
//   见 py/objint_mpz.c：overflow_check 为 false 时 mpz_as_bytes 返回 false 也不抛异常。
//
// 注入方式：
//   cmodules/micropython.cmake 里给 usermod 加
//   target_compile_options(usermod INTERFACE -include <本文件>)
//   本文件因此在每个 usermod 源文件（含 lv_mp.c）的最前面被包含。
//
// 注意：这里用宏映射而不是改 gen_mpy.py，原因是 binding 在 CI 里克隆，
// 改生成器需要 sed 敲 Python 源码，脆弱且难追溯；宏是编译期适配，单点可控。

#ifndef LVGL_MP_COMPAT_H
#define LVGL_MP_COMPAT_H

#include "py/obj.h"
#include "py/objint.h"

#define mp_obj_int_to_bytes_impl(self_in, big_endian, len, buf) \
    mp_obj_int_to_bytes((self_in), (len), (buf), (big_endian), true, false)

#endif  // LVGL_MP_COMPAT_H
