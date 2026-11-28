#!/usr/bin/env python3
"""给 MicroPython 的 machine_i2s.c 打 MCLK 补丁（板级 hack）。

背景
----
MicroPython 的 I2S 驱动把 MCLK 硬编码为 I2S_GPIO_UNUSED：

    .mclk = I2S_GPIO_UNUSED,

而本板的 ES8311（DAC）与 ES7210（ADC）都放在同一根 MCLK 线上（GPIO13），
没有 MCLK 两颗 codec 都无法工作。

同时 IDF 的标准 I2S 默认 mclk_multiple = 256，24 kHz 下得到 6.144 MHz。
ES7210 在 24 kHz 的系数表里只有 12288000 / 19200000 两档（见
esp_codec_dev 的 es7210.c coeff_div[]），6.144 M 配不上，必须 512 倍
→ 24 kHz × 512 = 12.288 MHz，同时命中 ES8311 与 ES7210 的系数表。

改法
----
不改 Python 侧接口（不动 ARG_ 参数表、不加 qstr），只改 C 层两处：
  1. clk_cfg 显式展开，mclk_multiple 由 256 改为 512
  2. .mclk 由 I2S_GPIO_UNUSED 改为本板 MCLK 引脚

这样对现有 Python 代码完全透明：I2S(...) 调用方式不变。

用法
----
    python3 patches/fix_i2s_mclk.py <path-to-ports/esp32/machine_i2s.c>
环境变量 MCLK_GPIO 可覆盖引脚号，默认 13。
"""

import os
import re
import sys

MARKER = "MICROPY_I2S_MCLK_PATCH"

CLK_OLD = """        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(self->rate),"""

CLK_NEW = """        // {marker}: IDF 默认 mclk_multiple=256，24kHz 下只有 6.144MHz，
        // 而 ES7210 的 24kHz 系数表要求 12.288MHz（= 512 x 24000）。
        .clk_cfg = {{
            .sample_rate_hz = (uint32_t)self->rate,
            .clk_src = I2S_CLK_SRC_DEFAULT,
            .mclk_multiple = (i2s_mclk_multiple_t)512,
        }},""".format(marker=MARKER)

MCLK_OLD = """            .mclk = I2S_GPIO_UNUSED,"""

MCLK_NEW = """            // {marker}: 本板 MCLK 固定接 GPIO{mclk}，两颗 codec 共用。
            .mclk = (gpio_num_t){mclk},"""

ANCHOR = "#define DMA_BUF_LEN_IN_I2S_FRAMES (256)"


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: fix_i2s_mclk.py <machine_i2s.c>")

    path = sys.argv[1]
    with open(path, "r", encoding="utf-8") as f:
        src = f.read()

    if MARKER in src:
        print("[i] 已是打过补丁的版本，跳过")
        return

    mclk_gpio = os.environ.get("MCLK_GPIO", "13")

    # --- 前置校验：改不动就直接报错，避免静默失效 ---
    if src.count(CLK_OLD) != 1:
        sys.exit("[x] 未找到唯一的 clk_cfg 行（找到 %d 处），"
                 "MicroPython 源码可能已变更" % src.count(CLK_OLD))
    if src.count(MCLK_OLD) != 1:
        sys.exit("[x] 未找到唯一的 .mclk 行（找到 %d 处）" % src.count(MCLK_OLD))

    # --- 替换 1：时钟配置 ---
    src = src.replace(CLK_OLD, CLK_NEW)
    # --- 替换 2：MCLK 引脚 ---
    src = src.replace(MCLK_OLD, MCLK_NEW.format(marker=MARKER, mclk=mclk_gpio))

    # --- 插入宏定义（便于阅读与后续检索） ---
    if ANCHOR in src:
        src = src.replace(
            ANCHOR,
            ANCHOR + "\n// %s: 本板 MCLK 引脚（ES8311 与 ES7210 共用）\n"
                     "#define MICROPY_I2S_MCLK_GPIO (%s)" % (MARKER, mclk_gpio),
            1,
        )

    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(src)

    # --- 后置校验 ---
    with open(path, "r", encoding="utf-8") as f:
        out = f.read()
    ok = ("(i2s_mclk_multiple_t)512" in out
          and "(gpio_num_t)%s" % mclk_gpio in out
          and "I2S_GPIO_UNUSED,\n            .bclk" not in out)
    print("[%s] machine_i2s.c MCLK 补丁已应用，GPIO%s，mclk_multiple=512"
          % ("OK" if ok else "??", mclk_gpio))
    if not ok:
        sys.exit("[x] 后置校验失败")


if __name__ == "__main__":
    main()
