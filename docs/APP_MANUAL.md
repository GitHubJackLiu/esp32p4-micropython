# ESP32-P4 应用编程手册

> **这份手册不需要源码仓库。** 板子已经烧好固件、装好驱动层，你只需要会用 Python 写 `.py` 文件、
> 能把它传到板子上、能看懂串口输出。
>
> 手册里所有数值都是在这块板子上实测出来的，不是估算。换上手册第 13 页以后的内容之前，
> 建议先读完第 1～3 章，能省掉大半问题。

---

## 0. 你手上有什么

| 项 | 值 |
|---|---|
| 板卡 | Waveshare ESP32-P4-WIFI6-Touch-LCD 3.4″，**800×800 圆屏**，32 MB Flash |
| 主控 | ESP32-P4 rev 1.0（无射频，WiFi/BT 由板载 ESP32-C6 提供） |
| 运行时 | MicroPython v1.29.0 + LVGL 9.3.0（**已烧录，不用编译**） |
| 内存 | PSRAM 31.5 MB，LVGL 与 Python 堆共用这一块 |
| 驱动层 | 已装在设备 `/lib` 下：显示、触摸、音频、WiFi、电源、RTC |

你需要准备的只有：USB 数据线、装了 Python 3 的电脑、`pip install mpremote`。

> 前提：板子**已经烧好固件**。如果拿到的是全新板、串口里连 MicroPython 的
> `>>>` 提示符都没有，说明固件还没烧，这份手册用不上——需要先解决固件问题。

---

## 1. 设备文件系统（先认路）

```
/main.py            开机自动执行。现在是演示应用，可以覆盖掉
/boot.py            开机最早期执行，一般不动
/board_config.py    引脚与总线配置，所有硬件参数都从这读

/lib/               驱动层。只调用，不要改
  display.py          屏幕 + LVGL 初始化（唯一推荐入口）
  indev.py            触摸接入
  net.py              WiFi
  audio/              ES8311 播放 / ES7210 录音
  touch/              触摸芯片驱动
  power/ rtc/         充电 IC / RTC 驱动（本板未装配这两颗芯片）

/fonts/             位图字体：num64（64px 数字）、cjk36、volt36
/glyphs/            开机动画字模
/tones.bin          6 个八音盒音色 PCM，144 KB
/touch_calib.json   触摸标定系数，删掉会退回等比缩放
```

**不要修改 `/lib` 里的任何文件。** 想改行为就在自己的代码里包一层，改 `lib` 会在
下次固件更新时全部丢失，而且很难排查。

### 1.1 必须加的一行

`/lib` 不在 MicroPython 的默认搜索路径里。**你自己写的 `main.py` 开头必须补上**，
否则 `import display` 直接报 `ImportError`：

```python
import sys
if "/lib" not in sys.path:
    sys.path.append("/lib")
```

如果你的程序不是 `main.py`（比如 `myapp.py`），而 `main.py` 里已经做过这一步，
你自己文件里就不用重复写了。但加上不会错，建议一律加上。

---

## 2. 上传与运行

```bash
pip install mpremote

# 传一个文件上去（Windows 串口通常是 COM3，macOS/Linux 是 /dev/ttyACM0 之类）
mpremote connect COM3 fs cp myapp.py :myapp.py

# 看设备上有什么
mpremote connect COM3 fs ls :

# 进交互终端，退出按 Ctrl-]
mpremote connect COM3 repl
```

在 REPL 里手动跑一次：

```
>>> import myapp
>>> myapp.run()
```

### 2.1 让它开机自动跑

把你的文件覆盖成 `/main.py`：

```bash
mpremote connect COM3 fs cp myapp.py :main.py
mpremote connect COM3 reset
```

**覆盖前先备份原来的演示应用**，否则就没了：

```bash
mpremote connect COM3 fs cp :main.py main_demo_backup.py
```

想恢复：`mpremote connect COM3 fs cp main_demo_backup.py :main.py`

### 2.2 卡住了怎么救

| 情况 | 做法 |
|---|---|
| 程序在跑，想停下来 | 在 REPL 里按 **Ctrl-C**，回到 `>>>` |
| 程序一上电就崩，REPL 进不去 | REPL 里 Ctrl-C 打断启动，或 `mpremote connect COM3 fs rm :main.py` |
| 屏幕白屏/花屏 | 先 `mpremote connect COM3 reset`；仍不行再断电重上 |
| 串口没有任何输出 | 检查是不是被别的软件（串口助手、IDE）占用了 |

