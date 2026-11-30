# ESP32-P4 平台开发指导书

> **状态：平台能力已验证**。硬件能力层与构建流水线可用，剩余增强项见 §6.4。
> 最后更新：2026-11-28

---

## 0. 这个平台是什么

**定位**：为后续项目提供一套已验证的硬件能力层 + 构建/烧录/部署流水线。
**不包含**任何具体业务逻辑（雨量计算、上报策略、界面业务等）。

**硬件**：Waveshare ESP32-P4-WIFI6-Touch-LCD 3.4"

| 项 | 值 |
|---|---|
| SoC | ESP32-P4，**revision v1.0**（必须用 PRE_REV3 系列固件变体） |
| 无线 | 无射频，靠板载 **ESP32-C6** 经 SDIO 提供 WiFi/BLE（esp-hosted） |
| Flash | 32 MB（GigaDevice），**QIO @ 80 MHz** |
| PSRAM | HEX 模式，31.5 MB 可用堆 |
| 屏 | 3.4" 800×800，**JD9365**，MIPI-DSI 2-lane@1500Mbps，DPI 80MHz |
| 触摸 | **GT9271**（寄存器兼容 GT911），I2C 0x5D / 0x14 |
| 音频 | ES8311（DAC）+ ES7210（麦克风 ADC），I2S，功放使能 GPIO53 |

**软件版本锚点**

| 组件 | 版本 | 锁定位置 |
|---|---|---|
| MicroPython | v1.29.0 | `firmware.yml` 的 `mp_ref` |
| ESP-IDF | v5.5.2 | `firmware.yml` 的 `IDF_VER`（MicroPython P4 锁文件要求） |
| LVGL | **9.3.0** | 绑定子模块提交 `c033a98afddd…` |
| lv_binding_micropython | `032dda4b7e84…` | `firmware.yml` 拉取步骤 |
| 分区表 | app 4 MB | `partitions/partitions-32MiB.csv` |

---

## 1. 能力总览

| 能力 | 状态 | 入口 |
|---|---|---|
| 屏幕点亮 / 刷图 / 调光 | ✅ 实机 | `dsi_panel`（C 模块） |
| LVGL 图形界面 | ✅ 实机 | `display.py` |
| 触摸输入 | ✅ 实机 | `indev.py` + `touch/gt911.py` |
| 背光 PWM 0–100 | ✅ 实机 | `dsi_panel.backlight(pct)` |
| WiFi | ✅ 实机（含 HTTP 通） | `net.py` |
| I2C 总线与器件扫描 | ✅ 实机 | `board_config.py` + `machine.I2C` |
| 电源键读取 | ✅ 实机 | `board_config.POWER` |
| RTC BQ32002 | ⚠️ 驱动就绪，硬件未装 | `rtc/` |
| 充电 IP2369 | ⚠️ 驱动就绪，硬件未装 | `power/` |
| 音频播放（ES8311 DAC） | ✅ 实机（500Hz 正弦验证通过） | `audio/`（见 §4.5） |
| 音频录音（ES7210 ADC） | ✅ 实机（TDM 四路拆分验证通过） | `audio/es7210.py`（见 §4.6） |
| AEC 实时回采 | ⚠️ 硬件通，Python 层做不到同时收发 | 见 §6.2 |
| 电源自锁 / 关机 | 📝 仅文档约定，不排期 | 见 §6.1 |

---

## 2. 新项目接入步骤

1. **复制本仓库**为项目起点（或直接在本仓库开分支）。
2. **改配置**：
   - `config/board.json` —— 烧录脚本用（flash 大小、偏移、串口）
   - `src/board_config.py` —— **引脚与总线的唯一事实来源**，代码里不写死引脚
