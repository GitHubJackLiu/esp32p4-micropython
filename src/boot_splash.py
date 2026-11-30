"""2 秒文字开机动画：子量科技 四字依次弹出。

- 每 500 ms 一个字
- 字号 72（主机侧预栅格化的字模，不用 LVGL 字体）
- 颜色蓝 -> 绿线性渐变
- 黑底
- 背光等第一个字真正画出来再点亮

字模由 tools/make_splash_glyphs.py 生成：
  src/glyphs/text72.bin = 4 个 72x80 RGB565 小端 tile。

不用 logo 图片。也不用 lv.binfont：本机 LVGL 9.3 下 binfont
会出现 Load access fault 或异常巨量内存分配。
"""

import time

TILE_W = 72
TILE_H = 80
TILE_BYTES = TILE_W * TILE_H * 2
COUNT = 4
GLYPH_PATH = "/glyphs/text72.bin"

GAP = 30
STEP_MS = 500
POP_MS = 180
POP_FROM = 28
BASE_Y = (800 - TILE_H) // 2
TOTAL_W = COUNT * TILE_W + (COUNT - 1) * GAP
X0 = (800 - TOTAL_W) // 2

BLACK = 0x0000
# 清整个弹出轨迹，不只是当前 tile。
_STRIP_H = TILE_H + POP_FROM
_CLEAR = bytes((0x00, 0x00)) * (TILE_W * _STRIP_H)


def load_tiles():
    with open(GLYPH_PATH, "rb") as f:
        data = f.read()
    need = TILE_BYTES * COUNT
    if len(data) != need:
        raise ValueError("%s size=%d, need=%d" % (GLYPH_PATH, len(data), need))
    return [data[i * TILE_BYTES:(i + 1) * TILE_BYTES] for i in range(COUNT)]


def run(backlight=65):
    """播放文字动画。成功返回 True，字模缺失返回 False。"""
    import dsi_panel

    if not dsi_panel.info().get("ready"):
        dsi_panel.init()

    try:
        tiles = load_tiles()
    except Exception as e:
        print("[!] splash glyphs unavailable: %s" % e)
        return False

    dsi_panel.backlight(0)
    dsi_panel.fill(BLACK)

    print("[splash] 4 glyphs, step=%dms" % STEP_MS)
    start = time.ticks_ms()

    for idx in range(COUNT):
        at = time.ticks_add(start, idx * STEP_MS)
        wait = time.ticks_diff(at, time.ticks_ms())
        if wait > 0:
            time.sleep_ms(wait)

        x = X0 + idx * (TILE_W + GAP)
        for k in range(7):
            y = BASE_Y + POP_FROM * (6 - k) // 6
            dsi_panel.blit(x, BASE_Y, TILE_W, _STRIP_H, _CLEAR)
            dsi_panel.blit(x, y, TILE_W, TILE_H, tiles[idx])

            # 第一个字真正上屏后才开背光。
            if idx == 0 and k == 0:
                dsi_panel.backlight(backlight)

            time.sleep_ms(POP_MS // 7)

    remain = time.ticks_diff(time.ticks_add(start, COUNT * STEP_MS),
                             time.ticks_ms())
    if remain > 0:
        time.sleep_ms(remain)
    return True
