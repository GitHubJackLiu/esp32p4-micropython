"""TF 卡吞吐基准 —— 验证「128B 对齐」这件事，换卡/换板后重跑一次即可。

实测（32 GB FAT32，本板 slot 0、4-bit、40 MHz）：
  - 缓冲 128B 对齐：裸块读 16.7 MB/s、FAT 读 11.8 MB/s、FAT 写 5.2 MB/s
  - 缓冲未对齐：    1.4 MB/s / 1.35 MB/s / 0.41 MB/s（掉 6~12 倍）
  - 未对齐的代价与单次传输长度无关，因为驱动退化成「每扇区一次事务」

所以本脚本两组都测，比值应在 6 倍以上；
若比值接近 1，说明当前固件不需要对齐，别照抄结论。

用法：
    python -m mpremote connect COM3 run src/bench_sd.py
"""

import os
import time

import sdcard

MB = 1024 * 1024
CHUNK = 65536
SPAN = 512
STEP = 8


def _raw(sd, mv, n):
    t0 = time.ticks_us()
    for i in range(n):
        sd.readblocks(i * (CHUNK // 512), mv)
    dt = time.ticks_diff(time.ticks_us(), t0)
    return n * CHUNK * 1000000.0 / dt / 1024.0


def main():
    card = sdcard.mount()
    print("[info] freq=%d  %s" % (card.freq, card.info()))
    try:
        backing = bytearray(CHUNK + SPAN)
        vb = memoryview(backing)

        best_off, best_kb, worst_kb = 0, 0, 1e9
        for off in range(0, SPAN, STEP):
            kb = _raw(card.sd, vb[off:off + CHUNK], 2)
            if kb > best_kb:
                best_off, best_kb = off, kb
            if kb < worst_kb:
                worst_kb = kb
        print("[raw] 对齐 off=%d  %.1f MB/s | 未对齐 %.1f MB/s | 比值 %.1fx"
              % (best_off, best_kb / 1024, worst_kb / 1024, best_kb / worst_kb))

        r, w = card.speedtest(mb=4)
        print("[fat] 对齐缓冲  读 %.1f MB/s  写 %.1f MB/s" % (r / 1024, w / 1024))

        path = "/sd/_u.bin"
        with open(path, "wb") as f:
            for _ in range(32):
                f.write(b"\x00" * CHUNK)
        t0 = time.ticks_us()
        n = 0
        with open(path, "rb") as f:
            while True:
                b = f.read(CHUNK)
                if not b:
                    break
                n += len(b)
        dt = time.ticks_diff(time.ticks_us(), t0)
        print("[fat] 未对齐    读 %.1f MB/s（MP 自分配缓冲）"
              % (n * 1000000.0 / dt / 1024 / 1024))
        os.remove(path)
    finally:
        card.deinit()
    print("[done]")


main()
