# ESP32-P4 应用开发参考（Python 层）

> 这份文档给**写应用的人**用：能力怎么调、参数怎么配、哪里会炸。
> 固件编译 / 板级移植 / 架构决策看 `README.md`、`docs/AI_HANDOFF.md`、`docs/PORTING.md`。
> 平台已实机验证，最后更新 2026-11-30。
>
> **怎么读**：先看 §0 对齐硬件与软件版本、§1.3 确认能力边界；
> 动手卡住了直接翻 §9 踩坑总表；怀疑"卡顿"先看 §2.5 与 §2.6。
> 文中所有数字都是本板实测值，不是估算，换板子要重测。

---

## 0. 三十秒对齐

| 项 | 值 |
|---|---|
| 板卡 | Waveshare ESP32-P4-WIFI6-Touch-LCD 3.4″，800×800 **圆屏**，32 MB Flash |
| 芯片 | ESP32-P4 **rev 1.0** → 固件必须 `PRE_REV3_C6_WIFI` 变体 |
| 软件 | MicroPython v1.29.0 / ESP-IDF v5.5.2 / LVGL 9.3.0 |
| 堆 | PSRAM **31.5 MB**（LVGL 也用这块，没有独立内存池） |
| 无线 | P4 无射频，WiFi/BT 全靠板载 ESP32-C6（esp-hosted，SDIO） |

**三条硬约束**：烧录偏移 `0x2000`；固件必须 `PRE_REV3_C6_WIFI`；WiFi 例外启动要十几秒。

---

## 1. 工程骨架与入口

### 1.1 目录分工

```
src/main.py     应用入口（MODE 开关分发）
src/lib/        能力层，纯 Python，改完 deploy 即生效
src/bench.py    帧率 / 内存 / 压力测试
src/touchcal.py 触摸五点标定 + 回显验证
src/demo_icons.py 图标刷新演示
cmodules/       只放"必须 C"的：dsi_panel / audio_duplex / aec
```

**该不该写 C 模块**：要 DMA、每帧 MB 级数据、微秒级时序 → C；寄存器读写、协议、状态机 → Python。

### 1.2 写第一个应用

`main.py` 用 `MODE` 常量分发，上电直接进对应程序，不再默认跑自检：

```python
# main.py
MODE = "myapp"       # selftest / fps / mem / stress / touch / touchview / icons / myapp

def main():
    print("[i] MODE = %s" % MODE)
    if MODE == "myapp":
        import myapp
        myapp.run()
        return
    ...
```

应用自己的入口长这样：

```python
# src/myapp.py
import lvgl as lv
import display

def run():
    display.init(buf_lines=80, backlight=60, touch=True)
    scr = lv.screen_active()

    label = lv.label(scr)
    label.set_text("HELLO")
    label.center()

    while True:
        display.tick()          # 泵 LVGL，界面才动
```

部署：`python tools/deploy.py --port COM3`（同步 `src/` 并软复位）。

### 1.3 能力索引

| 能力 | 模块 | 状态 | 章节 |
|---|---|---|---|
| 屏幕点亮 / 刷图 / 调光 | `dsi_panel`（C） | ✅ | §2 |
| LVGL 界面 | `display.py` | ✅ | §2 |
| 触摸输入 | `indev.py` + `touch/gt911.py` | ✅ | §3 |
| 触摸坐标标定 | `touchcal.py` | ✅ 残差 3.9 px | §3.3 |
| 音频播放（ES8311） | `audio/` | ✅ | §4.2 |
| 音频录音（ES7210） | `audio/es7210.py` | ✅ 四路 TDM | §4.3 |
| 全双工播放+录音 | `audio_duplex`（C） | ✅ | §4.4 |
| AEC 回声消除 | `aec`（C，esp-sr 2.4.7） | ✅ 压到 17.6% | §4.5 |
| WiFi | `net.py` | ✅ 含 HTTP | §5 |
| 电源键读取 | `board_config.POWER` | ✅ 只读 | §6 |
| 电源自锁 / 关机 | — | ❌ 未实现 | §6 |
| RTC BQ32002 | `rtc/` | ⚠️ 驱动就绪，未装配 | §7 |
| 充电 IP2369 | `power/` | ⚠️ 驱动就绪，未装配 | §7 |

---

## 2. 显示与 UI

### 2.1 `display.py`（唯一推荐入口）

```python
import display
info = display.init(buf_lines=80, backlight=60, touch=True)
# info = {width, height, color_format, buf_lines, buf_bytes}
```

| 函数 | 说明 |
|---|---|
| `init(buf_lines=80, backlight=60, touch=True)` | 面板 + LVGL + 可选触摸；重复调用安全。`buf_lines` 越大帧率越好、内存越多（80 行 = 125 KB） |
| `screen()` | `lv.screen_active()`，往上加控件 |
| `tick()` | 跑一次 `lv.timer_handler()`，主循环每轮调 |
| `run(delay_ms=5)` | 无限循环泵 LVGL（演示用） |
| `brightness(pct)` | 背光 0..100 |
| `show_text(text)` / `show_touch_test()` | 最简验证界面 |
| `touch_attached()` / `lvgl_available()` | 状态查询 |

**不要直接调 `lvgl` / `dsi_panel`**（调试除外）。换屏、换 UI 框架只改这一层。

### 2.2 `dsi_panel`（C 模块，底层）

```python
import dsi_panel
dsi_panel.init()                       # LDO3 → DSI → DBI → JD9365 → reset → 197 条命令
dsi_panel.info()                       # 尺寸/驱动/亮度/引脚
dsi_panel.backlight(0..100)            # 背光；True/False 也兼容
dsi_panel.fill(0xF800)                 # RGB565 全屏填充
dsi_panel.blit(x, y, w, h, buf)        # 贴块，buf ≥ w*h*2 字节
dsi_panel.lvgl_init(buf_lines)         # display.init() 内部调
```

### 2.3 LVGL 三条红线

1. **不要 `print` / `dir()` 任何 lv 对象** —— 本固件上必崩（`Load access fault`，
   绑定在 MP 1.29 的缺陷）。只调已知 API：`set_pos/set_size/set_style_*/set_text/center/align`。
