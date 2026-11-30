# ESP32-P4 MicroPython 平台

**定位：这是一个「平台」，为后续项目提供已验证的硬件能力层 + 构建/烧录/部署流水线，
不包含具体业务逻辑。** 新项目从这里起步，只写业务。

起点是把 `referCode`（雨量计校准器，ESP-IDF/C）剥离业务、保留硬件驱动，重写为 MicroPython。
开发全部在 Python 环境完成，固件编译走 GitHub Actions 云编译，本地只负责烧录和部署。

板卡：**Waveshare ESP32-P4-WIFI6-Touch-LCD（3.4″ 800×800，JD9365）**，芯片 rev 1.0，32 MB Flash。

> 📖 **写应用先读 [`docs/DEVGUIDE.md`](docs/DEVGUIDE.md)**（Python 层开发参考：
> 显示/LVGL、触摸与标定、音频与 AEC、WiFi、电源引脚、测试工具）。
> 本文档偏记录「为什么这样做」，指导书偏「怎么用」。

## 现状

| 项 | 状态 |
|---|---|
| 主机工具链 | ✅ esptool 5.7.0 + mpremote 1.29.0（项目内 `.venv`） |
| 云编译 | ✅ 可产出固件（特殊要求：**不能用 `espressif/idf` 容器**，见下文） |
| 固件产物 | ✅ 2.65 MB / app 分区 4 MB（剩余 37%），LVGL 9.3.0 已编入 |
| 自定义板级 | ✅ `ESP32_P4_WS34`：32 MB flash、4 MB app、**QIO 80 MHz** |
| 显示屏 | ✅ JD9365 800×800 已点亮，四色正确（C 模块 `dsi_panel`） |
| 触摸 | ✅ GT9271 驱动 + LVGL indev，实机可交互 |
| LVGL | ✅ 9.3.0，flush 直连 DPI 面板，实机渲染正常 |
| WiFi | ✅ C6 hosted 链路，DNS + HTTP 实测通 |
| 硬件清单 / 移植评估 | ✅ `docs/HARDWARE.md` / `docs/PORTING.md` |

## 快速开始

```bash
# 1. 激活环境（Windows）
.venv\Scripts\activate

# 2. 插板子，确认串口（并读芯片修订）
python tools/flash.py --list
python tools/flash.py --info

# 3. 首次烧录：下载固件 → 擦除 → 写 0x2000
python tools/flash.py --flash

# 4. 部署应用并进 REPL
python tools/deploy.py --repl
```

刷完后 `main.py` 会自检：打印板级配置、扫 I2C 总线、跑心跳。

## 目录结构

```
referCode/            原 ESP-IDF 工程（只读参考，勿改）
config/board.json     板级配置唯一来源（变体、偏移、串口）
src/main.py           应用入口（板级自检）
src/board_config.py   引脚定义（已按真实硬件填好）
src/lib/              自研模块，后续可冻结进固件
tools/flash.py        烧录（固件下载、串口自动选择、芯片信息）
tools/deploy.py       mpremote 同步 + 复位 + REPL
docs/HARDWARE.md      硬件资源清单
docs/PORTING.md       移植可行性评估与分阶段路线
.github/workflows/    ci.yml（应用校验）、firmware.yml（自编译固件）
```

## 三个硬约束

1. **烧录偏移 `0x2000`** —— P4 的 bootloader 在 0x2000，不是 0x1000。
2. **必须用 `PRE_REV3_C6_WIFI`** —— 本板芯片 rev 1.x（`CONFIG_ESP32P4_REV_MIN_1=y`），默认 `C6_WIFI` 要求 rev 3.0+，烧错静默不启动。
3. **P4 没有 WiFi/BT 射频** —— 靠外挂 ESP32-C6，Python 侧走标准 `network.WLAN`。

## 移植的两个关键结论

- **除屏幕外都能落地**：GPIO/I2C/UART/PWM/SD/ADC 直接可用；GT911/ES8311/ES7210/RTC/充电 IC 用纯 Python 写寄存器驱动。
- **MIPI-DSI 屏是真风险**：官方 MicroPython 不暴露 `esp_lcd`/DSI，且社区现成方案都针对别的屏（ST7701 800×480、DFRobot 5″）。JD9365 800×800 需要自写 C 模块，详见 `docs/PORTING.md` 阶段 3。

## 显示模块 dsi_panel（C 模块）