3. **建 GitHub 仓库并推送**，手动触发 `build-firmware`（见 §7）。
4. **烧录**：`python tools/flash.py --flash --port COMx --firmware <产物.bin>`
5. **部署应用**：`python tools/deploy.py --port COMx`（同步 `src/`）
6. **写应用**：从 `src/main.py` 开始。自检逻辑不属于应用，正式项目里应该关掉
   （见 §3 的入口约定）。

---

## 3. 分层架构与入口约定

```
cmodules/            只放"必须 C"的东西：时序、带宽、DMA
  dsi_panel/         面板 init 表、flush、背光 PWM
  micropython.cmake  所有 C 模块的唯一入口（见 §5 的分号坑）

src/lib/             能力层（纯 Python，可热改）
  display.py         显示统一入口（面板 + LVGL + 可选触摸）
  indev.py           触摸 → LVGL 输入设备
  net.py             WiFi（C6 hosted）
  audio/             ES8311 播放 + I2S 封装 + 测试音（见 §4.5）
  touch/             触摸驱动 + 型号分发
  rtc/  power/       RTC / 充电 IC
  boot_screen.py    几何自检图样（无 LVGL 时的兜底）

src/main.py          应用入口（当前是板级自检，正式项目请改造）

boards/              自定义板级定义（CI 拷进 ports/esp32/boards/）
partitions/          自定义分区表（CI 拷进 ports/esp32/）
docs/                架构决策、移植评估、本指导书
```

**入口约定**：应用从 `src/main.py` 的 `main()` 进入。自检（`banner/show_config/
scan_i2c/check_*/heartbeat`）只在平台验证阶段需要；正式项目建议保留一个
`--selftest` 开关或环境标志，默认直接进业务。

**判断标准**：某件事该不该写成 C 模块？
- 需要 DMA、每帧 MB 级数据、微秒级时序 → C
- 只是寄存器读写、协议、状态机 → Python

---

## 4. 已验证能力的用法

### 4.1 显示（C 模块 `dsi_panel`）

```python
import dsi_panel
dsi_panel.init()             # LDO3 → DSI bus → DBI → JD9365 → reset → 197 条命令
dsi_panel.backlight(60)      # 0..100；backlight(True/False) 也兼容
dsi_panel.fill(0xF800)       # RGB565 全屏填充
dsi_panel.blit(x, y, w, h, buf)   # 贴 RGB565 数据块，buf 长度须 ≥ w*h*2
dsi_panel.info()             # 尺寸/驱动/缓冲/亮度等
dsi_panel.deinit()
```

### 4.2 LVGL（`display.py`）

```python
import display
info = display.init(buf_lines=80, backlight=60)   # touch=True 默认自动接触摸
display.show_text("HELLO")
label = display.show_touch_test()                 # 计数按钮，验证交互
display.screen()          # lv.screen_active()，往上加控件
display.tick()            # 主循环每轮调用（或 display.run()）
display.brightness(40)
```

**Python 侧只碰 `display.py`**，不要直接调 `dsi_panel` 或 `lvgl`，
这样以后换屏/换框架只改一层。

### 4.3 触摸（`indev.py`）

```python
import indev
indev.attach_touch()      # 自动按 board_config 建驱动并绑定
indev.get_touch()         # 取已有实例 —— 上层必须复用它
indev.stats()             # reads / presses / errors / touch{addr, addr_flips}
```

> ⚠️ **绝不要重复创建触摸驱动**。GT9271 每次构造都会复位芯片，地址由复位瞬间
> 的 INT 电平决定（本板 INT 悬空），重复构造会把地址在 `0x5D` / `0x14` 之间改掉。

**坐标标定（已完成，实机）**。这颗触摸 IC 的原始坐标与屏幕坐标不重合
（点左上角读到 `(227,88)`），必须过一次仿射变换。工具与结果：

```python
import touchcal
touchcal.run()      # 五点标定：屏幕画靶心 → 采集原始坐标 → 最小二乘拟合 → 写 json
touchcal.echo()     # 标定后验证：十字跟随手指，显示屏幕/原始坐标
```

