"""BQ32002 RTC 驱动，移植自 referCode/main/ui-circle/myiic.c。

寄存器布局（0x00 起连续 7 字节，BCD 编码）：
  [0] 秒    bit0-3=个位  bit4-6=十位  bit7=STOP(1=停振)
  [1] 分    bit0-3=个位  bit4-6=十位  bit7=OF(1=晶振失效)
  [2] 时    bit0-3=个位  bit4-5=十位  bit6=Cent  bit7=CentEn
  [3] 星期  bit0-2 (1-7)
  [4] 日    bit0-3=个位  bit4-5=十位
  [5] 月    bit0-3=个位  bit4=十位
  [6] 年    bit0-3=个位  bit4-7=十位（基准 2000）

注意：本芯片挂**辅助 I2C 总线**（SDA=31 / SCL=30 / 100kHz），与 IP2369 同一条。
总线对象由调用方传入，驱动本身不关心是第几条总线。
"""

from . import RTC, register

ADDR_DEFAULT = 0x68
REG_TIME = 0x00


class BQ32002Error(Exception):
    pass


@register("bq32002")
class BQ32002(RTC):
    def __init__(self, i2c, addr=ADDR_DEFAULT):
        self.i2c = i2c
        self.addr = addr if addr is not None else ADDR_DEFAULT

    # ---------- 底层 ----------

    def _read7(self):
        return self.i2c.readfrom_mem(self.addr, REG_TIME, 7)

    # ---------- 公开接口 ----------

    def read(self):
        b = self._read7()
        sec = (b[0] & 0x0F) + ((b[0] >> 4) & 0x07) * 10
        minute = (b[1] & 0x0F) + ((b[1] >> 4) & 0x07) * 10
        hour = (b[2] & 0x0F) + ((b[2] >> 4) & 0x03) * 10
        week = b[3] & 0x07
        day = (b[4] & 0x0F) + ((b[4] >> 4) & 0x03) * 10
        month = (b[5] & 0x0F) + ((b[5] >> 4) & 0x01) * 10
        year = 2000 + (b[6] & 0x0F) + ((b[6] >> 4) & 0x0F) * 10
        return (year, month, day, hour, minute, sec, week)

    def write(self, year, month, day, hour, minute, second, week=1):
        if not (2000 <= year <= 2099):
            raise ValueError("年份超出 BQ32002 支持范围 2000-2099: %d" % year)
        if not (1 <= month <= 12):
            raise ValueError("月份非法: %d" % month)
        if not (1 <= day <= 31):
            raise ValueError("日期非法: %d" % day)
        if not (0 <= hour <= 23):
            raise ValueError("小时非法: %d" % hour)
        if not (0 <= minute <= 59):
            raise ValueError("分钟非法: %d" % minute)
        if not (0 <= second <= 59):
            raise ValueError("秒非法: %d" % second)

        y = year - 2000
        buf = bytes((
            ((second // 10) << 4) | (second % 10),
            ((minute // 10) << 4) | (minute % 10),
            ((hour // 10) << 4) | (hour % 10),
            week & 0x07,
            ((day // 10) << 4) | (day % 10),
            ((month // 10) << 4) | (month % 10),
            ((y // 10) << 4) | (y % 10),
        ))
        self.i2c.writeto_mem(self.addr, REG_TIME, buf)

    def diagnose(self):
        """读状态位，用于判断是否需要重新对时。"""
        b = self._read7()
        return {
            "osc_stopped": bool(b[0] >> 7),   # STOP=1 表示晶振停振
            "osc_failed": bool(b[1] >> 7),    # OF=1 表示发生过晶振失效
        }

    def valid(self):
        """时间是否可信：年份在合理范围且晶振没失效。参考原工程 need_time_init()。"""
        try:
            t = self.read()
        except OSError:
            return False
        d = self.diagnose()
        if d["osc_failed"] or d["osc_stopped"]:
            return False
        if not (2000 <= t[0] <= 2099 and 1 <= t[1] <= 12 and 1 <= t[2] <= 31):
            return False
        if t[3] > 23 or t[4] > 59 or t[5] > 59:
            return False
        return True

    def as_localtime(self):
        """转成 time 模块的 8 元组格式 (y, m, d, h, min, s, weekday, yearday)。

        BQ32002 的 week 为 1-7，time 模块 weekday 为 0-6（周一起），故减 1。
        yearday 需要月日推算，这里给 0，用 time.mktime 前请自行注意。
        """
        y, mo, d, h, mi, s, w = self.read()
        return (y, mo, d, h, mi, s, max(0, min(6, w - 1)), 0)

    def sync_from_localtime(self):
        """把系统时间写进 RTC（板子无网络时用它做粗对时）。"""
        import time

        t = time.localtime()
        self.write(t[0], t[1], t[2], t[3], t[4], t[5], t[6] + 1)

    def close(self):
        pass
