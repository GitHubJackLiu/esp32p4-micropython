"""对照组：HUD 填充（set_text 一批分散 label）到底多贵。

怀疑对象
--------
stability_app 每 500ms 刷一次 HUD，一次要改 10 个 label，分布在
x=195..595 / y=155..660。LVGL 会把多个脏矩形合并成一个大包围盒，
这可能是"每隔一会儿卡一下"的来源。另外还有三处同步阻塞：
  - _read_vbat(): adc.read_uv() x4 + sleep_ms(2) x3
  - _flash_info(): os.statvfs("/")
  - gc.mem_alloc() / gc.mem_free()

本脚本把这些拆开单独计时，再按真实布局测整段刷新。
"""

import gc
import os
import time

import lvgl as lv

import display

F14 = lv.font_montserrat_14
F24 = lv.font_montserrat_24

ADC_PIN = 22


def _refr():
    try:
        lv.refr_now()
    except TypeError:
        lv.refr_now(lv.display_get_default())


def _lab(scr, text, x, y, w, h, font, align=None):
    lb = lv.label(scr)
    lb.set_text(text)
    lb.set_pos(x, y)
    lb.set_size(w, h)
    lb.set_style_text_color(lv.color_hex(0xE6F6FF), 0)
    lb.set_style_text_font(font, 0)
    if align is not None:
        lb.set_style_text_align(align, 0)
    return lb


def _bench(fn, n):
    """返回 (平均毫秒, 最大毫秒[不含首轮预热])。"""
    fn()                      # 预热
    _refr()
    t0 = time.ticks_us()
    total = 0
    worst = 0
    for _ in range(n):
        a = time.ticks_us()
        fn()
        d = time.ticks_diff(time.ticks_us(), a)
        if d > worst:
            worst = d
        total += d
    _ = time.ticks_diff(time.ticks_us(), t0)
    return total / n / 1000.0, worst / 1000.0


def _line(tag, ms, worst, note=""):
    print("%-34s %7.2f ms avg  %7.2f ms max  %s" % (tag, ms, worst, note))
    return tag


