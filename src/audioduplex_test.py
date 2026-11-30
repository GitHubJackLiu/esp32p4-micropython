"""全双工回采验证：边播放正弦，边读 ES7210 的 MIC3 回采通道。

前置：固件需编入 audio_duplex C 模块。
用法（REPL）：
    import audioduplex_test
    audioduplex_test.run(seconds=3)

判据：
  - slot0/slot2 (真实麦) 有环境声
  - slot1 (MIC3 回采) 应与播放同步 —— 有明确信号，且频率≈500Hz
  - slot3 (MIC4 悬空) 接近 0
"""

import time

import audio
import board_config as cfg
import audio_duplex as duplex
from audio.es8311 import ES8311
from audio.es7210 import split_tdm32


def run(seconds=3, freq=500, amp=0.5):
    a = cfg.I2S_AUDIO
    b = cfg.I2C_BUS[0]
    from machine import I2C, Pin

    # 1) 启动全双工 I2S（TX std 16bit + RX TDM 4slot）
    duplex.init(
        rate=24000,
        mclk_gpio=a["mclk"], bclk_gpio=a["bclk"], ws_gpio=a["lrck"],
        dout_gpio=a["dout"], din_gpio=a["din"],
        mclk_multiple=512,
    )
    print("[i] duplex:", duplex.info())

    # 2) 配置 ES8311 播放侧（12.288MHz，与 mclk_multiple=512 一致）
    i2c = I2C(b["id"], scl=Pin(b["scl"]), sda=Pin(b["sda"]),
              freq=b.get("freq", 400_000))
    dac = ES8311(i2c, pa_pin=a["pa_enable"])
    dac.init()                 # 默认 512 倍系数，与 duplex 的 mclk_multiple=512 一致
    dac.set_volume_db(-6)

    # 3) 配置 ES7210 录音侧（四麦 TDM）
    from audio.es7210 import ES7210
    adc = ES7210(i2c)
    adc.init()

    # 4) 生成一段 500Hz 正弦，循环播放；同时读回采
    tone = audio.tone(freq, 100, amp=amp)   # 100ms 一块
    raw = bytearray(64 * 8)                 # 64 帧 TDM = 512 字节
    peak = [0] * 4
    sumsq = [0] * 4
    frames_total = 0
    deadline = time.ticks_add(time.ticks_ms(), int(seconds * 1000))
    loops = 0
    while time.ticks_diff(deadline, time.ticks_ms()) > 0:
        duplex.write(tone)
        n = duplex.readinto(raw)
        if n:
            chans = split_tdm32(raw[:n])
            m = len(chans[0])
            frames_total += m
            for c in range(4):
                for v in chans[c]:
                    av = v if v >= 0 else -v
                    if av > peak[c]:
                        peak[c] = av
                    sumsq[c] += v * v
        loops += 1

    duplex.deinit()
    dac.close()
    adc.close()

    names = ("MIC1(mic1)", "MIC3(AEC ref)", "MIC2(mic2)", "MIC4(NC)")
    print("[i] played %d blocks, frames=%d" % (loops, frames_total))
    for c in range(4):
        rms = int((sumsq[c] / max(1, frames_total)) ** 0.5)
        print("    slot%d %-14s peak=%6d rms=%6d" % (c, names[c], peak[c], rms))
    print("[i] done. slot1 应随播放出现明显信号（回采通）")