2. **不要重复创建触摸驱动** —— 用 `indev.get_touch()` 复用，见 §3.2。
3. **`tick()` 不能停** —— LVGL 的刷新、动画、输入全在 `lv.timer_handler()` 里；主循环阻塞超过 100ms 界面就僵。

### 2.4 性能基线（实机）

| 场景 | 耗时 | 折算 |
|---|---|---|
| 全屏刷新 800×800（1.28 MB） | 26.95 ms | 37 fps，47.5 MB/s |
| 300×300 局部刷新 | 5.86 ms | 171 fps |
| 25 格图标持续换色换图标 | — | **204 fps** |
| 控件内存 | ≈1.35 KB/个（button+label） | 600 个未崩，峰值 540 KB |

**结论**：瓶颈是 flush 带宽（80 行 × 10 块同步刷），不是渲染。整屏重画 ≤37 fps，
局部刷新能到 200 fps。动画、列表滚动都按"只重绘变化区域"设计。

**应用层实际能跑到多少**：上面是裸刷新的上限。带完整 UI 的正式应用
（`stability`：仪表盘 + HUD + 波形 + 控件）默认配置下 26–27 fps，
把刷新定时器压到 16 ms 后 **47–50 fps**，详见 §2.6。

### 2.5 卡顿排查：四个隐性阻塞（实测数字）

界面"隔一会儿顿一下"，九成不是渲染慢，是**主循环里混进了同步阻塞**。
按下面顺序查，都是实测踩过的：

| 阻塞源 | 单次耗时 | 典型错法 | 正确做法 |
|---|---|---|---|
| `os.statvfs("/")` | **193 ms** | 每 500 ms 刷一次存储占用 | 缓存结果，5 分钟一次 |
| `lv.line` 指针（`set_line_needle_value`） | **24 ms** | 每帧跟着数值动 | 别用指针；arc 的 INDICATOR 弧段就是指示 |
| 写文件 `open(...,"a")` | **40–224 ms**（擦块时最长） | 每 10 秒记一条日志 | 内部 flash 攒批/降到 1 分钟一次；高频日志写 TF 卡（p99 12.8 ms，不超帧）。详见 §9.5 |
| ADC 后面接 `sleep_ms(2)` | 6 ms / 3 次 | 为"稳定"插延时 | 直接连读 4 次取平均，0.58 ms |

**为什么指针这么贵**：`lv.line` 的脏区是**两端点外接矩形**。指针一动，
它覆盖范围内的 arc 环就得整块重新光栅化。实测完整仪表盘（arc + 21 刻度 +
指针 + 中心数字）**32.19 ms**，去掉指针 **11.47 ms**。而缩短指针**没用**
（92%→35% 只降 1.7 ms，因为合并后都是同一片矩形）。

**注意**：`lv.refr_now()` 手动刷新只适合做对照基准，主循环里别每帧调
（会绕开刷新定时器、把节拍打乱，实测 20→15 fps）。**想提帧率要改定时器本身，
见 §2.6，不是靠手动刷。**

### 2.6 刷新定时器与帧率天花板

LVGL 的刷新定时器周期由 `LV_DEF_REFR_PERIOD` 决定，默认 **33 ms**——这是**帧率的硬上限 30 fps**。
你自己在主循环里定的动画节拍调得再快也没用，会被这个定时器卡住。想更高必须改它：

```python
disp = lv.display_get_default()
disp.get_refr_timer().set_period(16)      # 对：绑定把它挂成 display_t 的方法
```

**会崩机的写法**：`lv.display_refr_timer(disp)`。`dir(lv)` 里确实有这个名字，
`getattr` 也能拿到（所以属性检查骗过你），但把 display 指针传进去直接
`Load access fault` 崩机。另外 `timer_t` 只有 `set_period`，**没有 `get_period`**。

实测（同一套 UI，`stability` 应用，10 秒窗口）：

| 刷新定时器 / 动画节拍 | fps | CPU | 图形负载 |
|---|---|---|---|
| 33 ms / 33 ms（默认） | 26–27 | 47% | 43% |
| **16 ms / 16 ms** | **47–50** | 83% | 74% |

**三个配套条件**，缺一个都上不去：

1. **动画节拍与刷新周期对齐**（同设 16 ms），否则每帧白等半个周期
2. **主循环末尾的 `sleep_ms` 会直接计入每帧**：30 Hz 时它藏在空闲间隙里没人察觉，
   周期压到 16 ms 后 `16.6 + 5 = 21.6 ms` 就卡死在 46 fps。改 1 ms 后主循环 45→170 次/秒
3. **大面积控件必须降频**：700×700 的仪表盘跟着 60 Hz 一起刷会吃掉 60% CPU，
   要按倍数降到 ~100 ms 一次

**为什么到不了 60**（实测拆解）：单次刷新 14.7 ms → 硬上限 68 fps，只剩 12% 余量；
且 Python 每调一次 `lv.timer_handler()` 有约 4 ms 固定开销（1700 次/秒就吃掉 7 秒/10 秒），
这个轮询粒度会把 16 ms 定时器拖成实际 ~20 ms 周期。
**48–50 fps 是 MicroPython + LVGL 这套组合的现实天花板**，要真上 60 只能砍单次刷新面积。

### 2.7 换屏 / 改分辨率（移植）

光搬时序换不了屏，**init 序列才是关键资产**。

| 步骤 | 位置 | 做什么 |
|---|---|---|
| 1 | `cmodules/dsi_panel/jd9365_init_cmds.h` | 换面板 → 换 197 条 DCS 初始化表 |
| 2 | `cmodules/dsi_panel/mod_dsi_panel.c` | DPI 时序（hbp/hpw/hfp、vbp/vpw/vfp）、lane 数、lane 速率、LDO 电压 |
| 3 | `cmodules/dsi_panel/lvgl_disp.c` | `LVGL_HOR_RES` / `LVGL_VER_RES` 两个宏（当前 800×800 硬编码） |
| 4 | `src/board_config.py` 的 `DISPLAY` | 宽高、RST/BL 引脚、lane 参数（Python 层读这里） |
| 5 | 圆屏场景 | 靶点、卡片、边距都按半径 400 算，四角不可见 |

**不建议现在就抽 init 表到 Python**：C 侧只需提供"发任意 DCS 序列"的能力后，
搬表才有意义；当前换屏属于重编译级别改动（P2 项）。