---

## 3. 最小可运行程序

```python
# myapp.py
import sys
if "/lib" not in sys.path:
    sys.path.append("/lib")

import lvgl as lv
import display


def run():
    display.init(buf_lines=80, backlight=60, touch=True)
    scr = lv.screen_active()

    lab = lv.label(scr)
    lab.set_text("HELLO P4")
    lab.center()

    while True:
        display.tick()          # 每轮必须调，界面才会动
```

传上去执行 `import myapp; myapp.run()` 就能看到字。

**三条必须记住的事**：

1. `display.init()` 一次把面板、LVGL、触摸都建好，重复调用是安全的
2. `display.tick()` 就是 `lv.timer_handler()`，**主循环每轮都要调**
3. 任何一步阻塞超过 100 ms，界面就僵（这是最常见的"卡顿"来源，见第 10 章）

---

## 4. 显示层 API

```python
import display

info = display.init(buf_lines=80, backlight=60, touch=True)
# info = {width, height, color_format, buf_lines, buf_bytes}
```

| 函数 | 说明 |
|---|---|
| `init(buf_lines=80, backlight=60, touch=True)` | 面板 + LVGL + 可选触摸。`buf_lines` 越大帧率越好、内存越多（80 行 = 125 KB） |
| `screen()` | 等价 `lv.screen_active()`，往上加控件 |
| `tick()` | 跑一次 `lv.timer_handler()`，主循环每轮调 |
| `run(delay_ms=5)` | 阻塞式无限泵 LVGL，只适合做演示 |
| `brightness(pct)` | 背光 0–100 |
| `show_text(text)` | 最简单的一屏文字，用来确认链路通 |
| `show_touch_test()` | 触摸测试界面 |
| `touch_attached()` / `lvgl_available()` | 状态查询 |

想确认硬件没问题，先跑这一句：

```python
import display; display.show_text("OK")
```

### 4.1 可用字体只有三档

固件里只编了 Montserrat **14 / 16 / 24** 三个字号：

```python
lv.font_montserrat_14      # 小字、标签
lv.font_montserrat_16
lv.font_montserrat_24      # 大字、数值
```

写 `lv.font_montserrat_48` 会直接 `AttributeError`——**固件里没有就是没有**，
不能靠写更大的数字拿到。要大字号必须用位图字体，见 §4.2。

### 4.2 大字号：用现成的 64px 数字字体

设备上已经放好了 `/fonts/num64.bin`（64 px，只含 0–9，8.4 KB）：

```python
_buf = None                     # 必须模块级常驻引用！

def num_font():
    global _buf
    if _buf is None:
        with open("/fonts/num64.bin", "rb") as f:
            _buf = f.read()
    return lv.binfont_create_from_buffer(_buf, len(_buf))
```

**`_buf` 一定要用模块级变量活着。** 如果你写成局部变量，函数返回后它被 GC 回收，
字模就成了野指针——后面某次毫不相关的绘制调用会崩，极难查。

**不要用 `set_style_transform_scale()` 放大小字号**。它确实存在，但那是每次绘制都
重新采样位图，实测帧率从 20 掉到 3，而且放大后是糊的。

---

## 5. 坐标系与圆屏

屏幕物理尺寸 800×800，但**可视区是圆的**，半径 400，圆心 `(400, 400)`。
四个角看不见，任何东西放到角落都白放。

- 交互元素建议放在**半径 ≤ 350** 以内
- 按钮不要小于 **60×60 px**（触摸标定残差约 4 px，太小容易点不中）
- 想画满一圈装饰性元素，用极坐标算位置，别用矩形排布

```python
import math

def polar(cx, cy, r, deg):
    """以 3 点方向为 0°、顺时针为正，返回屏幕坐标。"""
    a = math.radians(deg)
    return int(cx + r * math.cos(a)), int(cy + r * math.sin(a))
```

---

## 6. 控件速查

以下构造函数在**本固件上全部可用**，已验证：

```
label  obj  button  bar  slider  switch  checkbox  dropdown
arc  scale  line  chart  textarea  table  roller  spinner
led  image  tabview  keyboard  calendar  list  msgbox  win
spangroup  animimg
```

