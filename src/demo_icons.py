"""图标网格刷新演示（对标 LVGL 官方 demo 的观感）。

不用官方 lv_demo_*：本固件的 lv_conf.h 里 `LV_USE_DEMO_*` 全是 0，
且 demo 是 C 函数，绑定没把它们包进 Python。这里用内置 SYMBOL 图标
自己搭一个同类型的场景：一个图标网格持续换色换图标，看局部刷新表现。

跑法：main.py 的 MODE = "icons"，或 REPL 里 import demo_icons; demo_icons.run()

圆屏注意：5×5 网格，单格 110，角上离圆心 389 < 400，全在可视圆内。
"""

import time

import lvgl as lv

import display

# 内置图标（LVGL 内置字体里的私有区符号，无需外部字库）
SYMBOLS = (
    lv.SYMBOL.WIFI,
    lv.SYMBOL.SETTINGS,
    lv.SYMBOL.HOME,
    lv.SYMBOL.AUDIO,
    lv.SYMBOL.VIDEO,
    lv.SYMBOL.CALL,
    lv.SYMBOL.GPS,
    lv.SYMBOL.BATTERY_FULL,
    lv.SYMBOL.BLUETOOTH,
    lv.SYMBOL.IMAGE,
    lv.SYMBOL.PLAY,
    lv.SYMBOL.WARNING,
)

COLORS = (0x2E5C8A, 0x8A2E5C, 0x2E8A5C, 0x8A6A2E, 0x5C2E8A, 0x2E7A8A)

GRID = 5
CELL = 110
GAP = 10


def _tile(parent, x, y, idx):
    t = lv.obj(parent)
    t.set_size(CELL, CELL)
    t.set_pos(x, y)
    t.set_style_radius(18, 0)
    t.set_style_border_width(0, 0)
    t.set_style_bg_color(lv.color_hex(COLORS[idx % len(COLORS)]), 0)
    t.set_style_pad_all(0, 0)

    lab = lv.label(t)
    lab.set_text(SYMBOLS[idx % len(SYMBOLS)])
    lab.set_style_text_color(lv.color_hex(0xFFFFFF), 0)
    lab.center()
    return t, lab


def run(fps_limit=None):
    """icon 网格持续刷新；fps_limit=None 用 LVGL 自己的 33ms 刷新节奏。"""
    display.init(buf_lines=80, backlight=70, touch=True)

    scr = lv.screen_active()
    scr.set_style_bg_color(lv.color_hex(0x0A0F14), 0)

    # 圆内放 5×5，整体居中
    total = GRID * CELL + (GRID - 1) * GAP
    ox = (800 - total) // 2
    oy = (800 - total) // 2

    tiles = []
    for r in range(GRID):
        for c in range(GRID):
            idx = r * GRID + c
            t, lab = _tile(scr, ox + c * (CELL + GAP), oy + r * (CELL + GAP), idx)
            tiles.append((t, lab))

    hud = lv.label(scr)
    hud.set_text("ICON REFRESH")
    hud.set_style_text_color(lv.color_hex(0x00FF88), 0)
    hud.set_pos(ox, oy - 26)

    print("[icons] %d 个图标块，开始刷新（Ctrl-C 退出）" % len(tiles))

    step = 0
    last = time.ticks_ms()
    last_report = last
    frames = 0
    fps = 0.0

    while True:
        # 每帧换一批格子的颜色与图标，制造局部重绘
        for k in range(6):
            i = (step * 6 + k * 5) % len(tiles)
            t, lab = tiles[i]
            t.set_style_bg_color(lv.color_hex(COLORS[(step + k) % len(COLORS)]), 0)
            lab.set_text(SYMBOLS[(step + i + k) % len(SYMBOLS)])

        if fps_limit:
            lv.timer_handler()
            time.sleep_ms(max(1, 1000 // fps_limit))
        else:
            # 绑定里 refr_now 需要显式传 display（C 侧签名带参数）
            lv.refr_now(lv.display_get_default())

        step += 1
        frames += 1

        now = time.ticks_ms()
        dt = time.ticks_diff(now, last)
        if dt >= 500:
            fps = frames * 1000.0 / dt
            frames = 0
            last = now
            hud.set_text("ICON REFRESH  %.1f fps" % fps)
            if time.ticks_diff(now, last_report) >= 2000:
                last_report = now
                print("[icons] %.1f fps  step=%d  free=%dK"
                      % (fps, step, __import__("gc").mem_free() // 1024))