---

## 3. 触摸

### 3.1 `indev.py`

```python
import indev
indev.attach_touch()        # 按 board_config 建驱动并绑到 LVGL（display.init 已代做）
tp = indev.get_touch()      # 取已有实例，上层必须复用
indev.stats()               # {reads, presses, errors, last, touch{addr, addr_flips}}
```

驱动本身（直接读坐标，不走 LVGL）：

```python
import touch, board_config as cfg
from machine import I2C, Pin
bus = cfg.I2C_BUS[0]
i2c = I2C(bus["id"], scl=Pin(bus["scl"]), sda=Pin(bus["sda"]), freq=bus["freq"])
tp = touch.create(cfg.TOUCH, i2c)
p = tp.read()               # (x, y, True) 或 None
```

### 3.2 唯一实例原则（踩过）

GT9271 每次构造都会复位芯片，**地址由复位瞬间的 INT 电平决定**，本板 INT 悬空 →
地址会在 `0x5D` / `0x14` 之间跳。重复构造会让先建的实例全部读写失败。

- 只用 `indev.get_touch()`，不要 `touch.create()` 第二次
- 运行中地址漂移由驱动 `_recover()` 自愈（500ms 节流重探）
- 回调层已兜住异常，不允许穿透到 LVGL（会打断主循环）

### 3.3 坐标标定

原始坐标与屏幕坐标不重合（点左上角读到 `(227,88)`），必须过一次仿射：

```python
import touchcal
touchcal.run()      # 五点标定：画靶心 → 采集 → 最小二乘 → 写 /touch_calib.json
touchcal.echo()     # 复验：十字跟随手指，显示屏幕/原始坐标
```

| 项 | 说明 |
|---|---|
| 靶点 | 上/右/下/左 + 中心，半径 310（**圆屏**，四角画不到） |
| 系数 | `sx = a*rx + b*ry + c`，`sy = d*rx + e*ry + f`，存 `/touch_calib.json` |
| 加载 | `gt911.py` 构造时自动读；无文件则退回等比缩放 |
| 实测 | 5 点最大残差 **3.9 px**，3 点复验平均 **10.8 px**（≈1.3% 屏宽） |

禁用标定：`GT911(..., calib=False)`，或删掉 `/touch_calib.json`。
可点区域不要小于 60×60 px，10 px 误差无感。

### 3.4 换触摸芯片（移植）

1. 在 `src/lib/touch/` 新建驱动，用装饰器注册，继承 `Touch` 基类：

```python
from . import Touch, register

@register("ft5x06")            # 与 board_config.TOUCH["chip"] 对应
class FT5X06(Touch):
    def __init__(self, i2c, addr=None, rst=None, width=800, height=800, **kw):
        ...
    def read(self):
        return (x, y, True)     # 无事件返回 None，绝不抛异常
```

2. `src/lib/touch/__init__.py` 的 `_load_builtin()` 里加 `from . import ft5x06`。
3. `board_config.TOUCH` 改 `chip` / `i2c_addr` / `reset` / 宽高。上层代码不动。

**移植必看的三条**（GT911 踩出来的）：

- 16 位寄存器地址必须 `addrsize=16`，否则通信必失败
- **先读坐标、后清状态标志**，顺序反了读到清零后的残留值（会得到满屏 `(799,799)`）
- 本板这颗 GT9271 的坐标**没有 track id 字节**（`0x8150` 直接是 X），
  按标准 GT911 解析会得到 40000+ 假坐标
- 触点数为 0 或 >5 都当无效，清标志后丢弃

---

## 4. 音频

### 4.1 总览与单例约束

| 通路 | 模块 | 备注 |
|---|---|---|
| 播放 | `audio/i2s_tx` + ES8311 | `machine.I2S` |
| 录音 | `audio/i2s_rx_tdm` + ES7210 | 32bit stereo 容器收 4slot TDM |
| 全双工 | `audio_duplex`（C） | 同一 channel 双 handle，**必须用这个** |

**`machine.I2S` 按 `i2s_id` 存单例**：建第二个实例会 deinit 第一个。
所以播放与录音只能分时；边放边录必须走 `audio_duplex`。

**MCLK 由固件补丁硬编码 GPIO13，`mclk_multiple=512`**：24 kHz → 12.288 MHz，
同时命中 ES8311 与 ES7210 的系数表。Python 侧不用传 `mck`。

### 4.2 播放

```python
from machine import I2C, Pin
import board_config as cfg, audio

a, b = cfg.I2S_AUDIO, cfg.I2C_BUS[0]
i2c = I2C(b["id"], scl=Pin(b["scl"]), sda=Pin(b["sda"]), freq=b["freq"])

codec = audio.create("es8311", i2c, pa_pin=a["pa_enable"])
codec.init(rate=24000)                  # 内部已写 0 dB 并开 PA
codec.set_volume_pct(60)                # 或 set_volume_db(-6)

i2s = audio.i2s_tx(rate=24000, ibuf=65536)   # ibuf 必须 ≥ 单次写入字节数，见 §4.2.1
i2s.write(audio.tone(500, 250, amp=0.5))     # 500 Hz / 250 ms 正弦 = 24 KB
```

**音量寄存器**：`0x00 = -95.5 dB（静音）`，`0xBF = 0 dB`，`0xFF = +32 dB`。
`init()` 已显式写 `0xBF`，别自己写 `0x00`。

### 4.2.1 `write()` 阻塞多久：看缓冲，不只看分块

`audio.i2s_tx(rate=...)` 默认 `ibuf=8192`。**一次 `write()` 的字节数超过缓冲剩余空间时，
超出的部分只能边播边等，调用会一直阻塞到这段放完。**

| 写入内容 | `ibuf` | 单次 `write()` 耗时 |
|---|---|---|
| 250 ms 音色（24 KB） | 8192（默认） | **~200 ms** |
| 同上 | 32768 | 0.6 ms |
| 同上，紧接着再写一次（上段未播完） | 32768 | **121–197 ms** |
| 同上 | **65536** | **0.5 ms**（连按三下也是 0.5 ms） |

