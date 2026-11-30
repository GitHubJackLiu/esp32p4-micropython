"""ES8311 音频 codec 驱动（DAC / 播放侧），纯 Python 实现。

来源：esp_codec_dev 的 device/es8311/es8311.c（v5.x），按平台定位移植到
Python —— 寄存器序列可热改，改音量/采样率不用重编固件。

工作模式（与本板一致）
----------------------
  slave 模式：P4 出 MCLK / BCLK / LRCK，ES8311 仅作从设备
  use_mclk   ：使用外部 MCLK（GPIO13）
  仅 DAC     ：只做播放；ADC 侧关闭（本板模拟输入未用于录音，
               录音走 ES7210）

时钟约束（重要）
----------------
ES8311 要求 MCLK 是采样率的整数倍，且必须在 coeff_div 表里。
24 kHz 下这张表只有 6144000 / 12288000 / 18432000 三个值，
**没有 6.144M 之外的 256 倍档**（256×24k = 6.144M 是对应的）。
本板固件（patches/fix_i2s_mclk.py）已把 I2S 的 mclk_multiple 设为 512，
即 24 kHz 时 MCLK = 12.288 MHz，正好命中 12288000 档。

寄存器写入全部走 I2C（地址 0x18，8 位寄存器地址）。
"""

import time

from machine import I2C, Pin

# ---- 寄存器地址（与 es8311_reg.h 一致，值即偏移） ----
REG_RESET = 0x00
REG_CLK01 = 0x01
REG_CLK02 = 0x02
REG_CLK03 = 0x03
REG_CLK04 = 0x04
REG_CLK05 = 0x05
REG_CLK06 = 0x06
REG_CLK07 = 0x07
REG_CLK08 = 0x08
REG_SDPIN = 0x09      # DAC 串口
REG_SDPOUT = 0x0A     # ADC 串口
REG_SYS0B = 0x0B
REG_SYS0C = 0x0C
REG_SYS0D = 0x0D
REG_SYS0E = 0x0E
REG_SYS10 = 0x10
REG_SYS11 = 0x11
REG_SYS12 = 0x12
REG_SYS13 = 0x13
REG_SYS14 = 0x14
REG_ADC15 = 0x15
REG_ADC16 = 0x16
REG_ADC17 = 0x17
REG_ADC1B = 0x1B
REG_ADC1C = 0x1C
REG_DAC31 = 0x31
REG_DAC32 = 0x32
REG_DAC37 = 0x37
REG_GPIO44 = 0x44
REG_GP45 = 0x45

# coeff_div 表的可用条目，键为 (采样率, MCLK)。
# 值 = (pre_div, pre_multi, adc_div, dac_div, fs_mode, lrck_h, lrck_l,
#        bclk_div, adc_osr, dac_osr)
#
# 来源：esp_codec_dev/device/es8311/es8311.c 的 coeff_div[]。
# 注意 MCLK/rate 比例只能是表里存在的档位，常见为 256 与 512：
#   24 kHz   + 12.288 MHz = 512 倍  ← 本板采用（ES7210 在 24k 只认这一档）
#   22.05 kHz+ 5.6448 MHz = 256 倍  ← Waveshare BSP 的默认值
#   22.05 kHz+ 11.2896 MHz= 512 倍
CLK_TABLE = {
    (24000, 12288000): (2, 1, 1, 1, 0x00, 0x00, 0xFF, 4, 0x10, 0x10),
    # 双工模块 audio_duplex 用 mclk_multiple=256（6.144MHz @24k），
    # 官方 coeff_div 有这一档，仅 DAC 侧用到（ADC 关闭）。
    (24000, 6144000): (1, 1, 1, 1, 0x00, 0x00, 0xFF, 4, 0x10, 0x10),
    (22050, 5644800): (1, 1, 1, 1, 0x00, 0x00, 0xFF, 4, 0x10, 0x10),
    (22050, 11289600): (2, 1, 1, 1, 0x00, 0x00, 0xFF, 4, 0x10, 0x10),
    (16000, 12288000): (3, 1, 1, 1, 0x00, 0x00, 0xFF, 4, 0x10, 0x20),
    (8000, 12288000): (6, 1, 1, 1, 0x00, 0x00, 0xFF, 4, 0x10, 0x20),
}


def _pick_clk(rate, mclk=None):
    """选一条系数表条目。mclk 不给时优先选比例最大（512 倍）的那条。"""
    if mclk is not None:
        if (rate, mclk) not in CLK_TABLE:
            raise ValueError("no coeff for rate=%s mclk=%s; available: %s"
                             % (rate, mclk, sorted(CLK_TABLE)))
        return rate, mclk
    cands = sorted(k for k in CLK_TABLE if k[0] == rate)
    if not cands:
        raise ValueError("unsupported rate %s; available rates: %s"
                         % (rate, sorted({r for r, _ in CLK_TABLE})))
    return cands[-1]

_PRE_MULTI_CODE = {1: 0, 2: 1, 4: 2, 8: 3}

