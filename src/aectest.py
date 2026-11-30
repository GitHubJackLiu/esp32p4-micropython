"""AEC 回声消除实机验证（纯 AEC，无唤醒词）。

前置：固件编入 aec + audio_duplex C 模块。
用法（REPL）：
    import aectest
    aectest.run(seconds=4)

原理：
  - 双工 I2S 播放 500Hz 正弦，同时录 24kHz 四路 TDM
  - slot0 = MIC1（真实麦，拾到喇叭声音=回声）
  - slot1 = MIC3（AEC 回采，直接接 ES8311 输出）
  - 24k → 16k 重采样（AEC 固定 16kHz）
  - 攒够一帧喂 aec.process(mic, ref) → 消回声后的近端

判据：
  - mic 原始信号 peak 大（有回声）
  - ref 原始信号 peak 大（播放参考）
  - aec 输出 peak 应明显小于 mic（回声被压掉）
"""

import time
import array
import struct

import audio
import aec
import audio_duplex as duplex
import board_config as cfg
from audio.es8311 import ES8311
from audio.es7210 import ES7210, split_tdm32


def resample_24k_to_16k(samples):
    """24k→16k 整数抽取：每 3 个样本取第 0、2 个（舍掉第 1 个）。

    用整数索引，避免 MicroPython 浮点运算拖慢主循环——之前浮点插值导致
    每块处理比播放还慢，readinto 拿不到数据，15 秒只采到 12 帧。
    """
    n = len(samples)
    out_n = n // 3
    # 输出样本数 = out_n*2，每样本 2 字节 → bytes(out_n*4)
    out = array.array("h", bytes(out_n * 4))
    j = 0
    for k in range(out_n):
        i = k * 3
        out[j] = samples[i]
        out[j + 1] = samples[i + 2]
        j += 2
    return out


def _peak(buf):
    p = 0
    for v in buf:
        a = v if v >= 0 else -v
        if a > p:
            p = a
    return p


def _as_i16(buf):
    """bytes -> array('h')，小端。"""
    n = len(buf) // 2
    out = array.array("h", bytes(n * 2))
    for i in range(n):
        out[i] = struct.unpack_from("<h", buf, i * 2)[0]
    return out


def run(seconds=4, freq=500, amp=0.5):
    a = cfg.I2S_AUDIO
    b = cfg.I2C_BUS[0]
    from machine import I2C, Pin

    duplex.init(rate=24000, mclk_multiple=512,
                mclk_gpio=a["mclk"], bclk_gpio=a["bclk"], ws_gpio=a["lrck"],
                dout_gpio=a["dout"], din_gpio=a["din"])
    print("[i] duplex:", duplex.info())

    i2c = I2C(b["id"], scl=Pin(b["scl"]), sda=Pin(b["sda"]),
              freq=b.get("freq", 400_000))
    dac = ES8311(i2c, pa_pin=a["pa_enable"]).init()
    dac.set_volume_db(-6)
    adc = ES7210(i2c).init()

    # AEC 实例（小智同款配置）
    h = aec.create(mode=aec.FD_LOW_COST, nlp=aec.NLP_VERYAGGR, filter=4)
    frame = h.chunksize()
    print("[i] AEC frame = %d samples @16kHz" % frame)

    # tone 要短：write() 是阻塞的，100ms 数据会占满整个循环周期，
    # 导致 readinto() 只读到一小段音频（实测 10 秒只采到 8 帧）。
    tone = audio.tone(freq, 10, amp=amp)
    raw = bytearray(128 * 8)  # 128 帧 TDM，每帧 8 字节
    mic_peak = ref_peak = out_peak = 0
    n_frames = 0

    # 累积缓冲：攒够一帧再 process
    mic_acc = array.array("h")
    ref_acc = array.array("h")

    deadline = time.ticks_add(time.ticks_ms(), int(seconds * 1000))
    while time.ticks_diff(deadline, time.ticks_ms()) > 0:
        duplex.write(tone)
        n = duplex.readinto(raw)
        if not n:
            continue

        chans = split_tdm32(raw[:n])
        mic_acc.extend(resample_24k_to_16k(chans[0]))   # MIC1
        ref_acc.extend(resample_24k_to_16k(chans[1]))   # MIC3 回采

        # 攒够整帧才处理
        while len(mic_acc) >= frame and len(ref_acc) >= frame:
            m = mic_acc[:frame]
            r = ref_acc[:frame]
            # MicroPython array 不支持 del 切片，用切片重组
            mic_acc = array.array("h", mic_acc[frame:])
            ref_acc = array.array("h", ref_acc[frame:])

            out = _as_i16(h.process(bytes(m), bytes(r)))
            mp, rp, op = _peak(m), _peak(r), _peak(out)
            if mp > mic_peak: mic_peak = mp
            if rp > ref_peak: ref_peak = rp
            if op > out_peak: out_peak = op
            n_frames += 1

    h.destroy()
    duplex.deinit()
    dac.close()
    adc.close()

    print("[i] AEC frames = %d" % n_frames)
    print("    MIC1 raw peak = %6d  (含播放回声)" % mic_peak)
    print("    MIC3 ref peak = %6d  (播放参考)" % ref_peak)
    print("    AEC out peak  = %6d  (消回声后)" % out_peak)
    if n_frames and out_peak < mic_peak * 0.5:
        print("[OK] echo suppressed")
    else:
        print("[!] suppression weak, check mic/ref alignment")