规则一句话：**`ibuf` 要大于你单次 `write()` 的字节数**。给到 64 KB（约 2.7 段 250 ms 音色）
就能整段一次拷进 DMA 立刻返回，声音在后台照常播完。

```python
try:
    tx = audio.i2s_tx(rate=24000, ibuf=65536)
except Exception:                       # 固件拒绝这个大小
    tx = audio.i2s_tx(rate=24000)       # 退回默认 8192，别让音频整体初始化失败
```

**这个坑最阴的地方**：`write()` 通常是在 LVGL 事件回调（按键）里调的，那 200 ms
正好落在 `lv.timer_handler()` 内部——表现是「按一下画面顿一下」，
很容易误判成渲染慢或按键事件开销（实测就误判过一次，见 §9.4）。

长音频仍然要分块（每块 10–20 ms），因为一块只够播这么长；
但**短音效不要为了"安全"去切小块**，把缓冲加大、一次写完更省事。

### 4.3 录音

```python
from audio.es7210 import ES7210, split_tdm32

adc = ES7210(i2c).init()                # 四麦全开 + TDM I2S 输出
rx = audio.i2s_rx_tdm()                 # 32bit stereo 容器
raw = bytearray(64 * 8)
n = rx.readinto(raw)
chans = split_tdm32(raw[:n])            # [MIC1, MIC3(ref), MIC2, MIC4]
```

硬件对应关系（实测）：

| ES7210 输入 | 实际接什么 |
|---|---|
| MIC1 / MIC2 | 真实麦 1 / 2 |
| MIC3 | **AEC 回采**，RC 网络接 ES8311 输出 |
| MIC4 | 悬空 |

- 必须 TDM：`REG12 SDOUT_MODE=10`，否则 ADC34 走 SDOUT2（本板没接），
  MIC3 回采取不到
- 32bit 容器 MSB 左对齐：**高 16 位 = slot0**，`split_tdm32()` 已用 `w >> 16` 处理
- 一键验证：`import audiorec; audiorec.run(3)`

### 4.4 全双工

```python
import audio_duplex as duplex, audio
from audio.es8311 import ES8311
from audio.es7210 import ES7210, split_tdm32

duplex.init(rate=24000, mclk_gpio=13, bclk_gpio=12, ws_gpio=10,
            dout_gpio=9, din_gpio=11, mclk_multiple=512)
ES8311(i2c, pa_pin=53).init()
ES7210(i2c).init()

duplex.write(audio.tone(500, 10))       # 10 ms 一块，别贪长
n = duplex.readinto(buf)                # 每帧 8 字节（4slots × 2 × 16bit）
duplex.deinit()
```

**时钟关键点**：TX/RX 都用 std 32bit stereo。IDF 5.5.2 里 master 模式下
`bclk_div` 对 TDM 不生效，TX(std) 与 RX(tdm4) 的 BCLK 对不上 → `readinto()`
永久阻塞。64 bit/frame 与 4slot×16bit 物理等价，改 std 后自然一致。
`write()` 内部把 16bit PCM 左移 16 位转 32bit。

### 4.5 AEC 怎样启用

**不需要 model 分区、不需要唤醒词。** esp-sr 的纯 AEC API，一个实例就够。

固件侧（已配好，重编固件才需要动）：

| 项 | 位置 |
|---|---|
| 组件依赖 | `ports/esp32/main/idf_component.yml` → `espressif/esp-sr: "==2.4.7"` |
| REQUIRES | `esp32_common.cmake` 加 `espressif__esp-sr` |
| 预编译库选择 | 板级 `sdkconfig` 的 `CONFIG_ESP32P4_SELECTS_REV_LESS_V3=y`（rev1.0 必须） |

Python 侧最小闭环：

```python
import aec, audio, audio_duplex as duplex
from audio.es7210 import split_tdm32

h = aec.create(mode=aec.FD_LOW_COST, nlp=aec.NLP_VERYAGGR, filter=4)
frame = h.chunksize()               # 每帧样本数，由库决定，不能自己定
out = h.process(bytes(mic_i16), bytes(ref_i16))   # 返回 int16 PCM bytes
h.destroy()
```

| 参数 | 取值 | 怎么选 |
|---|---|---|
| `mode` | `FD_LOW_COST` / `FD_HIGH_PERF` / `SR_LOW_COST` / `SR_HIGH_PERF` | 手持/低功耗用 `FD_LOW_COST`；算力富余再上 HIGH_PERF |
| `nlp` | `NLP_NORMAL` / `NLP_AGGR` / `NLP_VERYAGGR` | 非线性抑制档位，越大残留回声越少、近端语音越容易受损；小房间小音量从 `AGGR` 起调 |
| `filter` | 整数（默认 4） | 滤波器长度档，越大压得越狠、延迟与算力越高 |

**四条硬性要求**：

1. **AEC 固定 16 kHz**。I2S 跑 24 kHz，必须重采样：24k→16k 用整数抽取（每 3 个取第 0、2 个）。
   浮点插值太慢，实测每块处理比播放还慢，采不到数据。
2. **mic = MIC1，ref = MIC3**。ref 必须是被播放信号本身（经 ES8311 输出回采），
   不是"另一个麦克风"。ref 拿错 → 完全压不下去。
3. **每帧长度用 `h.chunksize()`**，攒够整帧再 `process()`，不足一帧会返回空。
4. **`duplex.write()` 阻塞**：喂 10 ms 的 tone，100 ms 会把循环占满，
   录音只采到 2.7%。

实测（4 秒，500 Hz 正弦播放中）：MIC1 peak 6721 / ref 3862 / **out 1182（17.6%）**。
判据：`out_peak < mic_peak * 0.5` 就算通过。一键验证：`import aectest; aectest.run(4)`。

### 4.6 音频故障速查

| 现象 | 根因 | 对策 |
|---|---|---|
| 完全无声，时钟都对 | DAC32 音量写了 `0x00`（-95.5 dB 静音） | 写 `0xBF`；`init()` 已代做 |
| mute 有"哒"声但没声音 | 直流跳变绕过音量控制 | 说明 I2C/PA/模拟侧正常，故障域收在 codec 寄存器 |
| 采样率对不上 | 漏了 `mclk_multiple=512` 或 MCLK 引脚不是 13 | 固件补丁固定，Python 不传 |
| `readinto()` 永久阻塞 | TX/RX 时钟模式不一致（TDM vs std） | 双工一律走 `audio_duplex` 的 std 32bit |
| 录音四路错位（麦静音、悬空脚有声） | 32bit 拆包取错半字 | 用 `split_tdm32()`，高 16 位 = slot0 |
| 播放+录音建第二个 `I2S` 后第一个失灵 | 同 id 单例 | 分时用，或 `audio_duplex` |