常用常量：

```python
lv.color_hex(0x00E5FF)          # 颜色
lv.EVENT.CLICKED                # 点击
lv.EVENT.VALUE_CHANGED          # 值变化（滑条、开关、下拉）
lv.STATE.CHECKED                # 选中状态
lv.TEXT_ALIGN.CENTER            # 文本对齐
lv.PART.MAIN / lv.PART.INDICATOR # 样式部件
```

### 6.1 通用写法：文本标签

```python
def txt(parent, text, x, y, w, h, color=0xFFFFFF,
        font=lv.font_montserrat_14, align=None):
    lab = lv.label(parent)
    lab.set_text(text)
    lab.set_pos(x, y)
    lab.set_size(w, h)
    lab.set_style_text_color(lv.color_hex(color), 0)
    lab.set_style_text_font(font, 0)
    if align is not None:
        lab.set_style_text_align(align, 0)
    return lab
```

### 6.2 按钮 + 点击回调

```python
btn = lv.button(scr)
btn.set_pos(300, 500)
btn.set_size(200, 80)
btn.set_style_bg_color(lv.color_hex(0x142C3E), 0)
btn.set_style_radius(10, 0)

cap = lv.label(btn)
cap.set_text("PRESS")
cap.center()


def on_click(e):
    print("clicked")            # 只打印字符串，绝不打印 lv 对象


btn.add_event_cb(on_click, lv.EVENT.CLICKED, None)
```

回调函数**只收一个参数** `e`。要在循环里批量建按钮，用默认参数把下标绑进去：

```python
for i in range(6):
    b = lv.button(scr)

    def on_click(e, idx=i):
        print("btn", idx)

    b.add_event_cb(on_click, lv.EVENT.CLICKED, None)
```

### 6.3 滑条（注意两个参数）

```python
sld = lv.slider(scr)
sld.set_pos(200, 620)
sld.set_size(400, 22)
sld.set_range(5, 100)
sld.set_value(65, 0)            # ← 第二个参数是"是否动画"，必须给

def on_slide(e):
    import display
    display.brightness(sld.get_value())

sld.add_event_cb(on_slide, lv.EVENT.VALUE_CHANGED, None)
```

`bar.set_value()`、`slider.set_value()` 都要 `(value, anim)` 两个参数，
少一个会报 `TypeError`。

### 6.4 开关 / 复选框 / 下拉

```python
sw = lv.switch(scr)
sw.set_pos(200, 300)
sw.set_size(52, 28)
sw.set_state(lv.STATE.CHECKED, True)     # 默认打开

cb = lv.checkbox(scr)
cb.set_pos(200, 360)
cb.set_text("ENABLE")

dd = lv.dropdown(scr)
dd.set_pos(200, 420)
dd.set_size(160, 40)
dd.set_options("AUTO\nMANUAL\nANALOG")   # 用 \n 分隔
dd.set_selected(0)
```

### 6.5 曲线 / 波形

用 `lv.line` 画折线，这是本板上最省的做法（36 点、468×88 的区域实测约 11 ms/帧）：

```python
N = 36
W, H = 468, 88

box = lv.obj(scr)
box.set_pos(160, 442)
box.set_size(480, 100)
box.set_style_bg_color(lv.color_hex(0x061420), 0)
box.set_style_border_width(1, 0)
box.set_style_border_color(lv.color_hex(0x00E5FF), 0)

wave = lv.line(box)
wave.set_pos(6, 6)
wave.set_size(W, H)

pts = [lv.point_precise_t() for _ in range(N)]
for i, p in enumerate(pts):
    p.x = int(i * W / (N - 1))
    p.y = H // 2
wave.set_points(pts, N)
wave.set_style_line_width(3, 0)
wave.set_style_line_color(lv.color_hex(0xB6FF57), 0)
```

（`set_style_line_*` 属于样式接口，个别固件上可能不导出，用 `try/except` 包一下更保险。）

更新时**只改 `p.y`，复用同一个 `pts` 列表**，不要每次重建：

```python
import math
while True:
    for i, p in enumerate(pts):
        p.y = int(H / 2 + math.sin(i * 0.34 + phase) * 26)
    wave.set_points(pts, N)
    display.tick()
```

