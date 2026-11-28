"""把触摸驱动接到 LVGL 的输入设备（indev）。

分工：
  * GT9271 的寄存器读写  —— src/lib/touch/gt911.py（纯 Python，已实测）
  * LVGL 的输入抽象      —— 本模块
  * 上层界面             —— display.py 之上

LVGL 在 lv.timer_handler() 里按 LV_DEF_REFR_PERIOD（33ms）轮询我们的回调，
所以驱动侧不需要自己开定时器或线程。
"""

_state = {
    "lv": None,
    "touch": None,
    "indev": None,
    "last": [0, 0],   # LVGL 约定：松开时仍需上报最后坐标
    "reads": 0,       # 回调被调用次数，调试用
    "presses": 0,     # 检测到的按下次数，调试用
    "errors": 0,      # 驱动抛异常的次数（已兜住，不外泄）
}


def get_touch():
    """返回已创建的触摸驱动实例（未创建则 None）。

    上层（如 main.check_touch）应优先复用它，**不要另建一个**：
    GT9271 每次构造函数都会复位芯片，而地址由复位瞬间的 INT 电平决定
    （本板 INT 悬空），重复复位会让地址在 0x5D / 0x14 之间跳变，
    导致先建的那个实例全部读写失败。
    """
    return _state["touch"]


def attach_touch(tp=None):
    """创建 indev 并绑定触摸驱动。

    tp 为 None 时自动按 board_config 创建 GT911 驱动。
    返回 indev 对象；重复调用返回同一个实例。
    """
    if _state["indev"] is not None:
        return _state["indev"]

    import lvgl as lv

    _state["lv"] = lv

    if tp is None:
        tp = _create_touch()

    _state["touch"] = tp

    indev = lv.indev_create()
    indev.set_type(lv.INDEV_TYPE.POINTER)
    indev.set_read_cb(_read_cb)
    _state["indev"] = indev
    return indev


def _create_touch():
    """按 board_config 的 I2C 总线创建触摸驱动。"""
    from machine import I2C, Pin

    import board_config as cfg
    import touch as touch_mod

    tcfg = getattr(cfg, "TOUCH", None)
    if not tcfg:
        raise RuntimeError("board_config 里没有 TOUCH")

    bus = (getattr(cfg, "I2C_BUS", None) or [None])[0]
    if not bus:
        raise RuntimeError("board_config 里没有 I2C_BUS")

    i2c = I2C(bus["id"], scl=Pin(bus["scl"]), sda=Pin(bus["sda"]),
              freq=bus.get("freq", 400_000))
    return touch_mod.create(tcfg, i2c)


def _read_cb(indev, data):
    """LVGL 每次轮询都会调这里。

    注意两点：
    1. 即使手指已离开，也必须填坐标并置 RELEASED —— LVGL 用「最后坐标 +
       状态位」判断点击/滑动，坐标留空会让滑动轨迹跳回原点。
    2. 绝不向外抛异常。回调是 LVGL 内部（C 侧 lv_timer_handler）调进来的，
       异常会一路穿透把整个主循环打断 —— 实测触摸芯片地址漂移时就是这样。
    """
    lv = _state["lv"]
    _state["reads"] += 1

    try:
        p = _state["touch"].read()
    except Exception:
        # 驱动内部已做自恢复，这里只兜底，避免异常穿透到 LVGL
        _state["errors"] += 1
        p = None

    if p:
        _state["last"][0] = p[0]
        _state["last"][1] = p[1]
        _state["presses"] += 1
        data.state = lv.INDEV_STATE.PRESSED
    else:
        data.state = lv.INDEV_STATE.RELEASED

    data.point.x = _state["last"][0]
    data.point.y = _state["last"][1]


def stats():
    """调试信息：回调次数、按下次数、异常次数、最后坐标。"""
    d = {"reads": _state["reads"], "presses": _state["presses"],
         "errors": _state["errors"], "last": tuple(_state["last"]),
         "attached": _state["indev"] is not None}
    tp = _state["touch"]
    if tp is not None and hasattr(tp, "diagnose"):
        d["touch"] = tp.diagnose()
    return d


def detach():
    """释放 indev（界面重开或换触摸芯片时用）。"""
    indev = _state["indev"]
    if indev is not None:
        try:
            indev.delete()
        except Exception:
            pass
    _state["indev"] = None
    _state["touch"] = None