`cmodules/dsi_panel/` 是 MicroPython 的 USER_C_MODULES，负责点亮 JD9365。
CI 编译时自动带上（`firmware.yml` 里通过 `USER_C_MODULES` 传入）。

```python
import dsi_panel
dsi_panel.info()            # {'width':800,'height':800,'driver':'JD9365','init_cmds':197,'brightness':60,...}
dsi_panel.init()            # LDO3 → DSI bus → DBI io → JD9365 panel → reset → 197 条命令
dsi_panel.backlight(60)     # PWM 调光 0..100；backlight(True/False) 也兼容
dsi_panel.fill(0xF800)      # RGB565 全屏填充（缓冲复用，不再每次 malloc）
dsi_panel.blit(0, 0, 40, 40, bytes(3200))   # 贴一块 RGB565 到指定区域
dsi_panel.deinit()
```

`blit` 接受 `bytes` / `bytearray` / `memoryview`，长度须 ≥ `w*h*2`，小端字节序。
越界或长度不足会抛 `ValueError`。**LVGL 的 flush 回调就是调它。**

**三个必须知道的坑：**

1. **背光低电平有效** —— BSP 的 LEDC 配了 `flags.output_invert = 1`，
   `duty=0` 时引脚输出高电平（灭）。按「高电平亮」写会得到「初始化成功但全黑」。
2. **C 代码里的字符串必须纯 ASCII** —— MicroPython 的 ROM text compression
   遇到中文会直接编译失败。注释可以用中文，字符串不行。
3. **draw_bitmap 是异步的，连续调用必须重试** —— 面板开了 `use_dma2d`，
   驱动内部用零超时信号量等待上一帧，未完成即返回 `ESP_ERR_INVALID_STATE(0x103)`。
   已封装 `draw_bitmap_sync()`（等 1ms 重试，上限 200ms）。自己写 C 代码直接调
   `esp_lcd_panel_draw_bitmap` 会踩这个坑。

**背光 PWM**：LEDC 10bit @5kHz，通道 7 / timer 3。取高位通道是因为
MicroPython 的 `machine.PWM` 从通道 0 开始分配，这样可避免抢占
（同时用满 8 路 PWM 才会冲突）。

**依赖注入**：MicroPython 的 `main` 组件 `REQUIRES` 里没有 `esp_lcd`，
CI 通过 sed 修改 `ports/esp32/esp32_common.cmake` 注入。
`esp_ldo_regulator.h` 属于 `esp_hw_support`，无需另加。

## 显示层 display / LVGL

应用层只碰 `src/lib/display.py`，不直接调 `dsi_panel` 或 `lvgl`：

```python
import display
info = display.init(buf_lines=80, backlight=60)   # 面板 + LVGL + display
display.show_text("LVGL READY")                   # 纯色屏 + 居中文字
display.tick()                                    # 主循环里每轮调（或 display.run()）
display.screen()                                  # 当前活动屏幕，往上加控件
display.brightness(40)                            # 背光 0..100
```

分工（见 `docs/ADR-001-display-architecture.md`）：

| 层 | 位置 | 说明 |
|---|---|---|
| 面板时序 / 197 条 init / flush | `cmodules/dsi_panel`（C） | 带宽 1.28 MB/帧，Python 做不了 |
| LVGL 核心与渲染 | 编入固件（C） | 版本钉死，不可运行时换 |
| 触摸 → LVGL 输入 | `src/lib/indev.py`（Python） | I2C 轮询，无需 C |
| 界面 / 事件 / 动画 | Python | `display.py` 之上随写随生效 |

### 触摸输入 indev

`display.init(touch=True)` 会自动创建触摸驱动并接入 LVGL。也可以手动：

```python
import indev
indev.attach_touch()     # 自动按 board_config 建 GT9271 并绑定
indev.get_touch()        # 取已有实例（**上层必须复用它，不要另建**）
indev.stats()            # {'reads','presses','errors','last','touch':{'addr','errors','addr_flips'}}
```

> ⚠️ **不要重复创建触摸驱动**。GT9271 每次构造函数都会复位芯片，而地址由复位
> 瞬间的 INT 电平决定（本板 INT 悬空），重复构造会把地址在 `0x5D` / `0x14`
> 之间改掉，表现为「I2C 扫描到一个地址，驱动却在另一个地址读写」。
> 实测启动日志里出现过这个问题，现已由 `indev.get_touch()` + `main.check_touch()`
> 复用同一实例解决。