### 6.6 仪表盘 / 圆弧

`lv.arc` 加 `lv.scale` 刻度就是标准仪表盘：

```python
arc = lv.arc(scr)
arc.set_pos(50, 50)
arc.set_size(700, 700)          # 圆屏外圈，半径 350
arc.set_range(0, 100)
arc.set_start_angle(135)        # 只收整数
arc.set_end_angle(405)
arc.set_value(0)
arc.set_style_arc_width(14, lv.PART.MAIN)
arc.set_style_arc_color(lv.color_hex(0x142C3E), lv.PART.MAIN)
arc.set_style_arc_width(14, lv.PART.INDICATOR)
arc.set_style_arc_color(lv.color_hex(0xFF9500), lv.PART.INDICATOR)
arc.set_style_arc_rounded(True, lv.PART.INDICATOR)
```

刻度要对齐弧的起止角度（LVGL 的 0° 在 3 点方向、顺时针为正）：

```python
scale = lv.scale(scr)
scale.set_size(700, 700)
scale.set_pos(50, 50)
scale.set_mode(lv.scale.MODE.ROUND_INNER)   # 圆屏用内圈刻度
scale.set_total_tick_count(21)              # 总刻度数
scale.set_major_tick_every(5)               # 每 5 个一个长刻度
scale.set_label_show(False)                 # 不要它自带的数字
scale.set_range(0, 100)
scale.set_angle_range(270)                  # 270° 量程
scale.set_rotation(135)                     # ← 与 arc 的 135 起点一致，写 -135 会整体偏 180°
```

三条限制：

- `set_start_angle` / `set_end_angle` **只接受整数**，传 `22.5` 这种会报
  `TypeError: can't convert float to int`
- **`arc` 不支持渐变填充**。`lv_draw_arc_dsc_t` 只有单个 `color` 字段，
  设 `set_style_bg_grad_*` 对 ARC 无效。要渐变只能拆成多段固定颜色的弧去拼
- **不要用 `lv.line` 做指针**。指针的脏区是两端点的外接矩形，一动就迫使下层
  弧环整块重新光栅化：完整仪表盘 32 ms/帧，去掉指针降到 11 ms。用弧段本身当指示就够了

---

## 7. 触摸

`display.init(touch=True)` 已经把触摸驱动建好并绑到 LVGL，**直接点按钮就能用**，
不需要写任何触摸代码。

**不要再调 `touch.create()`。** 触摸芯片每次构造都会复位，地址由复位瞬间的电平决定，
重复构造会让先建的实例全部失效。

需要读原始坐标（比如自己做手势判断）时：

```python
import indev
tp = indev.get_touch()          # 取已有实例，永远不要新建
p = tp.read()                   # (x, y, True) 或 None
indev.stats()                   # {reads, presses, errors, last, ...}
```

坐标已经过仿射校正，和屏幕像素一致。如果发现点击位置整体偏移，
是 `/touch_calib.json` 丢了或者板子换过触摸屏，此时需要重新标定——
标定程序不在本手册范围内，请联系提供设备的人。

---

## 8. 音频

硬件是 ES8311（扬声器侧）+ ES7210（麦克风侧），同一组 I2S 引脚。

### 8.1 放一个音

```python
from machine import I2C, Pin
import board_config as cfg
import audio

b = cfg.I2C_BUS[0]
i2c = I2C(b["id"], scl=Pin(b["scl"]), sda=Pin(b["sda"]), freq=b["freq"])

codec = audio.create("es8311", i2c, pa_pin=cfg.I2S_AUDIO["pa_enable"])
codec.init(rate=24000)              # 内部已写 0 dB 并开功放
codec.set_volume_pct(70)            # 0–100

i2s = audio.i2s_tx(rate=24000, ibuf=65536)   # ← ibuf 必须够大，见 8.2
i2s.write(audio.tone(500, 250, amp=0.5))     # 500 Hz / 250 ms 正弦
```

`audio.tone(freq, ms, rate=24000, amp=0.25)` 返回 int16 PCM bytes，
`amp` 是 0–1 的幅度。它是**一次性生成**，不是流式，长音频要自己分块。

### 8.2 最容易踩的坑：`write()` 会阻塞