---

## 5. WiFi

```python
import net
net.available()                     # 固件是否编入 WiFi
net.scan()                          # 内置先等 2s（hosted 链路未建好会返回 0 个 AP）
net.connect("SSID", "PASS", timeout=15)
net.wait_connected(timeout_s=15)    # 需要联网的业务一律用这个
net.info()                          # {mac, status, connected, ifconfig, rssi}
net.check_internet()                # 最小 HTTP，验证 DNS+TCP 真通
```

**C6 从断电到可用要十几秒**（自身启动 + hosted 建链 + WPA 握手）。
开机第 4 秒仍是 `STAT_IDLE`。**不要在开机瞬间判断联网状态**，更不要 `sleep` 死等，
用 `wait_connected()` 或把联网逻辑放到后台循环里延迟执行。

---

## 6. 电源管理（手持设备）

### 6.1 引脚定义

| 信号 | GPIO | 极性 | 用途 |
|---|---|---|---|
| **自锁 CTRL** | **46** | 高 = 保持供电，低 = 断电 | 开机后必须尽快拉高，否则松手整板掉电 |
| **电源键 KEY** | **49** | 低有效（上拉输入） | 长按关机、短按亮灭屏 |
| 背光 | 26 | 低有效（内部已反相） | 关机前先 `backlight(0)` |

`board_config.POWER = {"ctrl": 46, "key": 49, "key_active_low": True}`。

### 6.2 两个时序（照这个顺序做，反了会掉电/丢状态）

**开机自锁**

1. 上电（按键按下供电）
2. **立即** `Pin(46, Pin.OUT, value=1)` —— 迟了就是"松手黑屏"
3. 再做面板/LVGL 初始化（耗时长的都放在自锁之后）

**关机**

1. 检测到长按（建议 1.5–3 s，带消抖）
2. `display.brightness(0)` → 停音频 → 存参数到文件
3. `Pin(46).value(0)` 断电

### 6.3 现状与骨架

**当前只实现了"读电源键电平"**（`main.check_power_key()`），自锁与关机未实现。
Python 足够，不需要 C 模块：

```python
from machine import Pin
import board_config as cfg
import time

hold = Pin(cfg.POWER["ctrl"], Pin.OUT, value=1)   # 开机第一步：自锁
key = Pin(cfg.POWER["key"], Pin.IN, Pin.PULL_UP)

def pressed():
    return key.value() == 0

def wait_long_press(ms=2000):
    if not pressed():
        return False
    t0 = time.ticks_ms()
    while pressed():
        if time.ticks_diff(time.ticks_ms(), t0) >= ms:
            return True
        time.sleep_ms(20)
    return False
```

风险提示：自锁一旦拉低就无法软件恢复，调试阶段建议先只做"读键"，
把关机逻辑放到最后接；开发时用 USB 供电可避免掉电。

---

## 7. RTC / 充电

```python
import rtc, power
dev = rtc.create(cfg.RTC, i2c_aux)      # BQ32002 @0x68
dev.read()                              # (year, mon, day, hour, min, sec, week)
dev.valid() / dev.diagnose()

chg = power.create(cfg.CHARGER, i2c_aux)  # IP2369 @0x75
chg.status()                             # {voltage, percent, percent_avg, charging, full}
```

两块芯片**本板未装配**（`board_config` 里 `installed: False`），驱动就绪，
焊上后把 `installed` 改 `True` 即生效。辅助 I2C 用 `I2C_BUS_AUX`（SCL=31/SDA=30）。

---

## 8. 测试工具与读数

`main.py` 的 `MODE` 一行切换：

| MODE | 作用 | 屏幕 | 串口 |
|---|---|---|---|
| `selftest` | 板级自检 + 心跳 | 触摸测试界面 | 全量自检报告 |
| `fps` | 三种刷新场景耗时 | 无 | `[A]/[B]/[C]` 行 |
| `mem` | 控件数 → 堆占用 | 控件网格 | 每 50 个一行 |
| `stress` | 控件压力测试 | HUD：计数 + free + 进度条 | 每批一行，崩前最后一行是极限 |
| `touch` | 五点标定 | 靶心 + 序号 | 原始坐标、系数、残差 |
| `touchview` | 触摸回显 | 十字跟随手指 | `screen(x,y) raw(x,y)` |
| `icons` | 图标刷新演示 | 5×5 图标网格 + fps | 每 2 秒 fps |
| `stability` | 长期稳定性测试（正式应用） | 环形仪表盘 + HUD + 控件 + 波形 + 八音盒 | 每 10 秒一行，5 分钟写 `/stability.log` |
| `volt` | GPIO22 分压电池电压监测 | 实时电压 | 每秒一行 |
| `gauge` | 仪表盘分场景基准 | 无 | `bench.txt` + 串口 |
| `benchfill` | HUD/仪表盘填充成本对照 | 无 | 各项 ms 与尖峰 |

`stability` 的 HUD 读数里 `rmax` 是 10 秒窗口内 `lv.timer_handler()` 单次最长耗时，
`spikes` 是超过 30 ms 的次数——**判断"卡不卡"要看这两个，别看平均 fps**。

直接调用也行：

```python
import bench;    bench.fps(); bench.mem(step=50, steps=8); bench.stress(batch=20, limit=600)
import touchcal; touchcal.run(); touchcal.echo()
import demo_icons; demo_icons.run()          # run(fps_limit=30) 走 LVGL 原生 33ms 节奏
import bench_fill;  bench_fill.run(30)       # 定位"哪一段填充在卡"
import bench_gauge; bench_gauge.run(20)      # 各刷新场景的纯渲染耗时
```

**串口交互**：设备进 REPL 前先发 `Ctrl-C`；不要用 `mpremote exec`（会重复软复位，
`main.py` 又跑起来）。

---

## 9. 踩坑总表

### 9.1 C 模块 / 固件构建

