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
  - 每帧喂 aec.process(mic, ref) → 消回声后的近端

判据：
  - mic 原始信号 peak 大（有回声）
  - ref 原始信号 peak 大（播放参考）
  - aec 输出 peak 应明显小于 mic（回声被压掉）
"""

import time
import array

import audio
import aec
import audio_duplex as duplex
import board_config as cfg
from audio.es8311 import ES8311
from audio.es7210 import ES7210, split_tdm32


def resample_24k_to_16k(samples):
    """线性插值 24k→16k（3 取 2）。输入 array('h')，输出 array('h')。"""
    n = len(samples)
    out_n = n * 2 // 3
    out = array.array("h", bytes(out_n * 2))
    for i in range(out_n):
        # 源位置 i * 1.5，取相邻两点线性插值
        src = i * 3 / 2.0
        i0 = int(src)
        frac = src - i0
        i1 = i0 + 1 if i0 + 1 < n else i0
        v = samples[i0] * (1 - frac) + samples[i1] * frac
        out[i] = int(v)
    return out


def _peak(buf):
    p = 0
    for v in buf:
        a = v if v >= 0 else -v
        if a > p:
            p = a
    return p


def run(seconds=4, freq=500, amp=0.5):
    a = cfg.I2S_AUDIO
    b = cfg.I2C_BUS[0]
    from machine import I2C, Pin

    # 1) 全双工 I2S
    duplex.init(rate=24000, mclk_multiple=512,
                mclk_gpio=a["mclk"], bclk_gpio=a["bclk"], ws_gpio=a["lrck"],
                dout_gpio=a["dout"], din_gpio=a["din"])
    print("[i] duplex:", duplex.info())

    # 2) codec
    i2c = I2C(b["id"], scl=Pin(b["scl"]), sda=Pin(b["sda"]),
              freq=b.get("freq", 400_000))
    dac = ES8311(i2c, pa_pin=a["pa_enable"]).init()
    dac.set_volume_db(-6)
    adc = ES7210(i2c).init()

    # 3) AEC 实例（小智同款：全双工低开销 + 最强 NLP）
    h = aec.create(mode=aec.FD_LOW_COST, nlp=aec.NLP_VERYAGGR, filter=4)
    frame = h.chunksize()
    print("[i] AEC frame = %d samples @16kHz" % frame)

    # 4) 播放 + 录音 + AEC
    tone = audio.tone(freq, 100, amp=amp)
    raw = bytearray(64 * 8)   # 64 帧 TDM，每帧 8 字节
    mic_peak = 0
    ref_peak = 0
    out_peak = 0
    n_frames = 0
    carry_mic = None          # 跨块残差，保证重采样连续（mic/ref 分开）
    carry_ref = None

    deadline = time.ticks_add(time.ticks_ms(), int(seconds * 1000))
    while time.ticks_diff(deadline, time.ticks_ms()) > 0:
        duplex.write(tone)
        n = duplex.readinto(raw)
        if not n:
            continue
        chans = split_tdm32(raw[:n])
        mic24 = chans[0]      # MIC1 真实麦（含回声）
        ref24 = chans[1]      # MIC3 回采（播放参考）

        # 拼上上次的残差后重采样
        if carry_mic is not None:
            merged = array.array("h", carry_mic)
            merged.extend(mic24)
            merged_ref = array.array("h", carry_ref)
            merged_ref.extend(ref24)
        else:
            merged = mic24
            merged_ref = ref24

        mic16 = resample_24k_to_16k(merged)
        ref16 = resample_24k_to_16k(merged_ref)

        # 按 AEC 帧长逐帧处理
        nchunk = len(mic16) // frame
        for k in range(nchunk):
            m = mic16[k * frame:(k + 1) * frame]
            r = ref16[k * frame:(k + 1) * frame]
            out = h.process(bytes(m), bytes(r))
            o = array.array("h")
            import struct
            for j in range(frame):
                o.append(struct.unpack_from("<h", out, j * 2)[0])
            mp = _peak(m)
            rp = _peak(r)
            op = _peak(o)
            if mp > mic_peak: mic_peak = mp
            if rp > ref_peak: ref_peak = rp
            if op > out_peak: out_peak = op
            n_frames += 1

        # 保留尾部作为下次残差（mic/ref 各自保留）
        keep = min(len(mic24), frame * 3 // 2)
        carry_mic = mic24[-keep:] if keep else None
        carry_ref = ref24[-keep:] if keep else None

    h.destroy()
    duplex.deinit()
    dac.close()
    adc.close()

    print("[i] AEC frames = %d" % n_frames)
    print("    MIC1 raw peak = %6d  (含播放回声)" % mic_peak)
    print("    MIC3 ref peak = %6d  (播放参考)" % ref_peak)
    print("    AEC out peak  = %6d  (消回声后)" % out_peak)
    if out_peak < mic_peak * 0.5:
        print("[✔] 回声明显被抑制")
    else:
        print("[!] 抑制不明显，检查 ref 是否与 mic 对齐")
