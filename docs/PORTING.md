# 移植评估：referCode (ESP-IDF/C) → MicroPython

分析对象：`referCode/`（雨量计校准器工程，ESP-IDF + LVGL）
目标：剥离业务逻辑，保留硬件驱动能力，重写为 MicroPython 应用

> 显示层的架构决策（参数在 Python / 机制在 C / LVGL 在 C）见 **`docs/ADR-001-display-architecture.md`**。

---

## 0. 一句话结论

**除 MIPI-DSI 显示屏外，其余硬件都能在 MicroPython 下落地；屏幕是唯一需要自写 C 模块的部分。**
建议先做"无屏跑通"（阶段 1–2），把显示单独作为阶段 3 攻坚。

---

## 1. 原工程画像

| 项 | 实测值 | 依据 |
|---|---|---|
| 板卡 | Waveshare ESP32-P4-WIFI6-Touch-LCD（3.4″ 800×800） | 组件 `waveshare__esp32_p4_wifi6_touch_lcd_xc` |
| 芯片 | ESP32-P4，**rev 1.x** | `sdkconfig`: `CONFIG_ESP32P4_REV_MIN_1=y` |
| Flash | **32 MB** | `CONFIG_ESPTOOLPY_FLASHSIZE="32MB"` |
| PSRAM | HEX 模式 / 200 MHz | `SPIRAM_MODE_HEX=y`, `SPIRAM_SPEED_200M=y` |
| IDF 版本 | 5.4.0 | `sdkconfig.defaults` 头注释 |
| 分区表 | nvs 0x6000 + phy 0x1000 + factory **8 MB** + spiffs 2 MB | `partitions.csv` |
| 主程序 | `main/main.c` 821 行 + `nvs_save.c` + `LV_MYFONT_20.c`(395 KB 字库) | — |
| 依赖组件 | lvgl 9.2.0、esp_lcd_jd9365、esp_lcd_touch_gt911、esp_codec_dev、esp-audio-player、esp_libhelix-mp3 | `dependencies.lock` |
| WiFi | **原工程未启用**（sdkconfig 无 `ESP_HOSTED` 项） | `grep` 空结果 |

> **重要**：原工程没用 WiFi。板上 C6 存在但未配置，MicroPython 侧选 `PRE_REV3_C6_WIFI` 变体即可获得该能力，属于"白捡"。

---

## 2. 硬件驱动盘点与迁移路径

评级：🟢 直接可用 / 🟡 需写纯 Python 驱动 / 🔴 需 C 模块或自编译固件

| # | 外设 | 引脚 / 参数 | 原实现 (ESP-IDF) | MicroPython 方案 | 评级 | 工作量 |
|---|---|---|---|---|---|---|
| 1 | **MIPI-DSI 屏** JD9365 | 2-lane@1500Mbps，DPI 80MHz，RGB565，RST=27，BL=26，LDO3=2500mV | `esp_lcd_new_panel_jd9365` | ✅ 已用 `dsi_panel` C 模块打通，四色正确 | 🟢 | 已完成 |
| 2 | 触摸 GT911 | I2C 0x5D/0x14，RST=23，INT=NC（只能轮询） | `esp_lcd_touch_gt911` | 纯 Python I2C 驱动（读 0x814E 状态+坐标） | 🟡 | 中低 |
| 3 | 背光调光 | GPIO26 PWM | LEDC | `machine.PWM` | 🟢 | 极低 |
| 4 | 音频输出 ES8311 | I2S: MCLK13/BCLK12/LRCK10/DOUT9，PA=53 | `esp_codec_dev` | `machine.I2S` + ES8311 寄存器驱动（I2C 0x18） | 🟡 | 中 |
| 5 | 麦克风 ES7210 | I2S DIN=11，I2C 0x40 | `esp_codec_dev` | 同上，I2S RX + 寄存器配置 | 🟡 | 中 |
| 6 | TF 卡 | SDMMC slot 0: CLK43/CMD44/D0-3=39-42，电源开关 45 | `esp_vfs_fat_sdmmc_mount` | `machine.SDCard(slot=0, freq=40M)`；**必须用 128B 对齐缓冲**，见 `lib/sdcard.py` / DEVGUIDE §9.6 | 🟢 | 低 |
| 7 | RTC BQ32002 | I2C（地址待扫） | 自写 C 驱动 | 纯 Python I2C（BCD 时间寄存器） | 🟡 | 低 |
| 8 | 充电管理 IP2369 | I2C（地址待扫） | 自写 C 驱动 | 纯 Python I2C | 🟡 | 低 |
| 9 | 电源自锁 | CTRL=46（拉高自锁） | GPIO | `machine.Pin` | 🟢 | 极低 |
| 10 | 电源键 | KEY=49，上拉低有效 | GPIO + 任务 | `machine.Pin` + 轮询/中断 | 🟢 | 低 |
| 11 | RS485 | UART TX=5 / RX=4，硬件半双工 | `uart_set_mode(RS485_HALF_DUPLEX)` | `machine.UART`（P4 半双工需确认，否则软件控 DE） | 🟡 | 低 |
| 12 | WiFi 6 (C6) | SDIO + esp_hosted | **未启用** | `network.WLAN(network.STA_IF)`（固件自带） | 🟢 | 低 |
| 13 | ADC | — | `adc_cali` | `machine.ADC` | 🟢 | 极低 |
| 14 | LVGL 界面 | — | lvgl 9.2.0 C 版 | `lvgl` 绑定（需与 #1 一起解决） | 🔴 | 高（依赖 #1） |

