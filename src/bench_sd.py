"""TF 卡吞吐基准 —— 兼「固件对齐补丁」的验收脚本。

判据只有一条：同一个 64 KB 缓冲，只改起始偏移（对齐 vs 未对齐），
裸块读吞吐的比值应该接近 1.0。

  - 比值 ~1.0  -> 固件已打 patches/fix_sd_alignment.py，补丁生效
  - 比值 ~0.15 -> 固件没打补丁，驱动在逐扇区收发；此时把
                  board_config.SDCARD["align_probe"] 置 True 可临时绕过

参考值（32 GB FAT32，slot 0，4-bit，40 MHz，补丁生效）：
  裸块读 ~16.7 MB/s、FAT 读 ~11.8 MB/s、FAT 写 ~5.2 MB/s

用法：
    python -m mpremote connect COM3 run src/bench_sd.py
"""

import os
import time

import sdcard

CHUNK = 65536
SPAN = 512
STEP = 8
BLOCKS = CHUNK // 512


def _raw(sd, mv, n=2):
    """裸块读，返回 MB/s。每次换 LBA，避免重复读同一块。"""
    t0 = time.ticks_us()
    for i in range(n):
        sd.readblocks(i * BLOCKS, mv)
    dt = time.ticks_diff(time.ticks_us(), t0)
    return n * CHUNK * 1000000.0 / dt / 1024 / 1024


def main():
    card = sdcard.mount()
    print("[info] freq=%d  %s" % (card.freq, card.info()))
    ok = True
    try:
        # ---- 1. 裸块读：对齐 vs 未对齐（补丁是否生效）----
        backing = bytearray(CHUNK + SPAN)
        vb = memoryview(backing)
        best_off, best, worst = 0, 0.0, 1e9
        for off in range(0, SPAN, STEP):
            mb = _raw(card.sd, vb[off:off + CHUNK])
            if mb > best:
                best_off, best = off, mb
            if mb < worst:
                worst = mb
        ratio = best / worst if worst else 99
        print("[raw] off=%d 对齐 %.1f MB/s | 未对齐 %.1f MB/s | 比值 %.2f"
              % (best_off, best, worst, ratio))
        if ratio < 0.6:
            ok = False
            print("[!!] 固件未打对齐补丁（比值应 ~1.0）")

        # ---- 2. FAT 读：应用最自然的写法（f.read，缓冲由 GC 分配）----
        path = "/sd/_bench.bin"
        chunk = b"\xa5" * CHUNK
        with open(path, "wb") as f:
            for _ in range(32):
                f.write(chunk)

        t0 = time.ticks_us()
        n = 0
        with open(path, "rb") as f:
            while True:
                b = f.read(CHUNK)
                if not b:
                    break
                n += len(b)
        dt = time.ticks_diff(time.ticks_us(), t0)
        rd = n * 1000000.0 / dt / 1024 / 1024
        print("[fat] 读 %.1f MB/s（f.read，%d KB）" % (rd, n // 1024))

        # ---- 3. FAT 写 ----
        t0 = time.ticks_us()
        with open(path, "wb") as f:
            for _ in range(32):
                f.write(chunk)
        dt = time.ticks_diff(time.ticks_us(), t0)
        wr = 32 * CHUNK * 1000000.0 / dt / 1024 / 1024
        print("[fat] 写 %.1f MB/s（f.write，2 MB）" % wr)

        if rd < 5.0 or wr < 2.0:
            print("[!!] 吞吐低于预期，检查固件补丁与 freq")
            ok = False
    finally:
        try:
            os.remove("/sd/_bench.bin")
        except OSError:
            pass
        card.deinit()

    print("[done] %s" % ("PASS" if ok else "FAIL"))


main()