- 靶点：**上/右/下/左 + 中心**，半径 310。**圆屏**四角不可见，别用四角标定。
- 系数存 `/touch_calib.json`，`gt911.py` 构造时自动加载；
  没有文件时退回单纯的等比缩放（`src_width/src_height`）。
- 实机结果：5 点最大残差 **3.9 px**，3 点复验平均 **10.8 px**（≈1.3% 屏宽，
  按 60 px 以上的可点区域设计无感）。

### 4.4 WiFi（`net.py`）

```python
import net
net.available()                       # 固件是否编入 WiFi
net.scan()                            # 默认先等 2s（必须，见下方坑）
net.connect("SSID", "PASSWORD", timeout=15)
net.wait_connected(timeout_s=15)      # 等联网，需要联网的业务逻辑应该用这个
net.info()                            # {mac, status, connected, ifconfig, rssi}
net.check_internet()                  # 最小 HTTP 请求，验证 DNS+TCP 真通
```

> ⏱ **C6 从断电到可用要十几秒**（C6 自身启动 + hosted 建链 + WPA 握手）。
> 实测开机第 4 秒仍是 `STAT_IDLE`，一分钟左右才稳定 `STAT_GOT_IP`。
> **任何需要联网的逻辑都不要在开机瞬间判断**，用 `net.wait_connected()`。
> 平台的 `main.py` 也是这么处理的：自检里只等 1 秒就往下走，20 秒后在心跳里
> 做一次延迟复查并打结论，避免拖慢开机。

### 4.5 音频播放（`audio/`，纯 Python）

```python
from machine import I2C, Pin
import board_config as cfg
import audio

a = cfg.I2S_AUDIO
b = cfg.I2C_BUS[0]
i2c = I2C(b["id"], scl=Pin(b["scl"]), sda=Pin(b["sda"]), freq=b["freq"])
codec = audio.create("es8311", i2c, pa_pin=a["pa_enable"])
codec.init(rate=24000)                 # 内部已设 0 dB，开 PA
codec.set_volume_pct(60)               # 或 set_volume_db(-6)

i2s = audio.i2s_tx(rate=24000)
i2s.write(audio.tone(500, 250, amp=0.5))   # 500Hz / 250ms 正弦
```

**三个必须记住的约束**：

1. **MCLK 由固件补丁硬编码在 GPIO13，`mclk_multiple=512`** —— 24 kHz 下
   12.288 MHz，同时命中 ES8311 与 ES7210 的系数表。Python 侧不用传 `mck`。
2. **`machine.I2S` 同 id 不能双工** —— MicroPython 按 `i2s_id` 存单例，
   建第二个实例会 deinit 第一个。播放和录音只能分时用；边放边录必须走 C 模块。
3. **DAC32 音量寄存器：值越大越响** —— `0x00 = -95.5 dB（静音）`，
   `0xBF = 0 dB`，`0xFF = +32 dB`。`init()` 会显式写 0xBF，别自己写 0x00。

> 排查旁路：`codec.init(use_mclk=False)` 改从 BCLK 派生内部时钟。若此模式能出声，
> 说明 I2S 数据 / DAC / 模拟输出 / PA 全正常，问题只在 MCLK。
> 设备上的 `audioloop.py` 是现成的持续播放脚本，直接 `import audioloop`。

### 4.6 录音（`audio/es7210.py`，对齐小智 box_audio_codec）

硬件接线（本板实测确认）：

| ES7210 输入 | 实际接什么 |
|---|---|
| MIC1 | 真实麦 1 |
| MIC2 | 真实麦 2 |
| MIC3 | AEC 回采：RC 网络接 ES8311 OUTN/OUTP |
| MIC4 | 悬空 |

