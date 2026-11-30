"""ES7210 四通道 ADC 驱动（麦克风 / 录音侧），纯 Python 实现。

来源：esp_codec_dev 的 device/es7210/es7210.c + es7210_reg.h（v5.x），
按本板配置移植。寄存器序列可热改，不用重编固件。

工作模式（对齐小智 xiaozhi-esp32 的 box_audio_codec）
-----------------------------------------------------
  slave 模式：P4 出 MCLK / BCLK / LRCK，ES7210 只管采样后往 DIN 线上送数据
  **四路全开**：MIC1/MIC2 = 真实麦，MIC3 = AEC 回采（RC 网络接 ES8311 OUTN/OUTP）
  REG12 SDOUT_MODE=10 → TDM I2S/Left Justified，四路都从 SDOUT1 输出
  默认增益 30 dB，每 slot 16 bit

TDM slot 顺序（小智源码注释 + datasheet Figure 2e）
---------------------------------------------------
    slot0 = MIC1（真实麦 1）
    slot1 = MIC3（AEC 回采）  ← 小智 input_reference 取的就是这一路
    slot2 = MIC2（真实麦 2）
    slot3 = MIC4（悬空）

**为什么必须 TDM**：REG12 SDOUT_MODE=00（默认）时 ADC12→SDOUT1、ADC34→SDOUT2，
本板 DIN 只接 SDOUT1，只能拿到 MIC1/MIC2，MIC3 回采在物理上根本到不了 P4。

关键约束
--------
1. **slave 模式下 config_sample 直接返回** —— 时钟系数由 P4 的 I2S 提供，
   ES7210 内部只要 open 时的默认分频（REG02=0xc1, REG07=0x20）即可。
   所以不需要像 ES8311 那样维护 coeff_div 表。
2. **同 id 单例** —— `machine.I2S(0)` 只能存在一个实例。建 `i2s_rx()` 会
   deinit 掉 `i2s_tx()`。播放与录音必须分时用。
3. I2C 地址：头文件里的 `ES7210_CODEC_DEFAULT_ADDR = 0x80` 是 **8-bit** 形式；
   MicroPython 的 `I2C` 用 7-bit，即 **0x40**（board_config.I2C_DEVICES 已记）。
4. **RX 必须用 32bit stereo 收 TDM**：MicroPython 的 `machine.I2S` 没有 TDM 模式，
   但 TDM 4 slot × 16bit = 64 bit/frame，与 std stereo 2 × 32bit 物理时钟一致。
   读到的每个 int32 里，低半字是 slot0(MIC1)，高半字是 slot1(MIC3 回采)。
   用 `split_tdm32()` 拆成 4 路 int16。

寄存器写入全部走 I2C（地址 0x40，8 位寄存器地址）。
"""

# ---- 寄存器地址（与 es7210_reg.h 一致） ----
REG_RESET = 0x00
REG_CLOCK_OFF = 0x01
REG_MAINCLK = 0x02
REG_MASTER_CLK = 0x03
REG_LRCK_DIVH = 0x04
REG_LRCK_DIVL = 0x05
REG_POWER_DOWN = 0x06
REG_OSR = 0x07
REG_MODE_CONFIG = 0x08
REG_TIME_CONTROL0 = 0x09
REG_TIME_CONTROL1 = 0x0A
REG_SDP_INTERFACE1 = 0x11
REG_SDP_INTERFACE2 = 0x12
REG_ADC_AUTOMUTE = 0x13
REG_ADC34_MUTERANGE = 0x14
REG_ADC34_HPF2 = 0x20
REG_ADC34_HPF1 = 0x21
REG_ADC12_HPF1 = 0x22
REG_ADC12_HPF2 = 0x23
REG_ANALOG = 0x40
REG_MIC12_BIAS = 0x41
REG_MIC34_BIAS = 0x42
REG_MIC1_GAIN = 0x43
REG_MIC2_GAIN = 0x44
REG_MIC3_GAIN = 0x45
REG_MIC4_GAIN = 0x46
REG_MIC1_POWER = 0x47
REG_MIC2_POWER = 0x48
REG_MIC3_POWER = 0x49
REG_MIC4_POWER = 0x4A
REG_MIC12_POWER = 0x4B
REG_MIC34_POWER = 0x4C

