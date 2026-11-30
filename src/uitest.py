"""LVGL UI 压力测试 + 帧率基线 + 稳定性观察。

用法（REPL）：
    import uitest
    uitest.run(seconds=30, widgets=120)

做的事：
  1. 建 N 个控件（label + bar + button 混排）铺满屏
  2. 每帧改文字/进度条值 → 强制重绘
  3. 用 lv.tick_get() 测真实帧率（LVGL 毫秒时钟）
  4. 定时采样 gc.mem_free() 与 LVGL 内存，观察是否泄漏
  5. 结束后打印 fps / 内存趋势 / 是否有异常

判据：
  - fps > 20 算流畅
  - 内存末值不比初值低 10% 以上算无泄漏
"""

import time
import gc

import display


def run(seconds=30, widgets=120, cols=10):
    import lvgl as lv

    info = display.init(backlight=60, touch=False)
    print("[i] panel %dx%d, buf %d KB" % (
        info["width"], info["height"], info["buf_bytes"] // 1024))

    scr = lv.screen_active()
    scr.set_style_bg_color(lv.color_hex(0x101010), 0)

    # 不调 scr.clean()：它会删掉屏幕全部子对象，indev 可能持有引用导致崩溃。
    # 自检页的控件留在底下被新控件盖住即可。

    # ---- 建控件 ----
    labels = []
    bars = []
    w = (800 - 20) // cols
    rows = (widgets + cols - 1) // cols
    h = max(20, (800 - 40) // max(1, rows))

    for i in range(widgets):
        r, c = divmod(i, cols)
        x = 10 + c * w
        y = 10 + r * h
        if i % 3 == 0:
            b = lv.bar(scr)
            b.set_size(w - 6, h - 6)
            b.set_pos(x, y)
            b.set_range(0, 100)
            b.set_value(0)
            bars.append(b)
        else:
            lab = lv.label(scr)
            lab.set_text("W%d" % i)
            lab.set_pos(x, y)
            lab.set_style_text_color(lv.color_hex(0xCCCCCC), 0)
            labels.append(lab)

    # 顶部状态条
    status = lv.label(scr)
    status.set_text("STRESS")
    status.set_style_text_color(lv.color_hex(0x00FF88), 0)
    status.align(lv.ALIGN.TOP_MID, 0, 2)

    for _ in range(10):
        lv.timer_handler()

    print("[i] built %d widgets (%d labels, %d bars)" % (
        len(labels), len(bars), len(bars)))

    # ---- 基线 ----
    gc.collect()
    gc_before = gc.mem_free()
    lv_before = None  # 不用 mem_monitor_t：绑定里字段访问会崩（实测 Load access fault）
    print("[i] gc_free=%d  lv_used=%s" % (gc_before, lv_before))

    samples = []
    t_start = lv.tick_get()
    frames = 0
    last_sample_ms = t_start
    last_report = t_start
    peak_gc_low = gc_before

    # ---- 压力循环 ----
    while True:
        now = lv.tick_get()
        elapsed = now - t_start
        if elapsed >= seconds * 1000:
            break

        # 每帧改内容，强制重绘
        n = frames
        for k, lab in enumerate(labels):
            lab.set_text("%d" % ((n + k) % 1000))
        for k, b in enumerate(bars):
            b.set_value((n * 7 + k * 13) % 101)
        status.set_text("F%d T%d" % (frames, elapsed // 1000))

        lv.timer_handler()
        frames += 1

        # 每 2 秒采样一次内存
        if now - last_sample_ms >= 2000:
            gc.collect()
            free = gc.mem_free()
            if free < peak_gc_low:
                peak_gc_low = free
            samples.append((elapsed // 1000, free))
            last_sample_ms = now

        # 每 5 秒打一行进度
        if now - last_report >= 5000:
            fps = frames * 1000 / max(1, elapsed)
            print("    t=%2ds  fps=%.1f  gc_free=%d" % (
                elapsed // 1000, fps, gc.mem_free()))
            last_report = now

    total_ms = lv.tick_get() - t_start
    fps = frames * 1000 / max(1, total_ms)

    gc.collect()
    gc_after = gc.mem_free()
    lv_after = None

    print()
    print("[i] ---- result ----")
    print("    duration   : %d ms" % total_ms)
    print("    frames     : %d" % frames)
    print("    fps        : %.1f" % fps)
    print("    gc_free    : %d -> %d (min %d)" % (gc_before, gc_after, peak_gc_low))
    if lv_before is not None and lv_after is not None:
        print("    lv_used    : %d -> %d" % (lv_before, lv_after))
    if samples:
        print("    samples    : %s" % (samples[:6],))

    # 判定
    ok_fps = fps >= 20
    drop = (gc_before - gc_after) * 100 // max(1, gc_before)
    ok_mem = drop < 10
    print("[%s] fps %.1f (>=20 ? )" % ("OK" if ok_fps else "SLOW", fps))
    print("[%s] gc drop %d%% (<10% ? )" % ("OK" if ok_mem else "LEAK?", drop))
    return {"fps": fps, "frames": frames, "gc_drop_pct": drop}