```python
import audio, board_config as cfg
from machine import I2C, Pin
from audio.es7210 import ES7210

b = cfg.I2C_BUS[0]
i2c = I2C(b["id"], scl=Pin(b["scl"]), sda=Pin(b["sda"]))
codec = ES7210(i2c).init()          # 四麦全开 + TDM I2S 输出

rx = audio.i2s_rx_tdm()             # 32bit stereo 骗过 std 驱动收 TDM
raw = bytearray(64 * 8)
n = rx.readinto(raw)
frames = split_tdm32(raw[:n])       # [mic1, mic3_ref, mic2, mic4]
```

设备上一键验证：`import audiorec; audiorec.run(3)`（打印四路 peak/RMS）。
实测安静环境：mic1/mic2 有环境声，mic3/mic4 接近静音——接线正确。

**为什么必须 TDM**：REG12 `SDOUT_MODE=00`（默认）时 ADC12→SDOUT1、
ADC34→SDOUT2。本板 DIN 只接 SDOUT1，默认模式下 MIC3 回采物理上到不了 P4。
设 `SDOUT_MODE=10`（TDM I2S）后四路都从 SDOUT1 出。

**TDM slot 顺序**：`MIC1, MIC3, MIC2, MIC4`（小智源码注释 + datasheet Fig 2e）。
32bit stereo 容器是 MSB 左对齐：**高 16 位 = slot0，低 16 位 = slot1**——
逐字节拆的时候别搞反，反了会看到"麦静音、悬空脚有信号"。

### 4.7 全双工（`audio_duplex` C 模块）

**为什么必须 C**：`machine.I2S` 按 id 存单例，同 id 建第二个实例会 deinit 第一个。
小智是同一 I2S channel 一次 `i2s_new_channel()` 拿 tx+rx 两个 handle，
TX 配 std（ES8311）、RX 配 TDM 4 slot（ES7210）——MicroPython 的 Python API 做不到。

```python
import audio_duplex as duplex
import audio
from audio.es8311 import ES8311
from audio.es7210 import ES7210, split_tdm32

duplex.init(rate=24000, mclk_gpio=13, bclk_gpio=12, ws_gpio=10,
            dout_gpio=9, din_gpio=11, mclk_multiple=512)
dac = ES8311(i2c, pa_pin=53).init()           # 默认 512 倍系数
adc = ES7210(i2c).init()

duplex.write(audio.tone(500, 100))            # 播放（16bit PCM，模块内部转 32bit）
n = duplex.readinto(buf)                      # 同时录音，每帧 8 字节
chans = split_tdm32(buf[:n])                  # [mic1, mic3_ref, mic2, mic4]

duplex.deinit()
```

设备上一键验证：`import audioduplex_test; audioduplex_test.run(3)`。

**时钟匹配的坑（重要）**：小智用 TX=std / RX=TDM，`bclk_div=8`。
但 IDF 5.5.2 明确 `bclk_div` **只对 slave 生效**——master 下 TDM 按 4slot
自己算 BCLK，与 std TX 不一致，实测 `readinto()` 永久阻塞。
本模块改为 **TX/RX 都用 std 32bit stereo**：64 bit/frame 与 ES7210 的
4slot×16bit TDM 物理等价，BCLK 两边自然一致。TX 的 `write()` 把传入的
16bit PCM 左移 16 位转成 32bit，ES8311 Philips 取高 16 位还原样本。

### 4.8 AEC 回声消除（`aec` C 模块 + esp-sr 2.4.7）

**不需要 model 分区、不需要唤醒词。** esp-sr 提供独立的纯 AEC API
（`esp_aec.h`），只用它就够。

```python
import aec
h = aec.create(mode=aec.FD_LOW_COST, nlp=aec.NLP_VERYAGGR, filter=4)
frame = h.chunksize()                    # 512 samples @16kHz
out = h.process(mic_bytes, ref_bytes)    # 消回声后的 int16 PCM
h.destroy()
```

- mic = MIC1（真实麦，拾到喇叭回声），ref = MIC3（AEC 回采，接 ES8311 OUT）
- AEC 固定 **16kHz**，双工 I2S 的 24kHz 数据要先降采样
- 实机结果：mic peak 6721 / ref 3862 / **out 1182**（压到 17.6%）

