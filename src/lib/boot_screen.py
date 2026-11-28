"""开机显示自检图样（纯 Python，只用 dsi_panel.blit）。

目的不是好看，是**用眼睛判断硬件状态**：

  100px 网格       -> 判断整幅是否有偏移、缩放、拉伸（每格应为正方形）
  外框 1px 白线    -> 判断 800x800 全幅无裁切
  四角 40x40 方块  -> 红(左上) 绿(右上) 蓝(左下) 白(右下)
                      判断有没有镜像翻转、XY 是否互换
  中部四条色带     -> 红/绿/蓝/白，判断 RGB565 字节序与颜色通道顺序

任何一项不对，都能立刻定位到具体环节，不用猜。
"""

# RGB565
BLACK = 0x0000
DARK  = 0x0841   # 近黑，避免 OLED 残影观察不到
WHITE = 0xFFFF
RED   = 0xF800
GREEN = 0x07E0
BLUE  = 0x001F
GRAY  = 0x7BEF
GRID  = 0x3186   # 暗灰网格，不抢主体


def _solid(n, color):
    """n 个像素的 RGB565 小端字节串。

    必须用 bytes 而不是 bytearray：MicroPython 不支持 bytearray * int
    （CPython 支持，所以 host 侧测试发现不了这个差异）。
    """
    return bytes((color & 0xFF, color >> 8)) * n


def _hline(panel, x, y, w, color):
    panel.blit(x, y, w, 1, _solid(w, color))


def _vline(panel, x, y, h, color):
    panel.blit(x, y, 1, h, _solid(h, color))


def _box(panel, x, y, w, h, color):
    panel.blit(x, y, w, h, _solid(w * h, color))


def draw(panel, width=800, height=800, grid_step=100):
    """在 panel 上画自检图样。panel 需已 init。"""
    # 底色（单独一屏，后面再叠图样）
    panel.fill(DARK)

    # 1) 网格（100px 一格；越过边框的线跳过，最后统一画边框）
    for x in range(grid_step, width - 1, grid_step):
        _vline(panel, x, 0, height, GRID)
    for y in range(grid_step, height - 1, grid_step):
        _hline(panel, 0, y, width, GRID)

    # 2) 1px 外框
    _hline(panel, 0, 0, width, WHITE)
    _hline(panel, 0, height - 1, width, WHITE)
    _vline(panel, 0, 0, height, WHITE)
    _vline(panel, width - 1, 0, height, WHITE)

    # 3) 四角方块 40x40（颜色各不相同，便于识别翻转）
    c = 40
    _box(panel, 0, 0, c, c, RED)                          # 左上 红
    _box(panel, width - c, 0, c, c, GREEN)                # 右上 绿
    _box(panel, 0, height - c, c, c, BLUE)                # 左下 蓝
    _box(panel, width - c, height - c, c, c, WHITE)       # 右下 白

    # 4) 中部四条色带（每条 150x160，居中）
    bar_w, bar_h = 150, 160
    y0 = (height - bar_h) // 2
    x0 = (width - bar_w * 4) // 2
    for i, color in enumerate((RED, GREEN, BLUE, WHITE)):
        _box(panel, x0 + i * bar_w, y0, bar_w, bar_h, color)

    return {
        "grid": f"{grid_step}px",
        "border": "1px white frame",
        "corners": "TL red / TR green / BL blue / BR white",
        "bars": "red green blue white",
    }
