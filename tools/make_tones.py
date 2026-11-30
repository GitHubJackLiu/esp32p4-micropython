#!/usr/bin/env python3
"""生成八音盒音色 PCM -> src/tones.bin

为什么不在设备上合成：6 个音 × 6000 采样 × 5 泛音的 sin/exp，
MicroPython 实测算 **7682 ms**，启动会卡在动画结束后黑屏等 7.7 秒。
这里离线算好，设备端只 read 文件，零延迟。

格式：6 段等长，24000Hz / 250ms / stereo int16，无头部。
长度 = 24000 * 0.25 * 4 = 24000 字节/音，总 144000 字节。

改音色就改下面 PARTS / MS，重跑本脚本，再 deploy.py。
"""

from pathlib import Path
import math
import struct

RATE = 24000
MS = 250
AMP = 0.5
NOTES = [293.66, 329.63, 349.23, 392.00, 440.00, 493.88]  # D4 E4 F4 G4 A4 B4

# (倍频, 相对幅度, 指数衰减时间常数秒)
# 钢片八音盒：基频强、泛音快速衰减、没有偶次泛音的沉闷感
PARTS = (
    (1.0, 1.00, 0.095),
    (2.0, 0.52, 0.055),
    (3.0, 0.28, 0.038),
    (4.0, 0.14, 0.028),
    (5.0, 0.07, 0.020),
)

OUT = Path(__file__).resolve().parent.parent / "src" / "tones.bin"


def tone(freq):
    n = int(RATE * MS / 1000)
    buf = bytearray()
    total = sum(p[1] for p in PARTS)
    scale = 32767.0 * AMP / total
    two_pi = 2.0 * math.pi

    # 每个泛音预生成相位步进与衰减系数，循环里只做乘加
    steps = [(two_pi * freq * m / RATE, a * scale, math.exp(-1.0 / (tau * RATE)))
             for m, a, tau in PARTS]

    phases = [0.0] * len(steps)
    envs = [1.0] * len(steps)

    for _ in range(n):
        v = 0.0
        for j, (dw, a, dec) in enumerate(steps):
            phases[j] += dw
            envs[j] *= dec
            v += a * envs[j] * math.sin(phases[j])
        s = int(v)
        if s > 32767:
            s = 32767
        elif s < -32768:
            s = -32768
        buf += struct.pack("<hh", s, s)      # stereo，左右相同
    return buf


def main():
    data = bytearray()
    for f in NOTES:
        data += tone(f)
    OUT.write_bytes(data)
    print(f"[ok] {OUT}  {len(data)} bytes  "
          f"({len(NOTES)} notes x {len(data)//len(NOTES)} bytes)")
    print(f"     {RATE}Hz {MS}ms stereo int16")


if __name__ == "__main__":
    main()