**统计：🟢 6 项 / 🟡 6 项 / 🔴 2 项。** 绿色部分当天可用，黄色部分是纯 Python 工程量，红色只有屏。

---

## 3. 业务功能剥离清单

| 模块 | 原实现位置 | 处理方式 |
|---|---|---|
| 雨量计校准算法 | `main.c` 内联 | ❌ 丢弃，Python 侧按需重写 |
| RS485 协议收发/解析 | `echo_task()` ~300 行 | ❌ 丢弃业务语义，只保留 UART 通道能力 |
| 定时自动上报 | `auto_send_timer_callback()` | ❌ 丢弃（FreeRTOS 定时器 → 需要时用 `machine.Timer`） |
| 参数配置 | `config_init/config_load()` | ❌ 丢弃 NVS 方案，改 JSON 文件 |
| 参数持久化 | `nvs_save.c` | ❌ 丢弃 |
| SPIFFS 文件系统 | `spiffs_init()` | 🔄 换设备内置 FAT 文件系统 |
| LVGL 圆形界面 | `ui-circle/` + `loadCircleScreen()` | ❌ 丢弃，Python 侧重画 |
| 字库 | `LV_MYFONT_20.c`（395 KB） | ❌ 丢弃，Python 侧用点阵字库/图片 |
| 电源管理 | `power_control_init()` 等 | ✅ 保留，Python 重写 |
| 显示初始化序列 | BSP `lcd_init_cmds[]` | ✅ **保留**（JD9365 初始化命令表是移植关键资产） |

> `lcd_init_cmds[]` 在 `waveshare__esp32_p4_wifi6_touch_lcd_xc.c` 第 39 行起，是 JD9365 点亮的核心，移植时直接搬。

---

## 4. 三个决定性结论

**① 固件变体必须是 `PRE_REV3_C6_WIFI`**
`sdkconfig` 里 `CONFIG_ESP32P4_REV_MIN_1=y` —— 芯片是 rev 1.x。用默认 `C6_WIFI`（要求 rev 3.0+）烧上去会静默不启动。已改好 `config/board.json` 并验证下载。

**② 32 MB Flash 与 PSRAM 已被官方固件自动用满（实测修正）**

早前判断"官方固件按 16 MB 编、会浪费一半空间"是**错的**。烧录后实测
`PRE_REV3_C6_WIFI` v1.29.0：

| 项 | 实测值 | 命令 |
|---|---|---|
| 文件系统 | **30.00 MB** | `os.statvfs("/")` |
| PSRAM 堆 | **31.56 MB** | `gc.mem_free()` |

官方 P4 port 会动态识别 flash 容量，按剩余空间建 vfs，无需改分区表。
**所以自编译的核心理由不是榨空间，而是带 LVGL 与显示驱动**（官方固件里没有）。

**③ 显示屏是唯一真风险，且没有现成答案**
- 官方 MicroPython v1.29 **不暴露** `esp_lcd` / MIPI-DSI
- 社区已知成果都针对**别的屏**：MicroPythonOS PR#308 支持的是 4.3″ ST7701（800×480），Vincent1 的驱动是 5″ 800×480
- 你的屏是 **JD9365 800×800**，需要把 `esp_lcd_jd9365` 的初始化表 + DPI 时序包成 MicroPython C 模块
- 没有任何公开方案能直接烧了就用

---

## 5. 分阶段路线

