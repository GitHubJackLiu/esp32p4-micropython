"""IP2369 充电管理驱动（只读），移植自 referCode/main/ui-circle/myiic.c。

寄存器：
  0x31  状态：bit5=正在充电，bit4=充满
  0x50  电池电压低字节
  0x51  电池电压高字节   → raw = (hi<<8)|lo，单位 mV

原工程的两处细节，这里保持一致：
  1. 电压做了「取整到 10mV」：raw - (raw % 10)
  2. 电量百分比用 7.00V~8.38V（2S 锂电）线性映射，并做 10 点滑动平均

I2C 地址：手册给的是 8bit 地址 0xEA/0xEB，7bit 为 0x75。
本芯片与原工程共用**辅助 I2C 总线**（SDA=31 / SCL=30 / 100kHz），与 BQ32002 同一条。
"""

from . import Charger, register

ADDR_DEFAULT = 0x75

REG_STATE = 0x31
REG_BATV_L = 0x50
REG_BATV_H = 0x51

BIT_CHARGING = 5
BIT_FULL = 4


@register("ip2369")
class IP2369(Charger):
    def __init__(self, i2c, addr=ADDR_DEFAULT, v_min=7.00, v_max=8.38, window=10):
        self.i2c = i2c
        self.addr = addr if addr is not None else ADDR_DEFAULT
        self.v_min = v_min
        self.v_max = v_max
        self.window = max(1, int(window))
        self._hist = []
        self.percent_avg = 0

    # ---------- 内部 ----------

    def _push(self, pct):
        self._hist.append(pct)
        if len(self._hist) > self.window:
            self._hist.pop(0)
        self.percent_avg = sum(self._hist) // len(self._hist)

    # ---------- 公开接口 ----------

    def status(self):
        s0 = self.i2c.readfrom_mem(self.addr, REG_STATE, 1)[0]
        lo = self.i2c.readfrom_mem(self.addr, REG_BATV_L, 1)[0]
        hi = self.i2c.readfrom_mem(self.addr, REG_BATV_H, 1)[0]

        raw = (hi << 8) | lo
        mv = raw - (raw % 10)          # 与原工程一致，取整到 10mV
        voltage = mv / 1000.0

        span = self.v_max - self.v_min
        pct = int((voltage - self.v_min) / span * 100) if span > 0 else 0
        if pct < 0:
            pct = 0
        elif pct > 100:
            pct = 100

        self._push(pct)

        return {
            "charging": bool((s0 >> BIT_CHARGING) & 0x01),
            "full": bool((s0 >> BIT_FULL) & 0x01),
            "voltage": voltage,
            "percent": pct,
            "percent_avg": self.percent_avg,
        }

    def voltage(self):
        hi = self.i2c.readfrom_mem(self.addr, REG_BATV_H, 1)[0]
        lo = self.i2c.readfrom_mem(self.addr, REG_BATV_L, 1)[0]
        raw = (hi << 8) | lo
        return (raw - (raw % 10)) / 1000.0

    def close(self):
        self._hist = []