驱动侧还做了运行期自恢复：`read()` 全路径捕获 `OSError`，节流 500 ms 重探两个
候选地址并自动切换；`_read_cb` 再兜一层，**绝不让异常穿透到 LVGL 的 C 侧**
（否则会直接打断主循环）。

### 自定义板级 ESP32_P4_WS34

`boards/ESP32_P4_WS34/` 复用官方 P4 公共配置，只改了三件事：

| 配置 | 值 | 为什么 |
|---|---|---|
| `CONFIG_ESPTOOLPY_FLASHSIZE_32MB` | 32 MB | 板载 32 MB，官方通用板按 16 MB |
| `partitions-32MiB.csv` | app **4 MB** | 编入 LVGL 后固件 2.65 MB，官方表只给 2032 KB 会溢出 |
| Flash 模式/频率 | QIO / **80 MHz ✓** | 原工程实测值；需 `REV_MIN_1` 才解锁（见下） |

**Flash 80 MHz 的关键**：IDF 的 `ESPTOOLPY_FLASHFREQ_80M` 带
`depends on !ESP32P4_REV_MIN_0`，而 `PRE_REV3` 变体为兼容 0.x 芯片设了
`REV_MIN_0=y`，于是 80M 选项不可见、被压到 40M。本板实测 revision v1.0，
`sdkconfig.board` 里抬到 `REV_MIN_1` 即解锁。代价是不再支持 0.x 芯片。

> `esptool image-info` 报 `Flash mode: DIO` 是正常的 —— IDF 让 esptool 用 DIO
> 烧 bootloader，bootloader 自己升级到 quad。判断成败要看最终 `sdkconfig` 的
> `CONFIG_ESPTOOLPY_FLASHFREQ`，或 ROM 日志分频（`div:2` → `div:1`）。

分区表文件放在仓库 `partitions/`，由 CI 拷到 `ports/esp32/`——因为 IDF 按
**project 目录**解析 `CONFIG_PARTITION_TABLE_CUSTOM_FILENAME`，不是 `boards/`。

### LVGL 的三个坑

1. **绑定与 LVGL 必须钉死配对** —— 绑定按 LVGL 头文件生成 API。
   CI 里校验 LVGL commit 与绑定 `.gitmodules` 一致，不匹配直接中止。
2. **`mp_obj_int_to_bytes_impl` 在 MicroPython 1.29 被删** —— 绑定仍在调用。
   替代品是参数顺序不同的 `mp_obj_int_to_bytes`。修在 `gen/gen_mpy.py` 生成器层，
   因为 `lv_mp.c` 会被编译两次（main 组件 + 项目可执行目标），
   源文件级属性覆盖不全。
3. **qstr 提取器看不到 `#ifdef` 里的 `MP_QSTR_*`** —— 那一遍预处理不带
   CMake INTERFACE 注入的宏，于是 `MP_QSTR_lvgl_init` 之类报 undeclared。
   所有 `MP_QSTR_*` 必须出现在无条件编译的源码里。

## 云编译

`firmware.yml` 手动触发（Actions → **build-firmware** → Run workflow），产物为
`firmware.bin` + `.elf/.map`，在 Actions 页面的 artifact 里下载。

**构建方式**：在 runner 上 `git clone` ESP-IDF v5.5.2 源码 + `./install.sh`，
与 MicroPython 官方 CI（`ports_esp32.yml`）完全一致。

> ⚠️ **不要改回 `espressif/idf` 容器**。实测容器方式在 `make submodules` 阶段稳定失败：
> ```
> CMake Error: Missing required kconfig option after retry.
> WARNING: Kconfig variables used in "if" clauses but not found:
>   ESP_HOSTED_HOST_USB_CDC_ACM_MANIFEST ...
> ```
> 原因是预构建镜像里 `esp_hosted` 的 Kconfig 未被完整加载，kconfiggen 产出残缺 sdkconfig。

缓存了 `esp-idf` 与 `~/.espressif`，首次约 10 分钟，之后 4–6 分钟。

烧 CI 产物：

```bash
python tools/flash.py --flash --firmware <下载解压后的.bin>
```

## 版本锚点

| 组件 | 版本 | 依据 |
|---|---|---|
| MicroPython | v1.29.0 (2026-08-24) | 官方 P4 稳定版，PRE_REV3 系列仅此版 |
| ESP-IDF | 5.5.2 | `ports/esp32/lockfiles/dependencies.lock.esp32p4` |
| esptool | 5.7.0 | P4 建议 ≥5.x |