| 现象 | 根因 | 对策 |
|---|---|---|
| `unknown type name 'STATIC'` | `STATIC` 是 MP 内部宏，USER_C_MODULES 环境没定义 | 自研模块一律 `static` |
| `no member named 'locals_dict'` | MP 1.29 改了 slot 布局 | 用 `MP_DEFINE_CONST_OBJ_TYPE(...)`，别手写结构体 |
| `MP_QSTR_xxx undeclared` | qstr 提取器的预处理不带 CMake INTERFACE 的宏 | `MP_QSTR_*` 必须出现在无条件编译的源码里 |
| ROM 压缩失败 | 字符串字面量含非 ASCII | 注释可中文，字符串必须纯 ASCII |
| `USER_C_MODULES="a;b"` 崩 | Makefile 未加引号，分号被 shell 拆开 | 只传 `cmodules/` 一个目录 |
| `mp_obj_int_to_bytes_impl` 未声明 | MP 1.29 删了该函数 | CI 里 patch `gen_mpy.py` 模板 |
| 组件 `unknown name` | 清单写错位置 | 在 `ports/esp32/main/idf_component.yml` 的 `dependencies:` 下 |
| 连续 `draw_bitmap` 第二次失败 `0x103` | DPI 开了 `use_dma2d`，拷贝前零超时拿信号量 | 已封装 `dsi_draw_bitmap_sync()` |

### 9.2 显示 / LVGL

| 现象 | 根因 | 对策 |
|---|---|---|
| 屏初始化成功但全黑 | 背光**低电平有效** | `backlight()` 已反相，别按"高电平亮"改 |
| `print(lv_obj)` / `dir(lv_obj)` 直接 panic | 绑定在 MP 1.29 的成员/打印槽缺陷（MTVAL `0x0001xxxx`） | 不打印、不枚举 lv 对象 |
| 界面卡住不动 | 主循环没调 `tick()` | 每轮 `display.tick()` |
| 全屏动画只有 ~37 fps | flush 带宽，80 行 × 10 块同步刷 | 改局部刷新，别整屏重画 |
| 大量控件以为会崩 | 误判，实测 600 个正常 | 内存不是瓶颈，看 §9.2 第二条 |
| 隔一会儿顿一下 | 主循环混进同步阻塞（statvfs 193 ms / 指针 24 ms / 写文件 40–224 ms） | 见 §2.5 排查表 |
| 写文件时屏幕**闪青蓝色**（白字瞬时消失、底色变青） | 写 flash 前 IDF 调 `spi_flash_disable_interrupts_caches_and_other_cpu()` 关 L2 cache，`app_main` 与代码在 flash/PSRAM 上取不到，**最重要的**是 DPI 的 fb 在 PSRAM 里也读不到 → DSI 断流，屏上残留青蓝色 | 让 `SPI_FLASH_CACHE_NO_DISABLE=1`：`CONFIG_SPIRAM_XIP_FROM_PSRAM=y`（连带 `SPIRAM_FETCH_INSTRUCTIONS` / `SPIRAM_RODATA`），并配 HEX 模式 / 200 MHz / L2 256 KB / 128B 行。详见 §9.5 |
| `gc.threshold` 设小后 fps 崩到 7 | 堆碎片化，分配变慢 | 别动，默认 -1 交给自动 GC |
| 仪表盘刻度与进度弧错位 | scale 的 `rotation` 起点写反 | 与 arc 同起点：`set_rotation(135)` + `angle_range(270)` |
| 帧率卡在 26–27 上不去 | 刷新定时器还是默认 33 ms（硬上限 30 fps） | `disp.get_refr_timer().set_period(16)`，见 §2.6 |
| 调完定时器可变帧率还卡在 46 | 主循环末尾 `sleep_ms(5)` 直接计入每帧 | 改 1 ms，主循环 45→170 次/秒 |
| `lv.display_refr_timer(disp)` **崩机** | 它是 `display_t` 的方法，不是模块级函数；传指针进去 `Load access fault` | 用 `lv.display_get_default().get_refr_timer()` |
| `lv.font_montserrat_48` 报 `AttributeError` | `lv_conf.h` 只编了 14 / 16 / 24 三档 | 用 `lv_font_conv` 生成 binfont，见下方 |
| 大字号用缩放实现，发糊且 fps 崩到 3 | `set_style_transform_scale()` 每次绘制都重新采样位图 | 用真字号 binfont，不要缩放 |
| arc 角度报 `can't convert float to int` | `set_start_angle` / `set_end_angle` **只收 int** | 先 `int()` 取整；分段要留 1° 重叠盖拼缝 |
| 给 arc 设 `set_style_bg_grad_*` 无效 | `lv_draw_arc_dsc_t` 只有单个 `color` 字段，没有 grad | **arc 不支持渐变**，用单色或拆多段固定色弧去拼 |

**大字号：固件里没有就得自己生成**

固件只编了 montserrat 14/16/24，写更大字号直接 `AttributeError`。
离线生成只含数字的 binfont（8.4 KB，4bpp）：

```bash
npx lv_font_conv@1.5.2 --size 64 --bpp 4 --format bin --no-compress \
  -o src/fonts/num64.bin --font Montserrat-SemiBold.ttf -r 0x30-0x39
```

```python
with open("/fonts/num64.bin", "rb") as f:
    _buf = f.read()                      # 必须模块级常驻引用！
font = lv.binfont_create_from_buffer(_buf, len(_buf))
```

**`_buf` 一定要用模块级变量活着**。局部变量被 GC 回收后，字模就是野指针，
后面绘制时崩，而且崩在毫不相关的调用点上，极难查。

### 9.3 触摸

| 现象 | 根因 | 对策 |
|---|---|---|
| I2C 扫到 0x5D，驱动在 0x14 失败 | 驱动被建两次，复位改了地址 | `indev.get_touch()` 复用 |
| 运行中抛 `ENODEV` 打断主循环 | 地址漂移 + 异常穿透进 LVGL | 驱动 `_recover()` + 回调兜异常 |
| 点击位置整体偏移 | 原始坐标 ≠ 屏幕坐标 | `touchcal.run()` 标定 |
| 圆屏四角点不到 | 800×800 是圆形可视区 | 交互元素放半径 ≤350 内 |
| 读到满屏 `(799,799)` | 触点数为 0/>5 时没丢弃残留寄存器 | 判 `n == 0 or n > 5` 后清标志 |

