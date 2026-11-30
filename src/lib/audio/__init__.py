"""音频层：codec 驱动 + I2S 便捷封装 + 测试音生成。

分层（见 docs/ADR-001 的延伸）
------------------------------
  codec 寄存器   → 本包（Python，可热改）
  PCM 数据通路   → machine.I2S（固件已打补丁：MCLK 输出 + 512 倍频）
  AEC 算法       → 后续独立 C 模块（esp-sr），不在本包

已知约束（实测得出，别再试）
----------------------------
1. ``machine.I2S`` **不能同 id 双工**：MicroPython 按 i2s_id 存单例，
   建第二个实例会先 deinit 第一个（mp_machine_i2s_make_new_instance）。
   所以播放和录音只能分时使用，边放边录必须走 C 模块。
2. MCLK 由固件补丁硬编码在 GPIO13，Python 侧无法也不需要传 ``mck``。
3. mclk_multiple 固定 512：24 kHz → 12.288 MHz。这是 ES7210 在 24 kHz
   唯一可用的档位，ES8311 也支持。

典型用法
--------
    from machine import I2C, Pin
    import board_config as cfg
    import audio

    a = cfg.I2S_AUDIO
    i2c = I2C(0, scl=Pin(cfg.I2C_BUS[0]["scl"]), sda=Pin(cfg.I2C_BUS[0]["sda"]))
    codec = audio.create("es8311", i2c, pa_pin=a["pa_enable"])
    codec.init(rate=24000).set_volume_pct(60)

    i2s = audio.i2s_tx(rate=24000)
    i2s.write(audio.tone(1000, 500))
"""

from . import es8311, es7210

CODECS = {
    "es8311": es8311.ES8311,
    "es7210": es7210.ES7210,
}


def create(codec, i2c, **kwargs):
    """按名字创建 codec 驱动实例。"""
    key = codec.lower()
    if key not in CODECS:
        raise ValueError("unknown codec %r, available: %s"
                         % (codec, sorted(CODECS)))
    return CODECS[key](i2c, **kwargs)


def available():
    return sorted(CODECS)


# ---------------------------------------------------------------
# I2S 便捷构造
# ---------------------------------------------------------------

def _pins():
    import board_config as cfg

    return cfg.I2S_AUDIO


def i2s_tx(rate=24000, ibuf=8192, bits=16):
    """创建 I2S 发送通道（P4 → ES8311）。MCLK 由固件补丁输出到 GPIO13。"""
    from machine import I2S, Pin

    a = _pins()
    return I2S(a["id"], sck=Pin(a["bclk"]), ws=Pin(a["lrck"]),
               sd=Pin(a["dout"]), mode=I2S.TX, bits=bits,
               format=I2S.STEREO, rate=rate, ibuf=ibuf)


def i2s_rx(rate=24000, ibuf=8192, bits=16):
    """创建 I2S 接收通道（ES7210 → P4）。

    注意：与 i2s_tx 不能同时存在（同 id 单例）。
    """
    from machine import I2S, Pin

    a = _pins()
    return I2S(a["id"], sck=Pin(a["bclk"]), ws=Pin(a["lrck"]),
               sd=Pin(a["din"]), mode=I2S.RX, bits=bits,
               format=I2S.STEREO, rate=rate, ibuf=ibuf)


def i2s_rx_tdm(rate=24000, ibuf=16384):
    """接收 ES7210 的 4-slot TDM 数据（用 32bit stereo 骗过 std 驱动）。

    TDM 4 slot × 16bit = 64 bit/frame，与 std stereo 2 × 32bit 物理等价。
    读回的 bytes 交给 es7210.split_tdm32() 拆成 4 路 int16：
        frames[0] = MIC1（真实麦 1）
        frames[1] = MIC3（AEC 回采，接 ES8311 OUT）
        frames[2] = MIC2（真实麦 2）
        frames[3] = MIC4（悬空）
    """
    return i2s_rx(rate=rate, ibuf=ibuf, bits=32)


# ---------------------------------------------------------------
# 测试信号
# ---------------------------------------------------------------

def tone(freq=1000, ms=500, rate=24000, amp=0.25, stereo=True):
    """生成正弦 PCM（int16 小端），可直接喂给 i2s.write()。

    stereo=True 时左右声道都填同一个样本——ES8311 是立体声 DAC，
    只填单声道会得到半速播放的错误音调。
    """
    import array
    import math

    n = int(rate * ms / 1000)
    peak = int(32767 * max(0.0, min(1.0, amp)))
    # 用 bytes 预分配（全 0 == 全静音）。
    # 注意：MicroPython 的 array 没有 .tobytes()（CPython 有），
    # 且 bytearray * int 也不支持，所以统一走 bytes 构造 + bytes(buf) 输出。
    buf = array.array("h", bytes(n * (4 if stereo else 2)))
    step = 2.0 * math.pi * freq / rate
    for i in range(n):
        v = int(peak * math.sin(step * i))
        if stereo:
            buf[2 * i] = v
            buf[2 * i + 1] = v
        else:
            buf[i] = v
    return bytes(buf)


def silence(ms=100, rate=24000, stereo=True):
    return bytes(int(rate * ms / 1000) * (4 if stereo else 2))