# ---- 音量寄存器换算（REG_DAC32 = 0x32）----
# 来源：esp_codec_dev/device/es8311/es8311.c 的 vol_range：
#   min = {vol 0x00, -95.5 dB}, max = {vol 0xFF, +32.0 dB}
# 即寄存器值越大声音越大，每步 0.5 dB。
# 之前的 bug：误以为 0x00 == 0 dB，set_volume_db(0) 写 0x00 → 实际 -95.5 dB
# 静音，表现就是"时钟全对、mute 有哒声、但持续播放完全无声"。
VOL_MIN_DB = -95.5
VOL_MAX_DB = 32.0
VOL_UNITY_DB = 0.0        # 0 dB 对应 0xBF（191），不削波的最大档
VOL_STEP_DB = 0.5
VOL_MAX_CODE = 0xFF


def _db_to_reg(db):
    """dB → DAC32 寄存器值。钳位到 [-95.5, +32.0] dB。"""
    db = max(VOL_MIN_DB, min(VOL_MAX_DB, float(db)))
    code = int(round((db - VOL_MIN_DB) / VOL_STEP_DB))
    return max(0, min(VOL_MAX_CODE, code))


class ES8311:
    """ES8311 DAC 驱动。默认按本板参数：I2C 0x18、PA 在 GPIO53 高有效。"""

    def __init__(self, i2c, addr=0x18, pa_pin=53, pa_reverted=False):
        self.i2c = i2c
        self.addr = addr
        self.rate = 0
        self.mclk_hz = 0
        self.inited = False
        self._pa = None
        if pa_pin is not None:
            level = 1 if pa_reverted else 0
            self._pa = Pin(pa_pin, Pin.OUT, value=level)
            self._pa_reverted = pa_reverted

    # ---------- 底层读写 ----------

    def _w(self, reg, val):
        self.i2c.writeto_mem(self.addr, reg, bytes((val & 0xFF,)))

    def _r(self, reg):
        return self.i2c.readfrom_mem(self.addr, reg, 1)[0]

    def _set_bits(self, reg, mask, val):
        v = self._r(reg) & ~mask
        self._w(reg, v | (val & mask))

    # ---------- PA ----------

    def pa(self, on):
        """功放使能。本板 PA 高有效（BSP 里 pa_reverted=false）。"""
        if self._pa is None:
            return
        self._pa.value((0 if self._pa_reverted else 1) if on else
                       (1 if self._pa_reverted else 0))

    # ---------- 初始化 ----------

    def init_duplex(self, rate=24000, bits=16):
        """配合 audio_duplex C 模块（mclk_multiple=256 → 6.144MHz @24k）。"""
        return self.init(rate=rate, bits=bits, mclk=rate * 256, use_mclk=True)

    def init(self, rate=24000, bits=16, mclk=None, use_mclk=True):
        """完整初始化（open + 采样率 + 格式 + 启动 + 打开 PA）。

        rate 必须落在 CLK_TABLE 里；mclk 不给时自动选最大比例（512 倍）。
        配不上时直接抛 ValueError，宁可直接报错，也不要静默按默认值
        跑出一个错误音调。

        use_mclk=False：不依赖外部 MCLK，内部时钟改从 SCLK（BCLK）派生
        （REG01 bit7=1，REG02 的 pre_multi 被强制为 8）。
        这是排查 MCLK 缺失时的旁路手段——若此模式能出声，说明 I2S 数据、
        DAC、模拟输出、PA 全部正常，问题只在 MCLK。
        """
        rate, mclk = _pick_clk(rate, mclk)
        (pre_div, pre_multi, adc_div, dac_div, fs_mode,
         lrck_h, lrck_l, bclk_div, adc_osr, dac_osr) = CLK_TABLE[(rate, mclk)]
        self.rate = rate
        self.mclk_hz = mclk
        self.use_mclk = use_mclk
        # REG01: bit7 = 1 表示不用外部 MCLK（从 SCLK 派生）；bit6 = MCLK 反相
        reg01 = 0x3F if use_mclk else (0x3F | 0x80)

        # ---- open 序列（slave / use_mclk / 非反相 / 内部参考）----
        self._w(REG_CLK01, 0x30)
        self._w(REG_CLK02, 0x00)
        self._w(REG_CLK03, 0x10)
        self._w(REG_ADC16, 0x24)
        self._w(REG_CLK04, 0x10)
        self._w(REG_CLK05, 0x00)
        self._w(REG_SYS0B, 0x00)
        self._w(REG_SYS0C, 0x00)
        self._w(REG_SYS10, 0x1F)
        self._w(REG_SYS11, 0x7F)
        self._w(REG_RESET, 0x80)

        # slave 模式：REG00 bit6 = 0
        v = self._r(REG_RESET) & 0xBF
        self._w(REG_RESET, v)

        # REG01: use_mclk=true → bit7=0；invert_mclk=false → bit6=0
        self._w(REG_CLK01, reg01)
        # REG06: invert_sclk=false → bit5=0
        self._set_bits(REG_CLK06, 0x20, 0x00)

        self._w(REG_SYS13, 0x10)
        self._w(REG_ADC1B, 0x0A)
        self._w(REG_ADC1C, 0x6A)
        self._w(REG_GPIO44, 0x50)   # 内部参考 ADCL + DACR

        # ---- 采样率（config_sample）----
        datmp = _PRE_MULTI_CODE.get(pre_multi, 0)
        if not use_mclk:
            datmp = 3          # 与 esp_codec_dev 一致：不用 MCLK 时强制 pre_multi=8
        v = (self._r(REG_CLK02) & 0x07) | ((pre_div - 1) << 5) | (datmp << 3)
        self._w(REG_CLK02, v)
        self._w(REG_CLK05, ((adc_div - 1) << 4) | (dac_div - 1))
        self._w(REG_CLK03, (self._r(REG_CLK03) & 0x80) | (fs_mode << 6) | adc_osr)
        self._w(REG_CLK04, (self._r(REG_CLK04) & 0x80) | dac_osr)
        self._w(REG_CLK07, (self._r(REG_CLK07) & 0xC0) | lrck_h)
        self._w(REG_CLK08, lrck_l)
        if bclk_div < 19:
            self._w(REG_CLK06, (self._r(REG_CLK06) & 0xE0) | (bclk_div - 1))
        else:
            self._w(REG_CLK06, (self._r(REG_CLK06) & 0xE0) | bclk_div)

        # ---- 格式（I2S 标准）----
        self._set_bits(REG_SDPIN, 0x03, 0x00)
        self._set_bits(REG_SDPOUT, 0x03, 0x00)
        # ---- 位宽 ----
        if bits == 16:
            self._set_bits(REG_SDPIN, 0x0C, 0x0C)
            self._set_bits(REG_SDPOUT, 0x0C, 0x0C)
        elif bits == 24:
            self._set_bits(REG_SDPIN, 0x1C, 0x00)
            self._set_bits(REG_SDPOUT, 0x1C, 0x00)
        else:
            raise ValueError("bits must be 16 or 24")

        # ---- start 序列（DAC 模式）----
        self._w(REG_RESET, 0x80)
        self._w(REG_CLK01, reg01)
        # DAC 使能：SDPIN bit6=0；ADC 关闭：SDPOUT bit6=1
        dac_iface = self._r(REG_SDPIN) & 0xBF
        adc_iface = (self._r(REG_SDPOUT) & 0xBF) | 0x40
        self._w(REG_SDPIN, dac_iface)
        self._w(REG_SDPOUT, adc_iface)

        self._w(REG_ADC17, 0xBF)
        self._w(REG_SYS0E, 0x02)
        self._w(REG_SYS12, 0x00)
        self._w(REG_SYS14, 0x1A)
        self._set_bits(REG_SYS14, 0x40, 0x00)   # digital_mic = false
        self._w(REG_SYS0D, 0x01)
        self._w(REG_ADC15, 0x40)
        self._w(REG_DAC37, 0x08)
        self._w(REG_GP45, 0x00)

        self.inited = True
        # ES8311 复位后 DAC32 默认为 0x00（-95.5 dB 静音），必须显式给一个
        # 可用音量，否则即使 I2S 数据、DAC、PA 全正常也听不到任何声音。
        self.set_volume_db(VOL_UNITY_DB)
        self.pa(True)
        return self

    # ---------- 控制 ----------

    def set_volume_db(self, db):
        """DAC 音量（dB）。

        DAC32 寄存器：0x00 = -95.5 dB（静音），0xFF = +32 dB，每步 0.5 dB。
        常用：0 dB → 0xBF；-6 dB → 0xB3；-20 dB → 0x9F。
        """
        reg = _db_to_reg(db)
        self._w(REG_DAC32, reg)
        return reg

    def set_volume_pct(self, pct):
        """0..100 线性映射到 -95.5..0 dB（上限 0 dB，避免 +dB 削波）。"""
        pct = max(0, min(100, int(pct)))
        db = VOL_MIN_DB + (VOL_UNITY_DB - VOL_MIN_DB) * pct / 100.0
        return self.set_volume_db(db)

    def mute(self, on=True):
        """静音开关。与 esp_codec_dev 一致：清/置 REG31 的 bit5+bit6。"""
        v = self._r(REG_DAC31) & 0x9F
        self._w(REG_DAC31, v | (0x60 if on else 0x00))
        self.pa(not on)

    def read_status(self):
        """读取几个关键寄存器，用于排查链路。"""
        return {
            "reset(0x00)": self._r(REG_RESET),
            "clk01(0x01)": self._r(REG_CLK01),
            "clk02(0x02)": self._r(REG_CLK02),
            "sdpin(0x09)": self._r(REG_SDPIN),
            "sdpout(0x0A)": self._r(REG_SDPOUT),
            "sys12(0x12)": self._r(REG_SYS12),
            "dac32(0x32)": self._r(REG_DAC32),
        }

    def close(self):
        self.pa(False)
        self._w(REG_RESET, 0x00)
        self.inited = False