# 麦克风位掩码（与 es7210_reg.h 一致）
MIC1 = 0x01
MIC2 = 0x02
MIC3 = 0x04
MIC4 = 0x08
MIC_ALL = MIC1 | MIC2 | MIC3 | MIC4

# 增益码（与 es7210_reg.h 的 es7210_gain_value_t 一致）
GAIN_CODES = (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14)
GAIN_DB = (0, 3, 6, 9, 12, 15, 18, 21, 24, 27, 30, 33, 34.5, 36, 37.5)


def _gain_code(db):
    """dB → 增益码。照搬 esp_codec_dev 的 get_db()。"""
    db += 0.5
    if db < 33:
        idx = 0 if db < 3 else int(db / 3)
        return GAIN_CODES[min(idx, 10)]
    if db < 34.5:
        return GAIN_CODES[11]
    if db < 36:
        return GAIN_CODES[12]
    if db < 37:
        return GAIN_CODES[13]
    return GAIN_CODES[14]


def split_tdm32(buf):
    """把 32bit stereo 读回的 bytes 拆成 4 路 int16（TDM slot0..3）。

    物理帧：LRCK 一次 = 64 bit = 4 × 16bit slot。
    32bit stereo 把它当成 2 个 int32，**I2S MSB 左对齐**：
        int32[0] 高16 = slot0(MIC1), 低16 = slot1(MIC3 回采)
        int32[1] 高16 = slot2(MIC2), 低16 = slot3(MIC4)

    实测确认：按低16=slot0 拆会得到静音的 MIC1/2 和有信号的 MIC4，
    反过来才对——32bit 容器里第一个 16bit slot 占高位。

    小智只取 ch0=slot0(真实麦) 与 ch1=slot1(回采)，对应这里
    `frames[0]` 与 `frames[1]`。

    返回 `[mic1, mic3_ref, mic2, mic4]` 四个 array('h')。
    """
    import array
    import struct

    n = len(buf) // 8                    # 每帧 2 × int32 = 8 字节
    frames = [array.array("h", bytes(2 * n)) for _ in range(4)]
    for i in range(n):
        # 小端：低 4 字节 = int32[0]，高 4 字节 = int32[1]
        w0 = struct.unpack_from("<I", buf, i * 8)[0]
        w1 = struct.unpack_from("<I", buf, i * 8 + 4)[0]
        frames[0][i] = _s16(w0 >> 16)      # slot0 = MIC1
        frames[1][i] = _s16(w0)            # slot1 = MIC3 (AEC ref)
        frames[2][i] = _s16(w1 >> 16)      # slot2 = MIC2
        frames[3][i] = _s16(w1)            # slot3 = MIC4
    return frames


def _s16(v):
    """无符号 16bit → 有符号 int16。"""
    v &= 0xFFFF
    return v - 0x10000 if v >= 0x8000 else v