| 阶段 | 内容 | 出口标准 | 风险 |
|---|---|---|---|
| **1** | 烧 `PRE_REV3_C6_WIFI` 官方固件，验 REPL + GPIO + I2C 扫描 + 电源自锁 | 串口能看到板子，`i2c.scan()` 出 4 个器件 | 低 |
| **2** | SD 卡 + RS485 UART + ES8311 放音 + GT911 触摸 | 各外设独立 demo 跑通 | 中低 |
| **3a** | `dsi_panel` 专用版：照搬 BSP 的 JD9365 驱动 + DPI 时序进 C 模块 | ✅ **已完成**（2026-11-28）：init 全流程通过，红/绿/蓝/白四色均正确，RGB 顺序无误 | ~~高~~ 已验证 |
| **3a+** | 背光 PWM 调光 | ✅ **已完成**：`backlight(0..100)`，LEDC 10bit@5kHz ch7/timer3 | ~~低~~ 已验证 |
| **3b** | 抽 init 表到 Python，升级为通用面板描述 | 换 dict 能点亮第二块屏 | 中 |
| **4a** | LVGL 绑定编入固件（`USER_C_MODULES`） | ✅ **已完成**（2026-11-28）：`import lvgl` 可用，版本与绑定钉死 | ~~中~~ 已验证 |
| **4b** | LVGL display + flush 接 DPI 面板（C 侧） | ✅ **已完成**：`dsi_panel.lvgl_init()`，label 正确渲染 | ~~中~~ 已验证 |
| **4c** | 界面重写（替代原 `ui-circle`） | 交互界面可用 | 中 |
| **5a** | 自定义板级 + 32 MB flash + 4 MB app 分区 | ✅ **已完成**：`boards/ESP32_P4_WS34` | ~~中~~ 已验证 |
| **5b** | frozen 模块（把 `src/lib` 编进固件） | 省 RAM、加快导入 | 中 |

阶段 1–2 不依赖任何 C 代码，可以立刻开始。阶段 3 才是真正烧时间的地方。

**Flash 80 MHz 已解锁**（2026-11-28 实测生效）。根因不在 flash 配置，而在**芯片修订下限**：
IDF 的 `components/spi_flash/esp32p4/Kconfig.flash_freq` 里
`ESPTOOLPY_FLASHFREQ_80M` 带 `depends on !ESP32P4_REV_MIN_0`，
而上游 `PRE_REV3` 变体为兼容 0.x 芯片设了 `REV_MIN_0=y`，于是 80M 选项根本不可见、
被强压到 40M。本板实测 revision **v1.0**，`sdkconfig.board` 里抬到 `REV_MIN_1` 即解锁，
与原工程 `referCode` 的配置一致（其 `CONFIG_ESPTOOLPY_FLASHFREQ="80m"`）。

> `image_info` 报 `Flash mode: DIO` 是**正常现象**，不是配置问题：IDF 让 esptool
> 以 DIO 烧 bootloader，bootloader 启动后自行升级到 quad 模式
> （`Kconfig.projbuild` 里 `default "dio" if ESPTOOLPY_FLASHMODE_QIO`）。
> 这个字段不能用来判断 QIO 是否生效。权威依据是最终 `sdkconfig` 的
> `CONFIG_ESPTOOLPY_FLASHFREQ`，以及 ROM 日志的分频值（`clock div:2` → `div:1`）。

---

## 6. 待确认项

- [x] `bq32002` 地址 = **0x68**，`ip2369` 地址 = **0x75**（源码 `myiic.h`/`myiic.c` 确认）
- [x] 二者**不在板载 8/7 总线上**，走独立辅助总线 **SCL=30 / SDA=31 / 100kHz**（原工程 `myiic.c`），
      驱动已移植为 `src/lib/rtc/bq32002.py` 与 `src/lib/power/ip2369.py`，本板未装配
- [ ] TF 卡 `ldo=` 通道号（Waveshare 4.3 版是 4，3.4 版待测）
- [ ] RS485 是否有独立 DE 引脚（原工程用 P4 硬件半双工，无 DE）
- [ ] P4 的 `machine.UART` 是否支持 RS485 半双工模式（不支持则软件翻转 DE）
- [x] 板载 LED：**没有**（原工程未使用，I2C 扫描也未见相关 IO 扩展器）
- [x] 板上无 IO 扩展器（BSP 里的 `{0x45,...}` 是 JD9365 内部寄存器，非 I2C 器件）