### 9.4 音频 / WiFi

| 现象 | 根因 | 对策 |
|---|---|---|
| 静音但时钟正常 | 音量寄存器 `0x00` | 写 `0xBF` |
| 启动后黑屏等 7 秒才进界面 | 在设备上用 Python 现算音色（6 音 × 6000 采样 × 5 泛音的 sin/exp） | 离线生成 PCM 文件，设备只 `read`（7682 ms → 244 ms） |
| 按一下画面顿一下、连按更卡 | `i2s_tx` 默认 `ibuf=8192` 装不下整段音色，`write()` 阻塞 200 ms，且发生在 LVGL 事件回调里 | `ibuf` 大于单次写入字节数，250 ms 音色给 64 KB，见 §4.2.1 |
| `I2S` 第二实例把第一个干掉 | 同 `i2s_id` 单例 | 分时 / `audio_duplex` |
| 双工 `readinto()` 永久阻塞 | master 下 TDM 的 `bclk_div` 不生效 | TX/RX 都改 std 32bit |
| AEC 压不下去 | ref 通道拿错，或没用 16 kHz | ref = MIC3，24k→16k 整数抽取 |
| `active(True)` 后 `scan()` 得 0 个 AP | hosted 链路未建好 | 等 1–2 s（`net.scan()` 内置） |
| 开机 WiFi 一直 IDLE | C6 启动要十几秒 | `net.wait_connected()` |
| `bytearray * int` TypeError | MP 不支持 | 用 `bytes * int` |
| `array.frombytes` 不存在 | MP 的 array 无此方法 | `struct.unpack_from` 逐项拆 |
| `machine.I2S` 没有 `read()` | 只有 `readinto(buf)` | 预分配 `bytearray` |

---

### 9.5 写 flash 与显示共存（青屏的完整闭环）

**现象**：界面稳定跑着，一旦 `open(..., "w")` 写 LittleFS，整屏瞬间变青蓝色、文字消失，几十到两百毫秒后自己恢复。改 `FILE_LOG_MS` 只改变发生频率，不改变现象。

**因果链**

```
Python open/write
  → littlefs 擦块 / prog
  → spi_flash_write
  → spi_flash_disable_interrupts_caches_and_other_cpu()   ← 关键
      关 L1+L2 cache，并让另一个核自旋
  → app 的 .text/.rodata 在 flash 上 → 取指失败
  → DPI 的 framebuffer 在 PSRAM 里 → L2 关了也读不到
  → GDMA 拉不到像素 → DSI 无输出 → 面板显示残留数据（青蓝）
```

是否走这一步由 Kconfig 决定：

```
SPI_FLASH_CACHE_NO_DISABLE = AUTO_SUSPEND || (SPIRAM_FETCH_INSTRUCTIONS && SPIRAM_RODATA)
                             || APP_BUILD_TYPE_RAM
```

默认板配置三项全否 → 值为 0 → **每次写 flash 都关 cache**。所以这不是 LVGL、不是双缓冲、不是 LittleFS 参数的问题，前面几轮调 `progsize` / 换 fb 数量都改不动它。

**修复**（`boards/ESP32_P4_WS34/sdkconfig.board`）

```
CONFIG_SPIRAM_XIP_FROM_PSRAM=y     # 自动 select 下面两项 + FLASH_LOAD_TO_PSRAM
CONFIG_SPIRAM_FETCH_INSTRUCTIONS=y
CONFIG_SPIRAM_RODATA=y
# 配套：CONFIG_SPIRAM_MODE_HEX / 200MHz / CACHE_L2_256KB / LINE_128B
```

代价：PSRAM 少约 4.1 MB。

> ⚠️ 只加 `SPIRAM_XIP_FROM_PSRAM` 一项实测**仍然青屏**，必须把 HEX / 200 MHz / L2 256 KB / 128B 行一起对齐（照 `referCode` 那份 IDF 工程抄），否则 PSRAM 取指带宽不够、照样断流。

**修复后还剩什么**

| 操作 | 实测耗时 | 是否超一帧（16.7 ms） | 现象 |
|---|---|---|---|
| NVS `commit()` | 最大 14.7 ms | 否 | 无感 |
| LittleFS 追加 1 行 | 44 – 224 ms | 是 | 掉 2–3 帧，**不再青屏** |
| TF 卡追加（32 GB FAT32） | p50 2.9 ms / p99 12.8 ms，100 次 0 超帧 | 否 | 无感 |

- `statvfs("/")` 单次 193 ms，属于同一类阻塞，同样会顿一下（现在靠 5 分钟一次 + 缓存规避）。
- 产品结论：**闪青不是可接受缺陷，掉帧可以接受**。写 flash 只掉帧即达标。

**应用层怎么用**

1. 一次写文件控制在十几毫秒内；写 4 KB 以上必然超帧，别放在渲染循环里。
2. 需要高频写日志 → 写 TF 卡（独立 SDMMC 控制器，写卡不关 cache、不动 PSRAM），实测 411 KB/s 写、336 KB/s 读。
3. 必须写内部 flash 的配置类数据 → 优先 NVS `set_i32` + `commit()`（单条 ≤15 ms），或攒一批再落盘。
4. `boot.py` 已用 `readsize=1024, progsize=1024` 重挂 LittleFS，写放大比默认小；再往下压收益有限（1024 与 256 实测差距 <2%）。

---

### 9.6 TF 卡：128 字节对齐（固件层已修）

**现象**：TF 卡能挂载、能读写，但顺序读只有 1.35 MB/s、写 0.41 MB/s，像是"卡很垃圾"。

**根因**：P4 的 SDMMC 走 DMA，**要求缓冲 128 字节对齐**（一个 cache line）。
MicroPython 的 GC 堆只保证 8 字节对齐，所以 `f.read()` / `f.write()` 拿到的缓冲天然不对齐，
驱动退化成**每扇区一次事务**，每次固定开销约 350 µs —— 于是吞吐与单次传输长度无关，
调 `freq`、换 `width`、换更大的 chunk 都没用。

同一块内存，只改起始偏移：