`audio.i2s_tx()` 默认 `ibuf=8192`。**一次 `write()` 的字节数超过缓冲剩余空间时，
超出的部分只能边播边等，调用会一直阻塞到这段放完。**

| 写入内容 | `ibuf` | 单次 `write()` 耗时 |
|---|---|---|
| 250 ms 正弦（24 KB） | 8192（默认） | **约 200 ms** |
| 同上 | 32768 | 0.6 ms |
| 同上，紧接着再写一次（上一段没播完） | 32768 | **121–197 ms** |
| 同上 | **65536** | **0.5 ms**（连按三下也是 0.5 ms） |

规则一句话：**`ibuf` 要大于你单次 `write()` 的字节数。**

**这个坑最阴的地方**：`write()` 通常写在按钮回调里，那 200 ms 正好落在
`lv.timer_handler()` 内部 —— 表现是"按一下画面顿一下"，很容易误判成渲染慢。

```python
try:
    i2s = audio.i2s_tx(rate=24000, ibuf=65536)
except Exception:
    i2s = audio.i2s_tx(rate=24000)      # 退回默认 8192，别让音频初始化失败
```

64 KB 大约装得下 2.7 段 250 ms 音色。250 ms 内连按 4 次以上还是会开始阻塞，
真有这种需求就得把音色切块由主循环逐块喂。

### 8.3 播放与录音不能同时

I2S 按 id 存单例，**建第二个实例会把第一个干掉**。要边放边录必须用全双工通道
（`audio_duplex`，属于更高级的用法，本手册不展开）。

### 8.4 没声音怎么查

| 现象 | 原因 | 处理 |
|---|---|---|
| 完全无声，但没报错 | 音量寄存器写了 `0x00`（-95.5 dB 静音） | `codec.init()` 已代写 `0xBF`，别自己写寄存器 |
| 有轻微"哒"声没内容 | 直流跳变，说明硬件通路是好的 | 问题在 codec 配置或数据格式 |
| 音调不对、速度不对 | 单声道数据喂给了立体声 DAC | 用 `audio.tone()`，它默认双声道填充 |

---

## 9. WiFi

```python
import net

net.available()                     # 固件是否编入 WiFi
net.scan()                          # 扫描热点
net.connect("SSID", "PASS", timeout=15)
net.wait_connected(timeout_s=15)    # 需要联网的业务一律用这个
net.info()                          # {mac, status, connected, ifconfig, rssi}
net.check_internet()                # 最小 HTTP 请求，验证 DNS+TCP 真通
```

**WiFi 从断电到可用要十几秒。** P4 自己没有射频，WiFi 靠板载的 ESP32-C6，
要等 C6 自身启动 + 建立链路 + WPA 握手。开机第 4 秒仍然是未连接状态，这正常。

所以：**不要在开机瞬间判断联网状态，也不要 `while not connected: sleep()` 死等**，
用 `net.wait_connected()`，或者把联网逻辑放到主循环里延迟执行。

---

## 10. 性能与卡顿

这是最容易出问题的一章。请求明确：**界面上"隔一会儿顿一下"，九成不是渲染慢，
而是主循环里混进了同步阻塞。**

### 10.1 实测性能基线

| 场景 | 耗时 | 折算 |
|---|---|---|
| 全屏刷新 800×800（1.28 MB） | 26.95 ms | 37 fps |
| 300×300 局部刷新 | 5.86 ms | 171 fps |
| 25 个小方块持续换色 | — | **204 fps** |
| 完整应用（仪表盘 + HUD + 波形 + 控件） | 15–16 ms/帧 | **47–50 fps** |

结论：瓶颈是**刷屏带宽**，不是渲染。所以动画、列表滚动都要按"只重绘变化区域"设计，
能局部更新就不要整屏重画。

### 10.2 四个隐性阻塞（实测数字）

按这个顺序查，都是踩过的：

| 阻塞源 | 单次耗时 | 典型错法 | 正确做法 |
|---|---|---|---|
| `os.statvfs("/")` | **193 ms** | 每 500 ms 刷一次存储占用 | 缓存结果，5 分钟一次 |
| `lv.line` 指针 | **24 ms** | 每帧跟着数值动 | 别用指针，用弧段当指示 |
| 写文件 `open(...,"a")` | **199 ms** | 每 60 秒记一条日志 | 5 分钟一次，攒够行数重写 |
| ADC 后接 `sleep_ms(2)` | 6 ms / 3 次 | 为"稳定"插延时 | 直接连读 4 次取平均，0.58 ms |
| 音频 `write()` | **200 ms** | `ibuf` 装不下整段音色 | `ibuf` ≥ 单次写入字节数，见 8.2 |

