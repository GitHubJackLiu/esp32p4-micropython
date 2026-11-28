"""充电管理抽象层（移植来源：referCode/main/ui-circle/myiic.c）。

换充电 IC 只需改 board_config.CHARGER["chip"]。
"""

_DRIVERS = {}


def register(name):
    def deco(cls):
        _DRIVERS[name.lower()] = cls
        return cls

    return deco


class Charger:
    def status(self):
        """返回 dict: charging / full / voltage / percent / percent_avg。"""
        raise NotImplementedError

    def close(self):
        pass


def create(cfg, i2c):
    chip = str(cfg.get("chip", "")).lower()
    cls = _DRIVERS.get(chip)
    if cls is None:
        raise ValueError("未注册的充电芯片 %r，可用: %s" % (chip, list(_DRIVERS)))
    return cls(
        i2c,
        addr=cfg.get("addr"),
        v_min=cfg.get("bat_v_min", 7.00),
        v_max=cfg.get("bat_v_max", 8.38),
        window=cfg.get("filter_window", 10),
    )


def available():
    return sorted(_DRIVERS)


def _load_builtin():
    try:
        from . import ip2369  # noqa: F401
    except ImportError:
        pass


_load_builtin()