| 路径 | 未对齐 | 128B 对齐 | 时钟 |
|---|---|---|---|
| 裸块读 `readblocks` | 1.45 MB/s | **16.7 MB/s** | 40 MHz |
| FAT 读 `readinto` | 1.35 MB/s | **11.8 MB/s** | 40 MHz |
| FAT 写 `write` | 0.41 MB/s | **5.2 MB/s** | 40 MHz |
| 裸块读（20 MHz 对照） | 1.45 MB/s | 8.85 MB/s | 20 MHz |

对齐后 8.85 MB/s ≈ 4-bit 20 MHz 理论值（10 MB/s）的 88%，说明这才是总线真实能力；
40 MHz 再翻一倍。写只有 5 MB/s 是卡本身的编程时间，与总线无关。

**已在固件层修掉**（`patches/fix_sd_alignment.py`，CI 编译前自动应用）

退化发生在 IDF 的兜底分支（`components/sdmmc/sdmmc_cmd.c`）：临时缓冲只分配
一个扇区，然后逐块收发：

```c
tmp_buf = heap_caps_malloc(block_size, MALLOC_CAP_DMA);      // 只有 512 B
for (i = 0; i < block_count; i++) {
    sdmmc_read_sectors_dma(card, tmp_buf, blk + i, 1, ...);  // 每扇区一次事务
}
```

补丁不动 IDF，只在 MicroPython 的块设备入口（`machine_sdcard.c` 的
`readblocks` / `writeblocks`）包一层：

- 缓冲已 128 B 对齐 → 原路径直通，零开销
- 未对齐 → 经一块 32 KB 内部 DMA 缓冲，按「多扇区」分块搬运

MicroPython 的 FATFS 挂载同样走 blockdev 协议调这两个函数，所以改入口等价于
覆盖了 Python 侧全部 SD 访问。补丁带锚点校验：MicroPython 升级后源码结构变化
会以退出码 1 中止编译，不会静默改错。

**应用侧怎么用**：直接写，不用管对齐。

```python
import sdcard
card = sdcard.mount()          # 上电 + 挂载；失败自动 deinit 释放 host

with open("/sd/data.bin", "rb") as f:
    while True:
        chunk = f.read(65536)  # GC 分配的缓冲未对齐也没关系
        if not chunk:
            break
        handle(chunk)

card.copy("/stability.log", "/sd/stability.log")   # 跨文件系统搬运
```

`card.buffer(n)` 仍保留，但价值只剩「省掉反复分配的 GC 压力」；
`align_probe=True` 是给**换回未打补丁的固件**留的兜底开关（71 ms 探一次对齐起点）。

**验收**：`src/bench_sd.py` 打印的「对齐 / 未对齐」比值应 ≈ 1.0；
若 ≈ 0.15，说明固件没打补丁。

补丁上线后的实测（本板，32 GB FAT32，40 MHz，`bench_sd.py`）：

| 写法 | 吞吐 | 说明 |
|---|---|---|
| 裸块读（对齐） | 15.8 MB/s | 直通 DMA |
| 裸块读（未对齐） | 12.1 MB/s | 比值 1.31（打补丁前是 1/6.4），差的是一次内存拷贝 |
| `f.read(64K)` | 7.1 MB/s | 每次新分配 bytes + 一次中转拷贝 |
| `readinto` 复用缓冲 | 11.3 MB/s | 零拷贝，极限读速用这个 |

也就是说：**日常 `f.read` / `f.write` 直接用**，已经比打补丁前快 5 倍以上；
只有要把总线跑满（如大文件搬运）时才需要 `card.buffer()` + `readinto`。

**顺带两个硬件事实**

- 卡座 VDD 由 **GPIO45 → AO3401（P 沟道 MOS）** 开关，**低电平导通**。
  不驱动时引脚高阻、靠栅极下拉也是导通（实测吞吐与驱动为 0 完全一致，1219 vs 1188 KB/s），
  所以要断电复位卡（换卡、卡死恢复）必须显式控制。`lib/sdcard.py` 已接管。
- 时钟用 `SDMMC_FREQ_HIGHSPEED`（40 MHz），与微雪 BSP 一致；BSP 同时用 P4 内部
  **LDO_VO4** 给卡座 IO 供电，板级宏 `MICROPY_HW_SDMMC_LDO_CHAN_ID = 4` 已对齐。

**排查顺序**（下次再遇到"卡慢"）

1. 先跑 `src/bench_sd.py`，看「对齐 / 未对齐」比值：
   - 比值 ≈ 1.0 → 补丁生效，别再折腾对齐
   - 比值 ≈ 0.15 → 固件没打补丁（检查 CI 里 `fix_sd_alignment` 那一步是否成功）
2. 补丁在位仍慢，才去查硬件：卡座供电（LDO4 / 外部 MOS）、4 条数据线是否都连通、
   `freq` 是否被卡协商降下来。

---

## 10. 未完成 / 下一步

| 项 | 状态 | 说明 |
|---|---|---|
| 双缓冲 | 已评估，回退单缓冲 | 两种都试过：DPI `num_fbs=2` 只能解决撕裂，但 LVGL 仍得先把脏区拷进后台 fb；`LV_DISPLAY_RENDER_MODE_DIRECT` 双缓冲数据正确，却因渲染/拷贝/flush 三条流抢 PSRAM 总线，render 31.2 ms、封顶 29.8 fps、CPU 96%。当前**单 fb + 内部 SRAM 绘制缓冲 + PARTIAL** 最优：render 2.02 ms、frame 12.11 ms、封顶 82.5 fps |
| 长稳 24h | 未做 | 观察 `gc.mem_free()` 与 LVGL 是否缓慢下降 |
| 电源自锁 / 长按关机 | 未做 | 骨架见 §6.3，接之前先确认不会把自己锁死断电 |
| 音频流式播放 | 未做 | 长音频按 10–20 ms 分块 `write()` |
| 换屏能力（init 表抽到 Python） | 未做 | 见 §2.7 |
| RTC / 充电实测 | 待硬件 | 驱动就绪，板未装配 |
| 官方 LVGL demo | 不可用 | `lv_conf.h` 里 `LV_USE_DEMO_*` 全 0，且 demo 是 C 函数未进绑定 |
