"""触摸五点标定。

症状：点屏幕左上角，驱动读到 (227, 88)。说明触摸 IC 的坐标原点和屏幕
原点不重合（还可能带缩放/轴交换），需要一条仿射变换把原始坐标映射到屏幕坐标。

做法：在屏幕 5 个已知点画靶心，让用户依次点，采集原始坐标，最小二乘拟合

    sx = a*rx + b*ry + c
    sy = d*rx + e*ry + f

系数写 /touch_calib.json，gt911.py 启动时自动加载。

跑法：main.py 里 MODE = "touch"，或 REPL 里 import touchcal; touchcal.run()
"""

import json
import time

import lvgl as lv

import display
import indev

CAL_PATH = "/touch_calib.json"

# 靶点：必须落在圆屏的可视圆内（半径 400），所以不用四角，改用
# 上/右/下/左 四个方向 + 中心。半径 310，离圆边留 90px 余量，
# 边上既点得准也画得全。
TARGETS = ((400, 90), (710, 400), (400, 710), (90, 400), (400, 400))


# ---------- 拟合 ----------

def _solve3(A, b):
    """3x3 高斯消元（列主元）。MicroPython 没有 numpy，手写。"""
    for i in range(3):
        p = i
        for r in range(i + 1, 3):
            if abs(A[r][i]) > abs(A[p][i]):
                p = r
        if p != i:
            A[i], A[p] = A[p], A[i]
            b[i], b[p] = b[p], b[i]
        piv = A[i][i]
        if abs(piv) < 1e-9:
            raise ValueError("标定点共线，重做")
        for r in range(i + 1, 3):
            f = A[r][i] / piv
            for c in range(i, 3):
                A[r][c] -= f * A[i][c]
            b[r] -= f * b[i]
    x = [0.0, 0.0, 0.0]
    for i in (2, 1, 0):
        s = b[i]
        for c in range(i + 1, 3):
            s -= A[i][c] * x[c]
        x[i] = s / A[i][i]
    return x


def _fit(pairs):
    """pairs = [((rx, ry), (sx, sy)), ...] 返回 (m, 最大残差)。

    最小二乘：解 (P^T P) m = P^T s，P 每行是 [rx, ry, 1]。
    """
    A = [[0.0] * 3 for _ in range(3)]
    bx = [0.0] * 3
    by = [0.0] * 3
    for (rx, ry), (sx, sy) in pairs:
        row = (rx, ry, 1.0)
        for i in range(3):
            for j in range(3):
                A[i][j] += row[i] * row[j]
            bx[i] += row[i] * sx
            by[i] += row[i] * sy

    # A 会被消元改写，先备份一份给第二轴用
    A2 = [r[:] for r in A]
    mx = _solve3(A, bx)
    my = _solve3(A2, by)
    m = (mx[0], mx[1], mx[2], my[0], my[1], my[2])

    worst = 0.0
    for (rx, ry), (sx, sy) in pairs:
        ex = abs(m[0] * rx + m[1] * ry + m[2] - sx)
        ey = abs(m[3] * rx + m[4] * ry + m[5] - sy)
        worst = max(worst, ex, ey)
    return m, worst


# ---------- 屏幕 ----------

def _scr():
    scr = lv.screen_active()
    scr.set_style_bg_color(lv.color_hex(0x101820), 0)
    return scr


def _page(scr):
    """每步铺一张新「画布」，换点时整张删掉。

    不用 scr.get_children() —— 这颗固件上对 lv 对象做属性枚举/dir 会崩
    （Load access fault，见 docs/DEVGUIDE），只靠 create/delete 最安全。
    """
    p = lv.obj(scr)
    p.set_size(800, 800)
    p.set_pos(0, 0)
    p.set_style_bg_color(lv.color_hex(0x101820), 0)
    p.set_style_border_width(0, 0)
    p.set_style_radius(0, 0)
    p.set_style_pad_all(0, 0)
    return p


def _label(parent, text, x, y, color=0xFFFFFF):
    lab = lv.label(parent)
    lab.set_text(text)
    lab.set_style_text_color(lv.color_hex(color), 0)
    lab.set_pos(x, y)
    return lab


def _target(parent, x, y, text):
    """画靶心：红方块 + 白点 + 序号。"""
    box = lv.obj(parent)
    box.set_size(44, 44)
    box.set_pos(x - 22, y - 22)
    box.set_style_bg_color(lv.color_hex(0xFF3030), 0)
    box.set_style_border_width(0, 0)
    box.set_style_radius(4, 0)

    dot = lv.obj(parent)
    dot.set_size(8, 8)
    dot.set_pos(x - 4, y - 4)
    dot.set_style_bg_color(lv.color_hex(0xFFFFFF), 0)
    dot.set_style_radius(4, 0)
    dot.set_style_border_width(0, 0)

    _label(parent, text, x - 5, y + 30, 0x00FF88)
    return (box, dot)


# ---------- 采样 ----------

def _pump(ms=10):
    lv.timer_handler()
    time.sleep_ms(ms)