一键验证：`import aectest; aectest.run(10)`

**构建依赖**（CI 已配好）：
- `ports/esp32/main/idf_component.yml` 加 `espressif/esp-sr: "==2.4.7"`
- `esp32_common.cmake` 的 REQUIRES 加 `espressif__esp-sr`
- 板级 sdkconfig 设 `CONFIG_ESP32P4_SELECTS_REV_LESS_V3=y`（rev1.0 选对预编译库）
- 组件管理器自动拉 esp-dl / dl_fft / cjson；无 model 分区只打警告，不影响纯 AEC

**测试脚本关键点**：
- `duplex.write()` 是阻塞的，tone 用 10ms（100ms 会占满循环，录音只采到 2.7%）
- MicroPython `array` 不支持 `del arr[:n]`，用切片重组
- 重采样用整数抽取（3 取 2），浮点插值太慢

---

## 5. 踩过的坑（全部实机验证过，务必先读）

| 现象 | 根因 | 对策 |
|---|---|---|
| 屏初始化成功但全黑 | **背光是低电平有效**（BSP 用 LEDC `output_invert=1`） | `backlight` 内部已按反相处理，勿按"高电平亮"改 |
| C 代码编译报 ROM 压缩失败 | 字符串字面量含非 ASCII | **注释可中文，字符串必须纯 ASCII** |
| 连续 `draw_bitmap` 第 2 次起失败 `0x103` | DPI 驱动开了 `use_dma2d`，每次拷贝前零超时拿信号量 | 已封装 `dsi_draw_bitmap_sync()`（1ms 重试，上限 200ms） |
| `MP_QSTR_xxx undeclared` | qstr 提取器的预处理**不带** CMake INTERFACE 注入的宏，`#ifdef` 里的 `MP_QSTR_*` 收集不到 | 所有 `MP_QSTR_*` 必须出现在无条件编译的源码里 |
| LVGL 绑定编译报 `mp_obj_int_to_bytes_impl` 未声明 | MicroPython 1.29 删了该函数，替代品参数顺序不同 | CI 里 patch `gen_mpy.py` 生成模板（`lv_mp.c` 会被编译两次，源文件级属性覆盖不全） |
| `bytearray * int` 报 TypeError | **MicroPython 不支持**（CPython 支持） | 用 `bytes * int`；host 侧测试发现不了这类差异 |
| I2C 扫到 `0x5D`，驱动却在 `0x14` 失败 | 触摸驱动被创建两次，第二次复位改了地址 | 用 `indev.get_touch()` 复用 |
| 运行中触摸抛 `ENODEV` 打断主循环 | 地址漂移 + 异常穿透进 LVGL 的 C 侧 | 驱动层 `_recover()` 重探地址；回调层兜住异常 |
| `esptool image-info` 报 `Flash mode: DIO` | **正常现象**：IDF 让 esptool 用 DIO 烧 bootloader，bootloader 自己升 quad | 判断 flash 频率看最终 `sdkconfig` 的 `CONFIG_ESPTOOLPY_FLASHFREQ` |
| 80 MHz flash 配不上 | `FLASHFREQ_80M` 带 `depends on !ESP32P4_REV_MIN_0`，PRE_REV3 变体设了 `REV_MIN_0=y` | `sdkconfig.board` 里抬到 `REV_MIN_1`（本板 rev1.0） |
| `USER_C_MODULES="a;b"` 构建崩 | Makefile 里 `-DUSER_C_MODULES=${...}` 未加引号，分号被 shell 当命令分隔符 | 只传 `cmodules/` 一个目录，由入口 cmake 汇总 |
| `active(True)` 后立刻 `scan()` 返回 0 个 AP | hosted 链路尚未建好 | 等 1–2 秒再扫（`net.scan()` 已内置） |
| 开机第 4 秒 WiFi 状态是 `STAT_IDLE` | C6 从断电到可用要十几秒（自身启动 + 建链 + WPA 握手） | 用 `net.wait_connected()`，不要在开机瞬间判断 |
| I2S 时钟全对（MCLK 12M / BCLK 768k / LRCK 24k）但完全无声 | **DAC32 写成了 0x00，即 -95.5 dB 静音**；误以为 0x00 是 0 dB | 0 dB 应写 **0xBF**；`init()` 已显式设置，勿用旧注释推断 |
| mute 有"哒"声但播放无声 | 直流跳变绕过音量控制，证明 I2C / PA / 模拟侧均正常 | 故障域收敛到 codec 寄存器配置，不要再去查 I2S 波形 |
| `I2S(...)` 建第二个实例把第一个干掉 | MicroPython 按 i2s_id 存单例 | 收发分时用；同时播放+录音必须另走 C 模块 |
| 录音四路拆出来「麦静音、悬空脚有信号」 | 32bit 容器 MSB 左对齐，高 16 位才是 slot0 | `split_tdm32()` 用 `w >> 16` 取偶数 slot |
| `machine.I2S` 没有 `read()` / `array.frombytes()` | MicroPython 只有 `readinto(buf)`；`array` 无 `frombytes` | 预分配 `bytearray`，用 `struct.unpack_from` 拆包 |
| 默认 stereo 录音拿不到 MIC3 回采 | REG12=00 时 ADC34 走 SDOUT2，本板没接 | 设 REG12=0x02（TDM I2S），四路都从 SDOUT1 出 |
| 播放+录音无法同时开 | `machine.I2S` 同 id 单例 | 用 `audio_duplex` C 模块建双 handle |
| 双工 `readinto()` 永久阻塞 | master 模式下 TDM 的 `bclk_div` 不生效，RX BCLK 与 std TX 冲突 | TX/RX 都改 std 32bit stereo（64bit/frame 等价 4slot TDM） |
| C 模块报 `unknown type name 'STATIC'` | `STATIC` 是 MicroPython 内部宏，USER_C_MODULES 构建环境没定义 | 自研模块一律用 `static`（照 dsi_panel） |
| `i2s_channel_del` 报未定义 | IDF 5.x 的 API 名是 `i2s_del_channel` | std/tdm 两种 mode 都用 `i2s_del_channel` |
| esp-sr 组件报 `unknown name` | 组件清单写在项目根被忽略，实际在 `ports/esp32/main/idf_component.yml` | 在该文件的 `dependencies:` 下追加 `espressif/esp-sr: "==2.4.7"` |
| 自定义对象类型报 `no member named 'locals_dict'` | MicroPython 1.29 改用 slot 索引布局 | 用 `MP_DEFINE_CONST_OBJ_TYPE(...)` 宏，不要手写结构体 |
| 自研 C 模块报 `unknown type name 'STATIC'` | `STATIC` 是 MP 内部宏，USER_C_MODULES 环境没定义 | 一律用 `static` |
| `print(lv_obj)` / `dir(lv_obj)` 直接 panic | LVGL 绑定在 MP 1.29 上的成员/打印槽缺陷，访问的是坏 qstr（MTVAL `0x0001xxxx`） | **不要打印、不要 `dir()` 任何 lv 对象**；只按已知 API 名调用（`set_pos/set_size/set_style_*`） |
| 圆屏上四角标定点点不到 | 800×800 是**圆形可视区**，四角不在屏内 | 标定点放在半径 ≤350 内（上/右/下/左+中心） |