**还有一个隐藏的**：主循环末尾的 `time.sleep_ms(5)`。低帧率时它藏在空闲间隙里没人察觉，
一旦把帧周期压到 16 ms，它就**直接计入每帧**（16.6 + 5 = 21.6 ms，正好卡在 46 fps）。
要写就写 1 ms。

### 10.3 想提帧率：改刷新定时器

LVGL 的刷新定时器周期默认 **33 ms**，这是**帧率的硬上限 30 fps**。
你自己定的动画节拍调得再快也没用，会被它卡住。要更高必须改它：

```python
disp = lv.display_get_default()
disp.get_refr_timer().set_period(16)      # 对
```

| 刷新定时器 / 动画节拍 | fps | CPU | 图形负载 |
|---|---|---|---|
| 33 ms / 33 ms（默认） | 26–27 | 47% | 43% |
| 16 ms / 16 ms | **47–50** | 83% | 74% |

**绝对不要写 `lv.display_refr_timer(disp)`**。`dir(lv)` 里确实有这个名字，
`getattr` 也能取到（所以任何属性检查都会骗过你），但把 display 指针传进去
会直接 `Load access fault` 崩机。它被挂成了 `display_t` 的方法。

另外 `timer_t` 只有 `set_period`，**没有 `get_period`**，别去读。

三个配套条件，缺一个都上不去：

1. **动画节拍与刷新周期对齐**（都设 16 ms），否则每帧白等半个周期
2. 主循环的 sleep 改成 1 ms（见 10.2 最后一条）
3. **大面积控件要降频**：700×700 的仪表盘跟着 60 Hz 一起刷会吃掉 60% CPU，
   要按倍数降到 100 ms 左右一次

**为什么到不了 60**：单次刷新 14.7 ms → 硬上限 68 fps，只剩 12% 余量；
而且 Python 每调一次 `lv.timer_handler()` 有约 4 ms 固定开销，
这个轮询粒度会把 16 ms 定时器拖成实际约 20 ms 周期。
**48–50 fps 是这套 MicroPython + LVGL 组合的现实天花板**，要真上 60 只能砍刷新面积。

---

## 11. 三条红线

违反任意一条都会让程序崩或者界面僵住：

**1. 不要 `print` / `dir()` 任何 lv 对象**

```python
print(lab)              # 崩！Load access fault
print(dir(lab))         # 崩！
print(lab.get_text())   # 可以，只打印返回的字符串
```

这是本固件绑定层的缺陷，不是用法错误。调试时想看对象状态，就打印基本类型
（字符串、数字、列表）。

**2. 不要重复创建触摸驱动**

用 `indev.get_touch()` 复用。`display.init(touch=True)` 已经建好了。

**3. `tick()` 不能停**

LVGL 的刷新、动画、输入全在 `lv.timer_handler()` 里。主循环里任何一个分支
只要阻塞超过 100 ms，界面就会明显僵住。

---

## 12. 踩坑总表