def _grab(tp, timeout_ms=30000):
    """等一次触摸，返回 (rx, ry)。采样期间持续跑 LVGL，界面不会假死。

    必须用 tp.last_raw 取原始值 —— tp.read() 返回的是已校正坐标，
    拿它做标定等于自己乘自己。
    """
    # 先等手指离开，避免上一轮残留
    t_end = time.ticks_add(time.ticks_ms(), 3000)
    while time.ticks_diff(t_end, time.ticks_ms()) > 0:
        if tp.read() is None:
            break
        _pump()

    t_end = time.ticks_add(time.ticks_ms(), timeout_ms)
    while time.ticks_diff(t_end, time.ticks_ms()) > 0:
        p = tp.read()
        if p:
            break
        _pump()

    xs = []
    ys = []
    last = time.ticks_ms()
    while time.ticks_diff(time.ticks_ms(), last) < 250:
        p = tp.read()
        if p:
            raw = tp.last_raw
            if raw:
                xs.append(raw[0])
                ys.append(raw[1])
            last = time.ticks_ms()
        _pump()

    if not xs:
        return None
    xs.sort()
    ys.sort()
    return (xs[len(xs) // 2], ys[len(ys) // 2])   # 取中位数，抗单点抖动


def _wait_lift(tp):
    while tp.read() is not None:
        _pump()


# ---------- 主流程 ----------

def run(tp=None, save=True):
    display.init(buf_lines=40, backlight=60, touch=True if tp is None else tp)
    if tp is None:
        tp = indev.get_touch()
    if tp is None:
        print("[!] 触摸没起来，先查驱动")
        return None

    scr = _scr()
    print("[cal] 屏幕已就绪，请依次点 5 个红块中心")

    pairs = []
    for i, (sx, sy) in enumerate(TARGETS):
        page = _page(scr)
        _label(page, "TOUCH CALIBRATION", 250, 16, 0x00FF88)
        _label(page, "tap %d / %d" % (i + 1, len(TARGETS)), 24, 50, 0x7FD4FF)
        _target(page, sx, sy, str(i + 1))
        lv.timer_handler()

        raw = _grab(tp)
        if raw is None:
            print("[cal] 第 %d 点超时" % (i + 1))
            return None
        print("[cal] 点%d 屏幕(%d,%d) 原始(%d,%d)" % (i + 1, sx, sy, raw[0], raw[1]))
        pairs.append((raw, (sx, sy)))
        _wait_lift(tp)
        page.delete()

    m, worst = _fit(pairs)
    print("[cal] 系数 a=%.5f b=%.5f c=%.2f d=%.5f e=%.5f f=%.2f"
          % (m[0], m[1], m[2], m[3], m[4], m[5]))
    print("[cal] 五点最大残差 %.1f px" % worst)

    if save:
        try:
            with open(CAL_PATH, "w") as f:
                json.dump({"m": [round(v, 6) for v in m],
                           "worst_px": round(worst, 1),
                           "targets": [list(t) for t in TARGETS]}, f)
            print("[cal] 已写入 %s" % CAL_PATH)
        except OSError as e:
            print("[!] 写 %s 失败: %s" % (CAL_PATH, e))

    _verify(scr, tp, m)
    return m


def echo():
    """标定后验证：手指碰到哪，十字就跟到哪，并显示屏幕坐标/原始坐标。

    判断标准：手指压住的点与十字中心重合，误差在一根手指内（约 ±20px）。
    串口同步打印，便于记录。
    """
    display.init(buf_lines=40, backlight=60, touch=True)
    tp = indev.get_touch()
    if tp is None:
        print("[!] 触摸没起来")
        return

    scr = _scr()
    page = _page(scr)
    _label(page, "TOUCH ECHO  press anywhere", 200, 24, 0x7FD4FF)
    info = _label(page, "waiting...", 300, 60, 0xFFFFFF)

    box = lv.obj(page)
    box.set_size(84, 84)
    box.set_style_bg_opa(0, 0)
    box.set_style_border_width(2, 0)
    box.set_style_border_color(lv.color_hex(0x00FF88), 0)
    box.set_style_radius(0, 0)
    box.set_pos(400 - 42, 400 - 42)

    dot = lv.obj(page)
    dot.set_size(6, 6)
    dot.set_style_bg_color(lv.color_hex(0xFF3030), 0)
    dot.set_style_border_width(0, 0)
    dot.set_style_radius(3, 0)
    dot.set_pos(397, 397)

    print("[echo] 就绪，手指按住屏幕看十字是否跟随；串口同步打印")
    last_print = 0
    while True:
        p = tp.read()
        if p:
            x, y = p[0], p[1]
            box.set_pos(x - 42, y - 42)
            dot.set_pos(x - 3, y - 3)
            info.set_text("screen %d,%d" % (x, y))
            now = time.ticks_ms()
            if time.ticks_diff(now, last_print) > 120:
                last_print = now
                raw = tp.last_raw
                print("[echo] screen(%d,%d) raw(%d,%d)" % (x, y, raw[0], raw[1]))
        lv.timer_handler()
        time.sleep_ms(8)


def _verify(scr, tp, m):
    """复验：在 3 个点画靶心，用新系数换算，报误差。"""
    pts = ((280, 260), (540, 540), (430, 620))
    errs = []
    for i, (sx, sy) in enumerate(pts):
        page = _page(scr)
        _label(page, "VERIFY  tap %d / %d" % (i + 1, len(pts)), 24, 24, 0x7FD4FF)
        _target(page, sx, sy, str(i + 1))
        lv.timer_handler()

        raw = _grab(tp)
        if raw is None:
            break
        x = m[0] * raw[0] + m[1] * raw[1] + m[2]
        y = m[3] * raw[0] + m[4] * raw[1] + m[5]
        err = ((x - sx) ** 2 + (y - sy) ** 2) ** 0.5
        errs.append(err)
        print("[cal] 复验 目标(%d,%d) 换算(%d,%d) 误差 %.1f px"
              % (sx, sy, int(x), int(y), err))
        _wait_lift(tp)
        page.delete()

    if errs:
        avg = sum(errs) / len(errs)
        page = _page(scr)
        _label(page, "CAL DONE", 340, 360, 0x00FF88)
        _label(page, "avg err %.1f px" % avg, 330, 400, 0xFFFFFF)
        _label(page, "power cycle to apply", 300, 440, 0x7FD4FF)
        lv.timer_handler()
        print("[cal] 复验平均误差 %.1f px" % avg)