---

## 6. 已知缺口（后续要实现）

### 6.1 电源管理（用户要求写进文档，暂不排期）

当前只做了**读取电源键电平**（`main.check_power_key()`）。真正的电源控制缺失：

| 项 | 引脚 | 说明 |
|---|---|---|
| 自锁 | CTRL = **GPIO46** | 拉高保持供电；松开按键后必须尽快拉高，否则整板掉电 |
| 电源键 | KEY = **GPIO49**，低有效 | 用于长按关机 |
| 关机 | — | 先 `backlight(0)`、可选保存状态，再拉低 GPIO46 断电 |

参考实现：`referCode/main/main.c` 的 `power_control_init()` /
`power_enable_self_hold()` / `power_shutdown()`。

> 这部分用 Python 就能做（`machine.Pin`），不需要 C 模块。

### 6.2 音频

| 项 | 状态 | 说明 |
|---|---|---|
| ES8311 播放 | ✅ 已完成 | 纯 Python 寄存器序列（不是早先设想的 C 模块），500 Hz 正弦实机通过。好处是改参数不用重编固件；代价是 PCM 搬移经过 Python 层，大 buffer 流式播放时 CPU 占用待测 |
| ES7210 录音 | ✅ 已完成 | 对齐小智四麦 TDM 配置，32bit stereo 收 TDM，四路拆分实机通过（见 §4.6） |
| 音频数据通路 | 播放已定 | `tone()` 一次性生成 bytes 喂 `i2s.write()`；长音频的流式喂法待定 |
| **全双工 I2S** | ✅ 已完成（C 模块） | `audio_duplex`：同一 channel 建 tx(std)+rx(tdm4) 双 handle，绕开 `machine.I2S` 单例。见 §4.7 |
| AEC 回声消除（esp-sr 纯 AEC） | ✅ 实机（回声压到 17.6%） | `aec` C 模块（见 §4.8）；不需要 model 分区 / 唤醒词 |
| 唤醒词 / 完整 AFE | 不做 | 用户明确只要 AEC |