class ES7210:
    """ES7210 ADC 驱动。默认 0x40、四麦全开、30 dB、slave、TDM I2S 输出。"""

    def __init__(self, i2c, addr=0x40, mic_mask=MIC_ALL, gain_db=30.0):
        self.i2c = i2c
        self.addr = addr
        self.mic_mask = mic_mask & MIC_ALL
        if not self.mic_mask:
            self.mic_mask = MIC_ALL
        self.gain_code = _gain_code(gain_db)
        self.rate = 0
        self.bits = 16
        self.inited = False
        self.enabled = False
        self.off_reg = 0x3F

    # ---------- 底层读写 ----------

    def _w(self, reg, val):
        self.i2c.writeto_mem(self.addr, reg, bytes((val & 0xFF,)))

    def _r(self, reg):
        return self.i2c.readfrom_mem(self.addr, reg, 1)[0]

    def _set_bits(self, reg, mask, val):
        v = self._r(reg) & ~mask
        self._w(reg, v | (val & mask))

    # ---------- 麦克风选择 ----------

    def _select_mics(self):
        """照搬 es7210_mic_select()：开时钟、开电源、设增益。"""
        m = self.mic_mask
        mic_num = 0
        for i in range(4):
            self._set_bits(REG_MIC1_GAIN + i, 0x10, 0x00)   # 先关全部 PGA
            if m & (1 << i):
                mic_num += 1
        self._w(REG_MIC12_POWER, 0xFF)
        self._w(REG_MIC34_POWER, 0xFF)

        if m & MIC1:
            self._set_bits(REG_CLOCK_OFF, 0x0B, 0x00)
            self._w(REG_MIC12_POWER, 0x00)
            self._set_bits(REG_MIC1_GAIN, 0x10, 0x10)
            self._set_bits(REG_MIC1_GAIN, 0x0F, self.gain_code)
        if m & MIC2:
            self._set_bits(REG_CLOCK_OFF, 0x0B, 0x00)
            self._w(REG_MIC12_POWER, 0x00)
            self._set_bits(REG_MIC2_GAIN, 0x10, 0x10)
            self._set_bits(REG_MIC2_GAIN, 0x0F, self.gain_code)
        if m & MIC3:
            self._set_bits(REG_CLOCK_OFF, 0x15, 0x00)
            self._w(REG_MIC34_POWER, 0x00)
            self._set_bits(REG_MIC3_GAIN, 0x10, 0x10)
            self._set_bits(REG_MIC3_GAIN, 0x0F, self.gain_code)
        if m & MIC4:
            self._set_bits(REG_CLOCK_OFF, 0x15, 0x00)
            self._w(REG_MIC34_POWER, 0x00)
            self._set_bits(REG_MIC4_GAIN, 0x10, 0x10)
            self._set_bits(REG_MIC4_GAIN, 0x0F, self.gain_code)

        # >=3 通道进 TDM I2S（SDOUT_MODE=10 → 四路都从 SDOUT1 出）
        # 默认 00 会把 ADC34 送到 SDOUT2，本板没接，MIC3 回采就拿不到。
        self._w(REG_SDP_INTERFACE2, 0x02 if mic_num >= 3 else 0x00)
        return mic_num

    # ---------- 初始化 ----------

    def init(self, rate=24000, bits=16):
        """完整初始化：复位 → slave 配置 → 选麦 → 设格式 → 启动 ADC。"""
        # ---- open 序列 ----
        self._w(REG_RESET, 0xFF)
        self._w(REG_RESET, 0x41)
        self._w(REG_CLOCK_OFF, 0x3F)
        self._w(REG_TIME_CONTROL0, 0x30)
        self._w(REG_TIME_CONTROL1, 0x30)
        self._w(REG_ADC12_HPF2, 0x2A)
        self._w(REG_ADC12_HPF1, 0x0A)
        self._w(REG_ADC34_HPF2, 0x0A)
        self._w(REG_ADC34_HPF1, 0x2A)

        # slave 模式：REG08 bit0 = 0
        self._set_bits(REG_MODE_CONFIG, 0x01, 0x00)

        # 模拟与电源默认值
        self._w(REG_ANALOG, 0x43)
        self._w(REG_MIC12_BIAS, 0x70)
        self._w(REG_MIC34_BIAS, 0x70)
        self._w(REG_OSR, 0x20)
        self._w(REG_MAINCLK, 0xC1)

        self._select_mics()
        self.set_gain(30.0)
        # 保存 mic_select 之后的 CLOCK_OFF 值，start 时按它恢复
        self.off_reg = self._r(REG_CLOCK_OFF)

        # ---- set_fs ----
        self.rate = rate
        self.bits = bits
        if bits == 16:
            self._set_bits(REG_SDP_INTERFACE1, 0x60, 0x60)
        elif bits == 24:
            self._set_bits(REG_SDP_INTERFACE1, 0x60, 0x00)
        elif bits == 32:
            self._set_bits(REG_SDP_INTERFACE1, 0x60, 0x80)
        else:
            raise ValueError("bits must be 16, 24 or 32")
        self._set_bits(REG_SDP_INTERFACE1, 0x03, 0x00)   # I2S 标准格式
        # slave 模式：config_sample 直接返回，无需配 LRCK 分频

        self.inited = True
        self.enable(True)
        return self

    # ---------- 控制 ----------

    def enable(self, on=True):
        """启动 / 停止 ADC。stop 会关掉所有麦克风电源。"""
        if not self.inited:
            raise RuntimeError("ES7210 not initialized")
        if on == self.enabled:
            return self
        if on:
            self._w(REG_CLOCK_OFF, self.off_reg)
            self._w(REG_POWER_DOWN, 0x00)
            self._w(REG_ANALOG, 0x43)
            self._w(REG_MIC1_POWER, 0x08)
            self._w(REG_MIC2_POWER, 0x08)
            self._w(REG_MIC3_POWER, 0x08)
            self._w(REG_MIC4_POWER, 0x08)
            self._select_mics()
            self._w(REG_ANALOG, 0x43)
            self._w(REG_RESET, 0x71)
            self._w(REG_RESET, 0x41)
        else:
            for reg in (REG_MIC1_POWER, REG_MIC2_POWER, REG_MIC3_POWER,
                        REG_MIC4_POWER, REG_MIC12_POWER, REG_MIC34_POWER):
                self._w(reg, 0xFF)
            self._w(REG_ANALOG, 0xC0)
            self._w(REG_CLOCK_OFF, 0x7F)
            self._w(REG_POWER_DOWN, 0x07)
        self.enabled = on
        return self

    def set_gain(self, db=30.0):
        """设置所有已选麦克风增益（0 / 3 / 6 ... 37.5 dB，自动就近取档）。"""
        self.gain_code = _gain_code(db)
        for i in range(4):
            if self.mic_mask & (1 << i):
                self._set_bits(REG_MIC1_GAIN + i, 0x0F, self.gain_code)
        return self.gain_code

    def set_channel_gain(self, mic, db=30.0):
        """单通道增益。mic 传 MIC1 / MIC2 / ... 或组合。"""
        code = _gain_code(db)
        for i in range(4):
            if (mic & (1 << i)) and (self.mic_mask & (1 << i)):
                self._set_bits(REG_MIC1_GAIN + i, 0x0F, code)
        return code

    def mute(self, on=True):
        """ADC 静音 —— 清/置 REG14、REG15 的 bit0+bit1。"""
        val = 0x03 if on else 0x00
        self._set_bits(REG_ADC34_MUTERANGE, 0x03, val)
        self._set_bits(REG_ADC_AUTOMUTE, 0x03, val)
        return self

    def read_status(self):
        return {
            "reset(0x00)": self._r(REG_RESET),
            "clock_off(0x01)": self._r(REG_CLOCK_OFF),
            "mode(0x08)": self._r(REG_MODE_CONFIG),
            "sdp1(0x11)": self._r(REG_SDP_INTERFACE1),
            "sdp2(0x12)": self._r(REG_SDP_INTERFACE2),
            "analog(0x40)": self._r(REG_ANALOG),
            "mic1_gain(0x43)": self._r(REG_MIC1_GAIN),
            "mic2_gain(0x44)": self._r(REG_MIC2_GAIN),
            "mic12_pwr(0x4B)": self._r(REG_MIC12_POWER),
        }

    def dump(self, end=0x4C):
        """dump 前 end+1 个寄存器，排查用。"""
        return {reg: self._r(reg) for reg in range(end + 1)}

    def close(self):
        if self.enabled:
            self.enable(False)
        self._w(REG_RESET, 0x00)
        self.inited = False
