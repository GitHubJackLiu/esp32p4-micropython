"""显示层统一入口：DSI 面板 + LVGL。

上层只用这个模块，不直接碰 dsi_panel / lvgl，这样以后换屏或换 UI 框架
只改这里。分工遵循 docs/ADR-001：
  * 面板时序、初始化序列、flush  —— C 侧 dsi_panel
  * LVGL 核心与渲染              —— C 侧（编入固件）
  * 界面、事件、动画             —— Python（本模块之上）

固件可能编了 LVGL 也可能没编（dsi_panel.lvgl_init 会是抛异常的桩），
所以先用 lvgl_available() 探测，或直接 try/except 调 init()。
"""

_state = {
    "panel": None,     # dsi_panel 模块
    "lv": None,        # lvgl 模块
    "info": None,      # lvgl_init() 返回的 dict
    "indev": None,     # 触摸输入设备（未接则 None）
    "ready": False,
}


def lvgl_available():
    """固件是否编入了 LVGL。

    不能只看 `import lvgl` 是否成功——更可靠的是看 dsi_panel 是否提供了
    真实的 lvgl_init。未编 LVGL 时该函数是桩，调用会抛 RuntimeError，
    所以这里只做存在性判断，真正的验证交给 init() 的异常。
    """
    try:
        import dsi_panel
    except ImportError:
        return False
    if not hasattr(dsi_panel, "lvgl_init"):
        return False
    try:
        import lvgl  # noqa: F401
    except ImportError:
        return False
    return True


def panel_available():
    try:
        import dsi_panel  # noqa: F401
    except ImportError:
        return False
    return True


def init(buf_lines=80, backlight=60, touch=True):
    """初始化面板与 LVGL，返回 info dict。重复调用是安全的。

    buf_lines：LVGL 绘制缓冲行数，默认 80 行（800x80x2 = 125 KB）。
    touch：
        True      —— 自动按 board_config 创建并接入触摸（推荐）
        触摸对象  —— 复用已创建的驱动实例（避免重复复位导致地址跳变）
        False/None—— 不接输入设备
    固件未编 LVGL 时抛 RuntimeError。
    """
    if _state["ready"]:
        _set_backlight(backlight)
        return _state["info"]

    import dsi_panel

    _state["panel"] = dsi_panel
    if not dsi_panel.info().get("ready"):
        dsi_panel.init()
    _set_backlight(backlight)

    import lvgl as lv

    _state["lv"] = lv
    lv.init()
    # 未编 LVGL 时这一行会抛 RuntimeError，由调用方决定怎么降级
    _state["info"] = dsi_panel.lvgl_init(buf_lines)
    _state["ready"] = True

    if touch:
        try:
            import indev

            _state["indev"] = indev.attach_touch(None if touch is True else touch)
        except Exception as e:
            _state["indev"] = None
            print(f"[!] 触摸接入 LVGL 失败（界面可用，但无法交互）: {e}")

    return _state["info"]


def _set_backlight(pct):
    p = _state["panel"]
    if p is not None and pct is not None:
        p.backlight(pct)


def brightness(pct):
    """调节背光 0..100。"""
    if _state["panel"] is None:
        import dsi_panel

        _state["panel"] = dsi_panel
    _set_backlight(pct)


def screen():
    """当前活动屏幕对象（lv.obj）。"""
    import lvgl as lv

    return lv.screen_active()


def tick():
    """跑一次 LVGL 任务处理。主循环里每轮调用。"""
    lv = _state["lv"]
    if lv is None:
        import lvgl as lv

        _state["lv"] = lv
    lv.timer_handler()


def run(delay_ms=5):
    """无限循环处理 LVGL 任务（演示/独立运行用）。"""
    import time

    while True:
        tick()
        time.sleep_ms(delay_ms)


def show_text(text, bg=0x001020, fg=0x00FF88, frames=20):
    """铺纯色背景 + 居中单行文字，最简可视化验证。

    返回 label 对象。frames 表示立即推进多少帧，保证内容真的上屏。
    """
    lv = _state["lv"]
    if lv is None:
        import lvgl as lv

        _state["lv"] = lv

    scr = lv.screen_active()
    scr.set_style_bg_color(lv.color_hex(bg), 0)

    lab = lv.label(scr)
    lab.set_text(text)
    lab.set_style_text_color(lv.color_hex(fg), 0)
    lab.center()

    for _ in range(frames):
        lv.timer_handler()
    return lab


def touch_attached():
    return _state["indev"] is not None


def show_touch_test(title="TOUCH TEST"):
    """可点击的验证界面：标题 + 计数标签 + 大按钮。

    点一下按钮计数 +1，用于确认「触摸 → LVGL indev → 事件回调」整条链路。
    返回 dict，其中 counter 是计数容器（counter["n"] 可读）。
    """
    lv = _state["lv"]
    if lv is None:
        import lvgl as lv

        _state["lv"] = lv

    scr = lv.screen_active()
    scr.set_style_bg_color(lv.color_hex(0x001020), 0)

    t = lv.label(scr)
    t.set_text(title)
    t.set_style_text_color(lv.color_hex(0xFFFFFF), 0)
    t.align(lv.ALIGN.TOP_MID, 0, 70)

    cnt = lv.label(scr)
    cnt.set_text("taps: 0")
    cnt.set_style_text_color(lv.color_hex(0x00FF88), 0)
    cnt.center()

    btn = lv.button(scr)
    btn.set_size(260, 96)
    btn.align(lv.ALIGN.BOTTOM_MID, 0, -110)

    bl = lv.label(btn)
    bl.set_text("TAP ME")
    bl.center()

    counter = {"n": 0}

    def _on_click(e):
        counter["n"] += 1
        cnt.set_text("taps: %d" % counter["n"])

    btn.add_event_cb(_on_click, lv.EVENT.CLICKED, None)

    for _ in range(20):
        lv.timer_handler()

    return {"counter": counter, "button": btn, "label": cnt}