def run(n=30):
    scr = lv.screen_active()
    scr.set_style_bg_color(lv.color_hex(0x04070D), 0)
    lv.timer_handler()
    print("[i] display %dx%d" % (scr.get_width(), scr.get_height()))

    # ---------------- 1. 纯阻塞项：不生图形，只测耗时 ----------------
    print("\n--- 单项阻塞耗时 (不含刷屏) ---")

    def statvfs_once():
        try:
            os.statvfs("/")
        except Exception:
            pass

    ms, worst = _bench(statvfs_once, 50)
    _line("os.statvfs('/')", ms, worst)

    def gc_mem_once():
        gc.mem_alloc()
        gc.mem_free()

    ms, worst = _bench(gc_mem_once, 50)
    _line("gc.mem_alloc+mem_free", ms, worst)

    # ADC：带 sleep_ms(2) 的现状 vs 不 sleep
    try:
        from machine import ADC, Pin

        adc = ADC(Pin(ADC_PIN))
        adc.atten(ADC.ATTN_11DB)

        def adc_sleep():
            u = 0
            for _ in range(4):
                u += adc.read_uv()
                time.sleep_ms(2)

        ms, worst = _bench(adc_sleep, 30)
        _line("ADC x4 + sleep_ms(2) x3 [现状]", ms, worst)

        def adc_fast():
            u = 0
            for _ in range(4):
                u += adc.read_uv()

        ms, worst = _bench(adc_fast, 30)
        _line("ADC x4 不 sleep", ms, worst)

        def adc_one():
            adc.read_uv()

        ms, worst = _bench(adc_one, 30)
        _line("ADC x1", ms, worst)
    except Exception as e:
        print("ADC unavailable: %s" % e)

    # ---------------- 2. 按真实布局建 HUD ----------------
    print("\n--- 刷新成本：set_text + refr_now ---")

    # 左右 HUD（6 个），位置对齐 stability_app
    h_fps = _lab(scr, "-- FPS", 205, 178, 150, 34, F24)
    h_heap = _lab(scr, "-- KB", 205, 245, 150, 34, F24)
    h_cpu = _lab(scr, "-- %", 262, 312, 93, 34, F24)
    h_flash = _lab(scr, "-- %", 445, 178, 150, 34, F24, lv.TEXT_ALIGN.RIGHT)
    h_up = _lab(scr, "00:00:00", 445, 245, 150, 34, F24, lv.TEXT_ALIGN.RIGHT)
    h_gfx = _lab(scr, "-- %", 445, 312, 93, 34, F24, lv.TEXT_ALIGN.RIGHT)
    side = (h_fps, h_heap, h_cpu, h_flash, h_up, h_gfx)

    # 底部状态栏（4 个），位置对齐 stability_app
    s_vbat = _lab(scr, "VBAT -- V", 195, 660, 100, 20, F14)
    s_key = _lab(scr, "KEY 000", 300, 660, 90, 20, F14)
    s_loop = _lab(scr, "LOOP 0/s", 400, 660, 100, 20, F14)
    s_gc = _lab(scr, "GC 15s", 505, 660, 100, 20, F14)
    bar = (s_vbat, s_key, s_loop, s_gc)
    lv.timer_handler()

    st = [0]

    def only_one():
        st[0] += 1
        h_fps.set_text("%d FPS" % (20 + st[0] % 9))
        _refr()

    ms, worst = _bench(only_one, n)
    _line("1 个 label 改文本 (左上)", ms, worst, "x=205")

    def bar_four():
        st[0] += 1
        s_vbat.set_text("VBAT 4.0%d V" % (st[0] % 9))
        s_key.set_text("KEY %03d" % st[0])
        s_loop.set_text("LOOP %d/s" % (70 + st[0] % 9))
        s_gc.set_text("GC 15s")
        _refr()

    ms, worst = _bench(bar_four, n)
    _line("底栏 4 个 label (同一行)", ms, worst, "y=660 宽 410")

    def side_six():
        st[0] += 1
        h_fps.set_text("%d FPS" % (20 + st[0] % 9))
        h_heap.set_text("%d KB" % (900 + st[0] % 90))
        h_cpu.set_text("%d %%" % (40 + st[0] % 9))
        h_flash.set_text("%d %%" % (60 + st[0] % 9))
        h_up.set_text("00:00:%02d" % (st[0] % 60))
        h_gfx.set_text("%d %%" % (30 + st[0] % 9))
        _refr()

    ms, worst = _bench(side_six, n)
    _line("左右 HUD 6 个 label", ms, worst, "x=205..595 大包围盒")

    def full_hud():
        st[0] += 1
        h_fps.set_text("%d FPS" % (20 + st[0] % 9))
        h_heap.set_text("%d KB" % (900 + st[0] % 90))
        h_cpu.set_text("%d %%" % (40 + st[0] % 9))
        h_flash.set_text("%d %%" % (60 + st[0] % 9))
        h_up.set_text("00:00:%02d" % (st[0] % 60))
        h_gfx.set_text("%d %%" % (30 + st[0] % 9))
        s_vbat.set_text("VBAT 4.0%d V" % (st[0] % 9))
        s_key.set_text("KEY %03d" % st[0])
        s_loop.set_text("LOOP %d/s" % (70 + st[0] % 9))
        s_gc.set_text("GC 15s")
        _refr()

    ms, worst = _bench(full_hud, n)
    _line("全部 10 个 (当前做法)", ms, worst, "HUD + 底栏")

    # 加上同步阻塞后，一次 HUD 更新的真实墙钟成本
    def full_hud_plus_block():
        full_hud()
        try:
            os.statvfs("/")
        except Exception:
            pass
        gc.mem_alloc()
        gc.mem_free()
        try:
            u = 0
            for _ in range(4):
                u += adc.read_uv()
                time.sleep_ms(2)
        except Exception:
            pass

    ms, worst = _bench(full_hud_plus_block, n)
    _line("全部 + statvfs + gc + ADC(sleep)", ms, worst, "<== 现状真实值")

    # ---------------- 3. 参照：仪表盘单次刷新 ----------------
    print("\n--- 参照 ---")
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
        st[0] = (st[0] + 7) % 100
        arc.set_value(st[0])
        _refr()

    ms, worst = _bench(arc_move, n)
    _line("700x700 arc 改值(裸)", ms, worst, "无刻度/指针")

    # ---------------- 4. 真实仪表盘：逐层叠加 ----------------
    print("\n--- 仪表盘分解：逐层叠加，看谁吃掉 100ms ---")
    _refr()
    for o in side + bar:
        o.delete()
    lv.timer_handler()

    # scale 21 刻度，绕在 arc 内侧
    sc = lv.scale(arc)
    sc.set_pos(0, 0)
    sc.set_size(700, 700)
    sc.set_mode(lv.scale.MODE.ROUND_INNER)
    sc.set_total_tick_count(21)
    sc.set_major_tick_every(5)
    sc.set_label_show(False)
    sc.set_range(0, 100)
    sc.set_angle_range(270)
    sc.set_rotation(-135)
    nd = lv.line(sc)
    nd.set_style_line_width(4, 0)
    nd.set_style_line_color(lv.color_hex(0xFF5C9D), 0)
    sc.set_line_needle_value(nd, 92, 0)
    lv.timer_handler()

    # 中心三个 label，位置对齐 stability_app
    g_val = _lab(scr, "00", 320, 275, 160, 60, F24, lv.TEXT_ALIGN.CENTER)
    g_unit = _lab(scr, "SYSTEM LOAD", 240, 392, 320, 22, F14,
                  lv.TEXT_ALIGN.CENTER)
    g_peak = _lab(scr, "PEAK 00 / 100", 240, 416, 320, 20, F14,
                  lv.TEXT_ALIGN.CENTER)
    lv.timer_handler()

    def arc_only():
        st[0] = (st[0] + 7) % 100
        arc.set_value(st[0])
        _refr()

    ms, worst = _bench(arc_only, n)
    _line("arc + scale(21 刻度)", ms, worst, "")

    def needle_only():
        st[0] = (st[0] + 7) % 100
        sc.set_line_needle_value(nd, 92, st[0])
        _refr()

    ms, worst = _bench(needle_only, n)
    _line("只动指针 needle", ms, worst, "")

    def labels_only():
        st[0] = (st[0] + 7) % 100
        g_val.set_text("%02d" % st[0])
        g_peak.set_text("PEAK %02d / 100" % st[0])
        _refr()

    ms, worst = _bench(labels_only, n)
    _line("只改中心 2 个 label", ms, worst, "")

    def full_gauge():
        st[0] = (st[0] + 7) % 100
        arc.set_value(st[0])
        sc.set_line_needle_value(nd, 92, st[0])
        g_val.set_text("%02d" % st[0])
        g_peak.set_text("PEAK %02d / 100" % st[0])
        _refr()

    ms, worst = _bench(full_gauge, n)
    _line("★ 完整盘(现状每次 160ms)", ms, worst, "<== 真实卡顿源")

    def arc_needle():
        st[0] = (st[0] + 7) % 100
        arc.set_value(st[0])
        sc.set_line_needle_value(nd, 92, st[0])
        _refr()

    ms, worst = _bench(arc_needle, n)
    _line("盘+指针(不含中心数)", ms, worst, "")

    # ---------------- 5. 指针长度对成本的影响 ----------------
    # lv.line 的脏区是「两端点外接矩形」，指针越长覆盖的 arc 环越大，
    # 面积按长度平方增长，所以缩短指针能大幅省时间。
    print("\n--- 指针长度扫描（都是完整盘 + 中心数）---")

    for ln in (92, 70, 50, 35):
        def g_len(ln=ln):
            st[0] = (st[0] + 7) % 100
            arc.set_value(st[0])
            sc.set_line_needle_value(nd, ln, st[0])
            g_val.set_text("%02d" % st[0])
            g_peak.set_text("PEAK %02d / 100" % st[0])
            _refr()

        ms, worst = _bench(g_len, n)
        _line("完整盘 needle_len=%d%%" % ln, ms, worst, "")

    # 不要指针：只 arc + 刻度 + 中心数
    def no_needle():
        st[0] = (st[0] + 7) % 100
        arc.set_value(st[0])
        g_val.set_text("%02d" % st[0])
        g_peak.set_text("PEAK %02d / 100" % st[0])
        _refr()

    nd.add_flag(lv.obj.FLAG.HIDDEN)
    ms, worst = _bench(no_needle, n)
    _line("完整盘 无指针(arc 即指示)", ms, worst, "")

    print("\n[i] 结论：'完整盘' 减去各单项 = 脏区合并的额外代价")


if __name__ == "__main__":
    run()
