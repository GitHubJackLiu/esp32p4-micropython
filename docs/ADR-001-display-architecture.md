# ADR-001 显示层架构：参数在 Python，机制在 C

- 状态：**已决定**
- 日期：2026-11-28
- 决策人：刘工 + AI
- 关联：`docs/PORTING.md`

---

## 背景

原工程（referCode）用 ESP-IDF + `esp_lcd_jd9365` 点亮 800×800 MIPI-DSI 屏，驱动工作正常。
迁移到 MicroPython 后要回答两个问题：

1. 屏幕时序等参数能否放到 Python 层，以便将来换别的屏？
2. LVGL 放 Python 层还是 C 层？

---

## 决策 1：参数放 Python，配置动作留 C

**把「数据」和「动作」分开。**

| 归属 | 内容 | 理由 |
|---|---|---|
| Python | 分辨率、lane 数、lane 速率、DPI 时钟、6 个时序值、init 命令表、RST/BL 引脚、LDO 通道 | 纯数据，改完重启即可生效 |
| C | 创建 DSI bus、填 `esp_lcd_dpi_panel_config_t`、发 DCS 命令、分配帧缓冲 | 必须直接操作硬件，只能走 `esp_lcd` C API |

接口形态：`dsi_panel.init(PANEL_DICT)` —— Python 传表，C 解析并落硬件。

**不做的事**：不试图把 `esp_lcd` 整个暴露给 Python（像 `lcd_bus` 那样）。工作量巨大且收益有限，
薄 C 模块 + 参数化接口性价比高得多。

---

## 决策 2：init_cmds 也数据化（关键）

原工程 `lcd_init_cmds[]`（`esp32_p4_wifi6_touch_lcd_xc.c` 第 39 行起）结构为
`{cmd, data, len, delay}` —— 本身就是数据表。

ESP-IDF 为每个面板维护独立组件（`esp_lcd_jd9365` / `esp_lcd_st7701`）的根本原因，
是这张表硬编码在 C 里。**一旦把表移到 Python，C 层只需提供「发任意 DCS 序列」的能力，
一个模块即可驱动所有 MIPI-DSI 面板。**

这是「以后能接别的屏」真正成立的前提。只搬时序参数不够 —— 换屏最大的差异在 init 序列。

---

## 决策 3：LVGL 放 C 层

选 `lv_binding_micropython`，LVGL 核心以 C 编译进固件，Python 侧 `import lvgl as lv`。

| 理由 | 量化依据 |
|---|---|
| 带宽 | 800×800×2B = 1.22 MB/帧，60fps 需 75 MB/s |
| 代码量 | LVGL 9.2 约 20 万行 C，无 Python 等价实现 |
| flush 路径 | 必须 DMA2D 零拷贝，中间过 Python 对象等于多一次全屏 memcpy |

**分层边界**：

| 层 | 内容 | 改动成本 |
|---|---|---|
| C 编译期 | `LV_COLOR_DEPTH`、字体、控件开关（`lv_conf.h`） | 重编 |
| Python 运行时 | 分辨率（`lv_display_set_resolution`）、buffer 大小、刷新周期 | 重启 |
| Python 应用层 | 控件树、事件、动画、业务界面 | 热改 |

---

## 决策 4：两阶段实施（先专用后通用）

| 阶段 | 做法 | 目的 |
|---|---|---|
| **3a** | C 模块先照搬 BSP 的 JD9365 驱动与 DPI 时序，硬编码 | 最快点亮，验证 DSI 链路 + 时序正确性 |
| **3b** | init 表抽出到 Python，升级为通用面板描述 | 换屏只改 dict |

**为什么不一上来就做通用**：点不亮时，无法区分是抽象层写错了还是时序参数错了。
先有已知可用的基线，再重构。

---

## 决策 5：触摸层 100% 放 Python（连 C 模块都不需要）

触摸与屏幕有本质区别：**它只是 I2C 寄存器读写，没有带宽和实时性压力。**

| | 屏幕 | 触摸 |
|---|---|---|
| 硬件通道 | MIPI-DSI（需专用外设与 DMA） | 普通 I2C |
| 数据量 | 1.22 MB/帧 | 十几个字节/次 |
| 频率 | 60 fps | 10–100 Hz 轮询足够 |
| 是否需要 C | **必须** | **完全不需要** |

`machine.I2C` 已经提供了全部所需能力，所以触摸从驱动到抽象层都可以用纯 Python 写，
改动只受 Python 层控制，连固件都不用重编。

**设计：统一接口 + 按型号分发**

所有触摸驱动实现同一套接口，上层 UI 不感知具体芯片：

```python
read() -> (x, y, pressed) | None    # None 表示本次无触摸事件
```

换触摸芯片 = 在 `board_config.py` 里改 `TOUCH["chip"]`，其他代码一行不动。

**本板实现约束**：
- GT911 地址由复位时 INT 电平决定：INT 高/悬空 → `0x5D`，INT 拉低 → `0x14`
- 本板 `BSP_LCD_TOUCH_INT = NC`（未接），**只能用轮询，无法用中断**
- 复位脚是 GPIO23 直连，板上无 IO 扩展器

---

## 后果与约束

**收益**
- 换同接口不同面板：改 Python dict + 重启，不重编译
- 调时序：改一个数重启，而非全量编译
- 一个固件可内置多块屏描述，启动时选择

**代价**
- 启动多花 10–50 ms 解析并下发 init 表（开机一次，无感）
- init 表失去编译期类型检查，错误只能在运行期暴露 → 用 CI 做表结构静态校验弥补
- 内存占用 +1–2 KB（可忽略）

**硬约束（必须记住）**
1. MicroPython 的 **C 模块不能动态加载**，只能编进固件 → 屏 + LVGL 必须自编译
2. **C 模块的能力边界 = 能接的屏的边界**。接 RGB 并口屏或 SPI 屏需要 C 层新增总线支持
3. 分辨率变更会导致帧缓冲重分配 → **只能启动时定，不能运行时热切换**
4. 固件必须带 LVGL 和 dsi_panel → CI 编译时间显著变长（LVGL 源码量大）

---

## lv_binding 集成方式

**选择：官方 MicroPython + `USER_C_MODULES` 挂 lv_binding_micropython**，
而非直接使用 `lv_micropython` fork。

理由：本板是 **rev 1.x** 芯片，必须 `PRE_REV3_C6_WIFI` 变体。`lv_micropython` 是 LVGL 维护的 fork，
对官方 P4 修复（pre-rev3 支持、C6 hosted）同步存在滞后风险。用官方源码 + 模块挂载，
可锁定 MicroPython v1.29.0 的 P4 行为不变。

代价：需要自己维护 `lv_conf.h` 和 LVGL 源码 submodule，CI 配置更复杂。

---

## 待验证

- [ ] `dsi_panel` C 模块能否在 `PRE_REV3` 构建下正常创建 DSI bus
- [ ] LVGL draw buffer 放内部 RAM（参考原工程 80 KB / 800×50 px / 非双缓冲）是否够用
- [ ] PSRAM 帧缓冲 + LVGL 渲染并发时带宽是否打架
- [ ] LVGL 9.2 与 MicroPython v1.29 绑定的兼容性
