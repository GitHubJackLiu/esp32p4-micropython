"""GT911 电容触摸驱动（Goodix）。

寄存器要点：
  0x814E  状态：bit7=坐标就绪，低 4 位=触点数；读完后写 0 清除
  0x8150  第一个触点，每点 8 字节：
          [0] track id  [1:2] X(LE)  [3:4] Y(LE)  [5:6] size  [7] 保留

注意：GT911 使用 16 位寄存器地址，MicroPython 必须显式 addrsize=16，
     否则默认按 8 位地址发，通信必失败。
"""

import time

from machine import Pin

from . import Touch, register

REG_STATUS = 0x814E
REG_POINT0 = 0x8150

ADDR_INT_HIGH = 0x5D   # 复位时 INT 悬空/拉高
ADDR_INT_LOW = 0x14    # 复位时 INT 拉低


@register("gt911")
class GT911(Touch):
    def __init__(self, i2c, addr=None, rst=None, width=800, height=800,
                 src_width=None, src_height=None):
        self.i2c = i2c
        self.width = width
        self.height = height
        # 触摸 IC 自身配置的坐标范围，与屏幕分辨率不同时需要缩放
        self.src_width = src_width or width
        self.src_height = src_height or height
        self._rst = Pin(rst, Pin.OUT, value=1) if rst is not None else None
        # 最近一次原始读数 (raw_x, raw_y, track_id, points)，调试缩放用
        self.last_raw = None
        # 实测：不复位时芯片完全不上报触摸（status 恒 0x00），必须先复位。
        self._cand = self._candidates(addr)
        self._reset()
        self.addr = self._wait_online()

    # ---------- 内部 ----------

    def _candidates(self, addr):
        if addr is None:
            return (ADDR_INT_HIGH, ADDR_INT_LOW)
        if isinstance(addr, (list, tuple)):
            return tuple(addr)
        return (addr,)

    def _probe(self, a):
        try:
            self.i2c.readfrom_mem(a, REG_STATUS, 1, addrsize=16)
            return True
        except OSError:
            return False

    def _reset(self):
        if self._rst is None:
            return
        self._rst.value(0)
        time.sleep_ms(20)
        self._rst.value(1)

    def _wait_online(self, timeout_ms=3000, step_ms=100):
        """复位后芯片启动时间不稳定（实测 100ms~200ms 都可能，偶尔更久），
        这里轮询探测而不是死等固定延时，避免 ENODEV。"""
        waited = 0
        while waited < timeout_ms:
            time.sleep_ms(step_ms)
            waited += step_ms
            for a in self._cand:
                if self._probe(a):
                    return a
        raise OSError(
            "GT9271 复位后 %dms 仍无 I2C 响应（试过 %s）。依次检查："
            "触摸供电、RST 接线、I2C 上拉、INT 悬空时地址应为 0x5D"
            % (timeout_ms, [hex(a) for a in self._cand])
        )

    # ---------- 公开接口 ----------

    def read(self):
        st = self.i2c.readfrom_mem(self.addr, REG_STATUS, 1, addrsize=16)[0]
        if not (st & 0x80):
            return None

        n = st & 0x0F
        # 对齐官方 esp_lcd_touch_gt911：0 点或 >5 点都是无效状态，清标志后丢弃。
        # 不这么判会把残留寄存器当成真实触摸，读出满屏 (799,799)。
        if n == 0 or n > 5:
            self.i2c.writeto_mem(self.addr, REG_STATUS, b"\x00", addrsize=16)
            return None

        buf = self.i2c.readfrom_mem(self.addr, REG_POINT0, 8, addrsize=16)
        # 必须「先读坐标、后清标志」。顺序反过来会读到被清零后的残留值。
        self.i2c.writeto_mem(self.addr, REG_STATUS, b"\x00", addrsize=16)

        # 实测这颗 GT9271 的坐标从寄存器首字节开始，**没有 track id 字节**：
        #   0x8150-51 = X(LE)  0x8152-53 = Y(LE)  0x8154 = size  其余为 0
        # 按标准 GT911（首字节是 track id）解析会得到 40000+ 的假坐标并被 clamp 到 799。
        rx = buf[0] | (buf[1] << 8)
        ry = buf[2] | (buf[3] << 8)
        self.last_raw = (rx, ry, buf[4], n)

        x, y = rx, ry
        if self.src_width != self.width:
            x = x * self.width // self.src_width
        if self.src_height != self.height:
            y = y * self.height // self.src_height

        if x < 0:
            x = 0
        elif x >= self.width:
            x = self.width - 1
        if y < 0:
            y = 0
        elif y >= self.height:
            y = self.height - 1

        return (x, y, True)

    def close(self):
        self._rst = None
