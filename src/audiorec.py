"""ES7210 四通道录音验证脚本（临时调试用，不进正式自检）。

用法（设备上 REPL）：
    import audiorec
    audiorec.run(seconds=3)

会打印 4 路 TDM slot 的峰值/RMS，用来确认：
  slot0 = MIC1（真实麦 1）      → 说话时应该有信号
  slot1 = MIC3（AEC 回采）      → 不播放时应接近静音
  slot2 = MIC2（真实麦 2）      → 说话时应该有信号
  slot3 = MIC4（悬空）          → 应该接近静音

注意：建 I2S RX 会 deinit 掉 TX（同 id 单例）。跑本脚本前不要有播放实例。
"""

import time

import audio
import board_config as cfg
from audio.es7210 import ES7210, split_tdm32


def run(seconds=3, gain_db=30.0):
    bus = cfg.I2C_BUS[0]
    from machine import I2C, Pin

    i2c = I2C(bus["id"], scl=Pin(bus["scl"]), sda=Pin(bus["sda"]),
              freq=bus.get("freq", 400_000))

    codec = ES7210(i2c, gain_db=gain_db)
    codec.init()
    print("[i] ES7210 status:", codec.read_status())

    rx = audio.i2s_rx_tdm()
    print("[i] I2S RX 32bit stereo @ 24000, reading %ds..." % seconds)

    # 每批读 64 帧（512 字节），累计峰值与平方和
    nbatch = 64
    frames_total = 0
    peak = [0] * 4
    sumsq = [0] * 4

    # MicroPython I2S 只有 readinto()，须预分配 bytearray
    raw = bytearray(nbatch * 8)             # 每帧 2 × int32 = 8 字节

    deadline = time.ticks_add(time.ticks_ms(), int(seconds * 1000))
    while time.ticks_diff(deadline, time.ticks_ms()) > 0:
        nread = rx.readinto(raw)
        if not nread:
            continue
        chans = split_tdm32(raw[:nread])
        n = len(chans[0])
        frames_total += n
        for c in range(4):
            for v in chans[c]:
                a = v if v >= 0 else -v
                if a > peak[c]:
                    peak[c] = a
                sumsq[c] += v * v

    rx.deinit()
    codec.close()

    names = ("MIC1(mic1)", "MIC3(AEC ref)", "MIC2(mic2)", "MIC4(NC)")
    print("[i] frames = %d" % frames_total)
    for c in range(4):
        rms = int((sumsq[c] / max(1, frames_total)) ** 0.5)
        print("    slot%d %-14s peak=%6d rms=%6d" % (c, names[c], peak[c], rms))
    print("[i] done. 说话时 slot0/slot2 应有明显数值；slot1/slot3 应接近 0")


def oneshot(ms=500):
    """录一次短音频，返回 4 路 array('h')，便于手工分析。"""
    bus = cfg.I2C_BUS[0]
    from machine import I2C, Pin

    i2c = I2C(bus["id"], scl=Pin(bus["scl"]), sda=Pin(bus["sda"]),
              freq=bus.get("freq", 400_000))
    codec = ES7210(i2c).init()
    rx = audio.i2s_rx_tdm()
    nframes = int(24000 * ms / 1000)
    buf = bytearray(nframes * 8)
    nread = rx.readinto(buf)
    rx.deinit()
    codec.close()
    return split_tdm32(buf[:nread])
