"""RTC 抽象层：统一接口 + 按型号分发。

移植来源：referCode/main/ui-circle/myiic.c

换 RTC 芯片只需改 board_config.RTC["chip"]，上层不用动。
"""

_DRIVERS = {}


def register(name):
    def deco(cls):
        _DRIVERS[name.lower()] = cls
        return cls

    return deco


class RTC:
    """所有 RTC 驱动的基础接口。时间统一用 (年, 月, 日, 时, 分, 秒, 星期) 元组。"""

    def read(self):
        """返回 (year, month, day, hour, minute, second, week)。"""
        raise NotImplementedError

    def write(self, year, month, day, hour, minute, second, week=1):
        raise NotImplementedError

    def close(self):
        pass


def create(cfg, i2c):
    chip = str(cfg.get("chip", "")).lower()
    cls = _DRIVERS.get(chip)
    if cls is None:
        raise ValueError("未注册的 RTC 芯片 %r，可用: %s" % (chip, list(_DRIVERS)))
    return cls(i2c, addr=cfg.get("addr"))


def available():
    return sorted(_DRIVERS)


def _load_builtin():
    try:
        from . import bq32002  # noqa: F401
    except ImportError:
        pass


_load_builtin()