| 现象 | 根因 | 对策 |
|---|---|---|
| `ImportError: no module named 'display'` | `/lib` 不在 sys.path | 开头加 `sys.path.append("/lib")` |
| 屏初始化成功但全黑 | 背光**低电平有效** | 用 `display.brightness()`，别自己写 GPIO |
| `print(lv_obj)` 直接崩 | 绑定层缺陷 | 不打印、不枚举 lv 对象 |
| 界面卡住不动 | 主循环没调 `tick()` | 每轮调 `display.tick()` |
| 帧率卡在 26–27 | 刷新定时器还是 33 ms | `disp.get_refr_timer().set_period(16)` |
| 改完定时器还是卡在 46 | 主循环有 `sleep_ms(5)` | 改成 1 ms |
| `lv.display_refr_timer(disp)` 崩机 | 它是 display 的方法，不是模块函数 | 用 `get_refr_timer()` |
| `AttributeError: font_montserrat_48` | 固件只编了 14/16/24 | 用 `/fonts/num64.bin` 位图字体 |
| 大字号发糊且帧率崩到 3 | 用了 `set_style_transform_scale()` | 用真字号位图字体，不要缩放 |
| `can't convert float to int` | arc 角度**只收整数** | 先 `int()` 取整 |
| 给 arc 设渐变无效 | `lv_draw_arc_dsc_t` 没有 grad 字段 | arc 不支持渐变，用单色 |
| 刻度与进度弧错位 | scale 的 `rotation` 起点写反 | 与 arc 同起点：`set_rotation(135)` |
| `set_value()` 报 TypeError | bar/slider 需要两个参数 | `set_value(v, 0)` |
| 按一下按键画面顿一下 | I2S `ibuf` 装不下整段音色 | `ibuf` ≥ 单次写入字节数（64 KB） |
| 播放时录音建第二个 I2S 后播放失效 | 同 `i2s_id` 单例 | 分时用，或走全双工 |
| 每整分钟闪一下 | 写文件阻塞 199 ms，打断出图 | 日志降到 5 分钟一次 |
| `bytearray * int` TypeError | MicroPython 不支持 | 用 `bytes * int` |
| `array.frombytes` 不存在 | MicroPython 的 array 没有此方法 | 用 `struct.unpack_from` |
| `machine.I2S` 没有 `read()` | 只有 `readinto(buf)` | 预分配 `bytearray` 传进去 |
| 开机瞬间 WiFi 一直未连接 | C6 启动要十几秒 | `net.wait_connected()` |

---

## 13. 排错流程

**第一步：确认链路是通的**

```python
import display; display.show_text("OK")
```

能看到字说明屏幕、LVGL、串口都正常，问题在你的代码逻辑。

**第二步：确认硬件在不在**

```python
import board_config as cfg
from machine import I2C, Pin

b = cfg.I2C_BUS[0]
i2c = I2C(b["id"], scl=Pin(b["scl"]), sda=Pin(b["sda"]), freq=b["freq"])
print([hex(a) for a in i2c.scan()])    # 只打印字符串列表，安全
```

正常应看到 `0x18`（ES8311）、`0x40`（ES7210）、`0x5d` 或 `0x14`（触摸）。

**第三步：看是"没画出来"还是"画出来又卡住"**

- 界面完全不动 → 检查 `tick()` 有没有在循环里
- 界面会动但一顿一顿 → 按 §10.2 的阻塞表逐项排查
- 直接崩、串口刷一大段寄存器信息 → 看 §11 三条红线，八成是打印了 lv 对象

**第四步：把问题缩到最小**

新建一个只保留出问题那几行的文件，其余全删。超过一半的"诡异问题"
会在这个过程里自己消失——通常是因为某个全局状态被前面的代码改过了。

---

## 附：板级参数（写代码时可能要查）

```python
import board_config as cfg

cfg.DISPLAY        # 分辨率、面板型号、复位/背光引脚
cfg.TOUCH          # 触摸芯片型号与 I2C 地址
cfg.I2C_BUS        # 主 I2C：id=0, SCL=8, SDA=7, 400 kHz
cfg.I2C_BUS_AUX    # 辅助 I2C：id=1, SCL=30, SDA=31, 100 kHz
cfg.I2S_AUDIO      # I2S 引脚：mclk=13 bclk=12 lrck=10 dout=9 din=11 pa=53
cfg.POWER          # 自锁 GPIO46、电源键 GPIO49（低有效）
cfg.RTC / cfg.CHARGER   # 本板未装配
```

**电源键**（只读，短按/长按自己判断）：

```python
from machine import Pin
import board_config as cfg

key = Pin(cfg.POWER["key"], Pin.IN, Pin.PULL_UP)
pressed = (key.value() == 0)        # 低电平按下
```

**电池电压**（GPIO22，分压比 (10+5.1)/5.1 ≈ 2.96）：

```python
from machine import ADC, Pin

adc = ADC(Pin(22))
adc.atten(ADC.ATTN_11DB)
uv = sum(adc.read_uv() for _ in range(4)) // 4
volt = uv / 1000000.0 * 2.9608
```

注意：**没接电池时这个引脚是浮空的**，读数会在 1.8–2.5 V 之间乱跳，这是正常的，
不是代码问题。
