"""LVGL 帧率基线 + 内存压力测试。

用途：给应用层提供「这块屏到底能跑多快、能堆多少控件」的硬数据。
平台阶段一直缺这两个数，做界面时全靠猜。

跑法（设备 REPL，先 Ctrl-C 中断 main.py）：
    import bench; bench.run()

或者一次只跑一项：
    bench.fps()        # 三种刷新场景的耗时
    bench.mem()        # 控件数量 → 内存占用
    bench.stress()     # 逐步加控件直到崩溃（会重启设备）

结论写回 docs/DEVGUIDE.md 的 §6.3。
"""

import gc
import time

import lvgl as lv

import display

# LVGL 默认刷新周期 33ms，等于把帧率天花板锁在 30fps。
# 所以测硬件上限一律用 lv.refr_now() 强制整帧，绕开定时器。


def _refr():
    """强制走一次完整刷新（渲染 + flush）。"""
    try:
        lv.refr_now()
    except TypeError:
        lv.refr_now(lv.display_get_default())


def _timed(fn, n=10):
    """跑 n 次，返回单次耗时（毫秒，浮点）。"""
    t0 = time.ticks_us()
    for _ in range(n):
        fn()
    return time.ticks_diff(time.ticks_us(), t0) / n / 1000.0


def _setup():
    info = display.init(buf_lines=80, backlight=60)
    lv.timer_handler()
    return info


def fps(n=20):
    """三种场景的帧耗时。

    用 lv.refr_now() 直接强制整帧刷新，绕开刷新定时器的 33ms 周期，
    这样测到的是「渲染 + flush」的真实成本，而不是被 30fps 天花板夹住的结果。
    """
    info = _setup()
    scr = lv.screen_active()
    scr.set_style_bg_color(lv.color_hex(0x000000), 0)

    # A. 全屏纯色：1.28 MB / 帧，压 DSI 带宽与 flush 拷贝
    def full():
        scr.invalidate()
        _refr()

    ms = _timed(full, n)
    print("[A] 全屏纯色      %7.2f ms/帧   %6.1f fps   (%.2f MB/s)" % (ms, 1000.0 / ms, 1280.0 / ms))

    # B. 300x300 方块移动：局部刷新，压渲染 + 小面积 flush
    box = lv.obj(scr)
    box.set_size(300, 300)
    box.set_style_bg_color(lv.color_hex(0x00A0FF), 0)
    box.set_style_border_width(0, 0)
    box.set_style_radius(0, 0)

    def small():
        box.set_pos((lv.tick_get() * 3) % 400, (lv.tick_get() * 2) % 400)
        _refr()

    ms = _timed(small, n)
    print("[B] 300x300 移动  %7.2f ms/帧   %6.1f fps" % (ms, 1000.0 / ms))
    box.delete()

    # C. 文字位置变化：压字形渲染（含每帧字形查找）
    lab = lv.label(scr)
    lab.set_text("FRAME RATE 0123456789")
    lab.set_style_text_color(lv.color_hex(0xFFFFFF), 0)

    def text():
        lab.set_pos((lv.tick_get() * 4) % 500, (lv.tick_get() * 3) % 700)
        _refr()

    ms = _timed(text, n)
    print("[C] 文字移动      %7.2f ms/帧   %6.1f fps" % (ms, 1000.0 / ms))
    lab.delete()
    return info


