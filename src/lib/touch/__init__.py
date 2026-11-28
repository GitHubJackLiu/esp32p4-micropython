"""触摸抽象层：统一接口 + 按型号分发。

用法:
    import board_config as cfg
    from machine import I2C, Pin
    import touch

    bus = cfg.I2C_BUS[0]
    i2c = I2C(bus["id"], scl=Pin(bus["scl"]), sda=Pin(bus["sda"]), freq=bus["freq"])
    tp = touch.create(cfg.TOUCH, i2c)

    while True:
        p = tp.read()
        if p:
            print("touch", p)
        time.sleep_ms(20)

换触摸芯片只需改 board_config.TOUCH["chip"]，上层代码不用动。
"""

_DRIVERS = {}


def register(name):
    """装饰器：把驱动类注册到工厂。"""

    def deco(cls):
        _DRIVERS[name.lower()] = cls
        return cls

    return deco


class Touch:
    """所有触摸驱动的基础接口。"""

    def read(self):
        """返回 (x, y, pressed)；本次无事件返回 None。"""
        raise NotImplementedError

    def close(self):
        pass


def create(cfg, i2c):
    """按 board_config.TOUCH 配置创建触摸对象。"""
    chip = str(cfg.get("chip", "")).lower()
    cls = _DRIVERS.get(chip)
    if cls is None:
        raise ValueError("未注册的触摸芯片 %r，可用: %s" % (chip, list(_DRIVERS)))
    return cls(
        i2c,
        addr=cfg.get("i2c_addr"),
        rst=cfg.get("reset"),
        width=cfg.get("width", 800),
        height=cfg.get("height", 800),
    )


def available():
    return sorted(_DRIVERS)


def _load_builtin():
    """导入内置驱动，触发注册。新增驱动记得加到这里。"""
    try:
        from . import gt911  # noqa: F401
    except ImportError:
        pass


_load_builtin()
