#!/usr/bin/env python3
"""预渲染稳定性测试台的外围仪表盘静态盘面。

输出 src/glyphs/gauge_canvas.bin：700x700 RGB565 小端行主序。
盘面内容（只画一次，设备上不再重绘）：
  - 深色底 + 外圈装饰细环
  - 270 度底弧（135° ~ 405°）
  - 21 根刻度线（每 5 根主刻度）

设备端由 stability_app.py 用 canvas.set_buffer() 一次性加载，
指针拆成独立的 lv.line 每帧只重绘小块，避免 700x700 arc 全量重绘。
"""

import math
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "src" / "glyphs" / "gauge_canvas.bin"

SIZE = 700
CX = CY = SIZE // 2
R_ARC = 336          # 底弧半径
ARC_W = 14
R_TICK_OUT = 326     # 刻度外端
R_TICK_IN = 306      # 次刻度内端
R_TICK_MAJOR_IN = 296  # 主刻度内端
TICKS = 21
START_DEG = 135      # LVGL 0°=正上，顺时针；起点左下
SWEEP = 270

BG = (4, 7, 13)
RING = (10, 30, 42)
ARC_BG = (20, 44, 62)
TICK_MINOR = (30, 70, 88)
TICK_MAJOR = (58, 132, 150)
END_CAP = (0, 229, 255)


def rgb565(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)


def main():
    im = Image.new("RGB", (SIZE, SIZE), BG)
    d = ImageDraw.Draw(im)

    # 外圈装饰细环
    d.ellipse((CX - 346, CY - 346, CX + 346, CY + 346),
              outline=RING, width=2)

    # 270 度底弧（Pillow 角度 0=3点方向顺时针，与 LVGL 差 90°）
    # LVGL 135°(左下) == Pillow 225°；LVGL 405°(右下) == Pillow 135°
    p0 = (CX - R_ARC, CY - R_ARC, CX + R_ARC, CY + R_ARC)
    d.arc(p0, start=225, end=225 + SWEEP, fill=ARC_BG, width=ARC_W)

    # 弧两端圆头（青色点缀，呼应设计稿的渐变端点）
    for deg_lvgl in (START_DEG, START_DEG + SWEEP):
        a = math.radians(deg_lvgl - 90)
        x = CX + R_ARC * math.cos(a)
        y = CY + R_ARC * math.sin(a)
        r = ARC_W // 2
        d.ellipse((x - r, y - r, x + r, y + r), fill=END_CAP)

    # 刻度线
    for i in range(TICKS):
        major = (i % 5 == 0)
        deg = START_DEG + SWEEP * i / (TICKS - 1)
        a = math.radians(deg - 90)
        r_in = R_TICK_MAJOR_IN if major else R_TICK_IN
        x1 = CX + r_in * math.cos(a)
        y1 = CY + r_in * math.sin(a)
        x2 = CX + R_TICK_OUT * math.cos(a)
        y2 = CY + R_TICK_OUT * math.sin(a)
        d.line((x1, y1, x2, y2),
               fill=TICK_MAJOR if major else TICK_MINOR,
               width=3 if major else 1)

    # 转 RGB565 小端
    px = im.load()
    out = bytearray(SIZE * SIZE * 2)
    j = 0
    for y in range(SIZE):
        for x in range(SIZE):
            v = rgb565(*px[x, y])
            out[j] = v & 0xFF
            out[j + 1] = v >> 8
            j += 2

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(out)
    print(f"[ok] {OUT}  {len(out)} bytes  ({SIZE}x{SIZE} RGB565 LE)")


if __name__ == "__main__":
    main()
