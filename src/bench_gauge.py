"""对照实验：FPS 上限到底卡在哪一层。

四个场景分别隔离不同变量，全部用 lv.refr_now() 强制刷新，
绕开 LVGL 的 33ms 刷新定时器和动画节拍，测的是纯渲染 + flush 成本。
"""

import time

import lvgl as lv

import display


def _refr():
    try:
        lv.refr_now()
    except TypeError:
        lv.refr_now(lv.display_get_default())


def _avg_ms(fn, n):
    fn()                     # 预热，避免首帧全屏刷新污染平均值
    _refr()
    t0 = time.ticks_us()
    for _ in range(n):
        fn()
    return time.ticks_diff(time.ticks_us(), t0) / n / 1000.0


def _report(tag, area_px, ms):
    line = ("%-24s %8.2f ms/f   %7.1f fps   area=%6d px"
            % (tag, ms, 1000.0 / ms, area_px))
    print(line)
    try:
        with open("/bench.txt", "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def run(n=20):
    try:
        with open("/bench.txt", "w") as f:
            f.write("")
    except Exception:
        pass

    # main.py 已按 MODE 入口完成 display.init()，这里直接复用。
    scr = lv.screen_active()
    lv.timer_handler()
    scr.set_style_bg_color(lv.color_hex(0x000000), 0)
    lv.timer_handler()
    print("[i] display %dx%d" % (scr.get_width(), scr.get_height()))

    state = [0]

    # ---- A. 全屏纯色：1.28MB/帧，纯带宽 ----
    def full():
        scr.invalidate()
        _refr()

    _report("A 全屏纯色 800px", 640000, _avg_ms(full, n))

    # ---- B. 20 个 40x40 方块换色：小脏区，接近你记得的小方块场景 ----
    boxes = []
    for i in range(20):
        o = lv.obj(scr)
        o.set_size(40, 40)
        o.set_style_radius(0, 0)
        o.set_style_border_width(0, 0)
        o.set_style_bg_color(lv.color_hex(0x00A0FF), 0)
        o.set_pos(90 + (i % 5) * 140, 200 + (i // 5) * 140)
        boxes.append(o)
    lv.timer_handler()

    def small_boxes():
        state[0] += 1
        c = lv.color_hex((state[0] * 7919) & 0xFFFFFF)
        for o in boxes:
            o.set_style_bg_color(c, 0)
        _refr()

    _report("B 20x(40x40) 换色", 20 * 1600, _avg_ms(small_boxes, n))

    for o in boxes:
        o.delete()
    lv.timer_handler()

    # ---- C. 700x700 纯色矩形：面积等同仪表盘，但走 fill 快路径 ----
    big = lv.obj(scr)
    big.set_pos(50, 50)
    big.set_size(700, 700)
    big.set_style_radius(0, 0)
    big.set_style_border_width(0, 0)
    big.set_style_bg_color(lv.color_hex(0x102030), 0)
    lv.timer_handler()

    def big_fill():
        state[0] += 1
        big.set_style_bg_color(lv.color_hex((state[0] * 7919) & 0xFFFFFF), 0)
        _refr()

    _report("C 700x700 纯色矩形", 490000, _avg_ms(big_fill, n))

    big.delete()
    lv.timer_handler()

    # ---- D. 700x700 圆弧改值：同面积，但每像素要算距离 + 抗锯齿 ----
    arc = lv.arc(scr)
    arc.set_pos(50, 50)
    arc.set_size(700, 700)
    arc.set_range(0, 100)
    arc.set_start_angle(135)
    arc.set_end_angle(405)
    arc.set_style_arc_width(14, lv.PART.MAIN)
    arc.set_style_arc_color(lv.color_hex(0x142C3E), lv.PART.MAIN)
    arc.set_style_arc_width(14, lv.PART.INDICATOR)
    arc.set_style_arc_color(lv.color_hex(0x00E5FF), lv.PART.INDICATOR)
    lv.timer_handler()

    def arc_move():
        state[0] = (state[0] + 7) % 100
        arc.set_value(state[0])
        _refr()

    _report("D 700x700 arc 改值", 490000, _avg_ms(arc_move, n))

    # ---- E. 300x300 圆角圆：面积小但仍是曲线，看面积占比 ----
    circle = lv.obj(scr)
    circle.set_pos(250, 250)
    circle.set_size(300, 300)
    circle.set_style_radius(150, 0)
    circle.set_style_border_width(0, 0)
    circle.set_style_bg_color(lv.color_hex(0x203040), 0)
    lv.timer_handler()

    def circle_move():
        state[0] += 1
        circle.set_style_bg_color(lv.color_hex((state[0] * 7919) & 0xFFFFFF), 0)
        _refr()

    _report("E 300x300 圆(radius)", 90000, _avg_ms(circle_move, n))

    print("[i] A/B/C 走 fill 快路径，D/E 走曲线光栅化；C vs D 面积相同可直接比")