def mem(step=50, steps=8):
    """控件数量 → MicroPython 堆占用。

    LVGL 用的是 MicroPython 分配器（lv_conf.h: LV_STDLIB_MICROPYTHON），
    所以控件吃的是同一块堆 —— gc.mem_free() 能直接反映。
    """
    _setup()
    scr = lv.screen_active()
    gc.collect()
    base = gc.mem_free()
    print("[mem] 起始 free=%d KiB" % (base // 1024))

    keep = []
    total = 0
    last_free = None
    peak_used = 0
    for i in range(steps):
        for _ in range(step):
            b = lv.button(scr)
            b.set_size(80, 40)
            l = lv.label(b)
            l.set_text("x")
            keep.append(b)
        total += step
        gc.collect()
        free = gc.mem_free()
        used = base - free
        peak_used = used
        print("[mem] %4d 控件  free=%8d KiB  单控件均摊 %6.2f KiB"
              % (total, free // 1024, used / total / 1024))
        last_free = free

    for b in keep:
        b.delete()
    keep = None
    gc.collect()
    after = gc.mem_free()
    print("[mem] 全删后 free=%d KiB  回收 %.1f%%（峰值占用 %d KiB）"
          % (after // 1024,
             (after - last_free) * 100.0 / max(1, peak_used),
             peak_used // 1024))


def _hud(scr, total):
    """屏幕 HUD：标题 / 计数 / 剩余堆 / 进度条。

    压力测试是盲跑的话，屏幕上什么都看不到，崩溃时分不清是崩了还是卡了。
    HUD 每批都刷新，所以「屏幕上停在哪一行数字」就是崩前最后状态。
    """
    scr.set_style_bg_color(lv.color_hex(0x101820), 0)

    title = lv.label(scr)
    title.set_text("LVGL STRESS")
    title.set_style_text_color(lv.color_hex(0x00FF88), 0)
    title.set_pos(24, 18)

    cnt = lv.label(scr)
    cnt.set_text("0 / %d" % total)
    cnt.set_style_text_color(lv.color_hex(0xFFFFFF), 0)
    cnt.set_pos(24, 52)

    fre = lv.label(scr)
    fre.set_text("free -- K")
    fre.set_style_text_color(lv.color_hex(0x7FD4FF), 0)
    fre.set_pos(24, 86)

    bar = None
    try:
        bar = lv.bar(scr)
        bar.set_size(752, 20)
        bar.set_pos(24, 126)
        bar.set_range(0, total)
        bar.set_value(0)
    except Exception:
        bar = None

    return {"cnt": cnt, "free": fre, "bar": bar, "total": total}


def stress(batch=20, limit=600, refr_each=True):
    """逐步加控件，直到崩。屏幕上实时显示计数与剩余堆。

    控件摆成网格并循环复用地块（超过可见格子数后覆盖前面的），
    这样屏幕始终有东西在变，能看出「程序还活着」。
    """
    info = _setup()
    scr = lv.screen_active()
    hud = _hud(scr, limit)

    cells = 5 * 4          # 可见格子
    cell_w, cell_h = 144, 104
    gx, gy = 12, 176
    keep = []
    n = 0
    print("[stress] 开始，上限 %d，屏幕 HUD 同步显示" % limit)

    while n < limit:
        for i in range(batch):
            if n >= limit:
                break
            b = lv.button(scr)
            b.set_size(cell_w - 8, cell_h - 8)
            k = n % cells
            b.set_pos(gx + (k % 5) * cell_w, gy + (k // 5) * cell_h)
            l = lv.label(b)
            l.set_text(str(n))
            l.center()
            keep.append(b)
            n += 1

        hud["cnt"].set_text("%d / %d" % (n, limit))
        hud["free"].set_text("free %d K" % (gc.mem_free() // 1024))
        if hud["bar"] is not None:
            hud["bar"].set_value(n)
        if refr_each:
            _refr()
        print("[stress] %4d 控件 ok  free=%d KiB" % (n, gc.mem_free() // 1024))

    hud["cnt"].set_text("%d / %d  LIMIT OK" % (n, limit))
    _refr()
    print("[stress] 到上限 %d 未崩；控件保留在屏上，重新上电即清空" % n)
    return info


def run():
    print("=" * 52)
    fps()
    print("-" * 52)
    mem()
    print("=" * 52)
    print("[i] 压力测试单独跑: bench.stress()  （会崩，崩前最后一行是极限）")