### 6.3 其他

| 项 | 说明 |
|---|---|
| 触摸坐标标定 | ✅ 已完成：五点仿射，残差 3.9 px / 复验 10.8 px，见 §4.3 |
| 换屏能力 | 把 197 条 init 表从 C 抽到 Python，C 层只提供"发任意 DCS 序列"。**光搬时序换不了屏，init 序列才是关键** |
| 帧率基线 | ✅ 已测：全屏 26.95 ms/帧（37 fps），300×300 局部 5.86 ms，见 §6.5 |
| 长稳测试 | 关注 `gc.mem_free()` 与 LVGL 内存是否随 flush 重试、indev 轮询而缓慢下降 |

### 6.4 剩余工作清单

按优先级排列。**平台已可用，下面是增强项，不是阻塞项。**

#### P0 — 平台收尾

| # | 任务 | 状态 | 验收标准 |
|---|---|---|---|
| 1 | 本指导书定稿 | ✅ 本次完成 | 能力表、用法、踩坑、清单与实机一致 |
| 2 | 音频修复归档 | ✅ 本次完成 | `es8311.py` 音量换算修正；设备 `main.py` 已恢复自检入口 |
| 3 | 源码入库 | 待做 | 提交音量修复 + 文档更新，push 到 `GitHubJackLiu/esp32p4-micropython` |

#### P1 — 能力补全

| # | 任务 | 状态 | 验收标准 | 备注 |
|---|---|---|---|---|
| 4 | ES7210 录音驱动 | ✅ 本次完成 | 四路 TDM 拆分实机通过，`audiorec.run()` 可复验 | 对齐小智配置；与播放**分时**用（同 id 单例） |
| 5 | AEC 回声消除 | ✅ 本次完成 | echo 压制到 17.6%，`aectest.run()` 可复验 | `audio_duplex` + `aec` 两模块；见 §4.7/§4.8 |
| 5b | 唤醒词 / 完整 AFE | 不做 | — | 用户只要 AEC |
| 6 | 触摸坐标标定 | ✅ 已完成 | 5 点残差 3.9 px，3 点复验 10.8 px | `touchcal.run()` 可复标；系数在 `/touch_calib.json` |
| 7 | 音频播放并入自检 | 可选 | `main.py` 加 `check_audio()`，开机自检可听 250ms 正弦 | 现在自检流程**不含音频**，靠 `import audioloop` 单独测 |

#### P2 — 质量与优化（有具体项目需求时再做）

| # | 任务 | 验收标准 |
|---|---|---|
| 8 | 帧率基线 | ✅ 已测（见 §6.5）：全屏 37 fps，局部 171 fps；瓶颈是 flush 带宽不是渲染 |
| 9 | 长稳测试 | 连续运行 24h，`gc.mem_free()` 无明显下降，无 LVGL 崩溃 |
| 10 | 换屏能力 | 197 条 init 表从 C 抽到 Python，C 层只留「发任意 DCS 序列」 |
| 11 | 音频流式播放 | 长音频不一次性占用大 buffer，CPU 占用可接受 |

#### 明确不做（用户已定）

| 项 | 决定 |
|---|---|
| RS485、TF 卡 | 平台层不实现，需要时按 `board_config` 引脚自行接 |
| UI / 界面重写 | 不做，只提供 LVGL 画布 |
| frozen 模块、deploy 增量、CI Release | 不做；平台阶段要的是「改完就 deploy」 |
| ccache | ✅ 已保留，C 模块迭代必需 |
| 电源自锁 / 长按关机 | 只写文档约定（§6.1），不排期 |

---

### 6.5 性能与容量基线（实测 2026-11-30）

工具：`src/bench.py`，`main.py` 的 `MODE` 切到 `fps` / `mem` / `stress` 即可跑。

| 场景 | 耗时 | 折算 |
|---|---|---|
| 全屏纯色刷新（800×800，1.28 MB） | 26.95 ms/帧 | **37 fps**，47.5 MB/s |
| 300×300 方块移动（局部刷新） | 5.86 ms/帧 | 171 fps |
| 文字移动（含字形渲染） | 1.02 ms/帧 | — |
| 控件内存 | 约 1.35 KB/个（button+label） | 600 个未崩，峰值 540 KB |

**结论与用法约束**：

- 瓶颈在 **flush 带宽**（80 行缓冲 × 10 块同步刷），不是渲染。全屏动画上限约 37 fps；
  界面设计尽量局部刷新（移动小控件、局部 `invalidate_area`），能拿到 100 fps 以上。
- LVGL 内存走 **MicroPython 堆**（`lv_conf.h` 的 `LV_USE_STDLIB_MICROPYTHON`），
  不是 64 KB 内置池。`LV_MEM_SIZE` 与本板无关，**不要往那方向调**。
- 堆 31 MB，控件数量不是瓶颈；**崩溃与控件数量无关**（600 个实测通过）。
  真正的崩溃源是 `print/dir` lv 对象，见 §5。
- 全屏动画若有 60 fps 硬需求，下一档手段是双缓冲 / DMA 分块异步 flush（P2，未做）。

---

## 7. 常用命令速查

```bash
# 云端编译（Actions → build-firmware → Run workflow）
#   参数：mp_ref=v1.29.0  board=ESP32_P4_WS34  variant=PRE_REV3_C6_WIFI  with_lvgl=yes

# 本地烧录（产物从 Actions artifact 下载）
python tools/flash.py --flash --port COM3 --firmware firmware.bin

# 只读芯片信息
python tools/flash.py --info --port COM3

# 列串口（自动排除虚拟串口）
python tools/flash.py --list

# 部署应用（同步 src/ 到设备）
python tools/deploy.py --port COM3             # 同步后复位
python tools/deploy.py --port COM3 --no-reset  # 不动设备状态

# 进 REPL
mpremote connect COM3 repl
```

---

## 8. 需要时再补的内容

- ES7210 寄存器序列与调音参数（ES8311 播放侧已固化，见 §4.5）
- 各外设的功耗实测（电池供电项目需要）
- 触摸标定后的系数表
