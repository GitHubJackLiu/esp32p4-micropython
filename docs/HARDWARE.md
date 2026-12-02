# 硬件资源清单

> 状态：**已从 `referCode` 提取完毕**，引脚均来自微雪 BSP 源码与 `sdkconfig`。
> 对应代码事实源：`src/board_config.py`；移植方案见 `docs/PORTING.md`。

## 1. 板卡标识

| 项 | 值 | 来源 |
|---|---|---|
| 板卡型号 | Waveshare ESP32-P4-WIFI6-Touch-LCD（3.4″ / 800×800） | 组件 `waveshare__esp32_p4_wifi6_touch_lcd_xc` |
| 芯片 | ESP32-P4 | `CONFIG_IDF_TARGET="esp32p4"` |
| **芯片修订** | **1.x** → 必须 `PRE_REV3` 变体 | `CONFIG_ESP32P4_REV_MIN_1=y` |
| Flash | **32 MB** | `CONFIG_ESPTOOLPY_FLASHSIZE="32MB"` |
| PSRAM | HEX 模式 / 200 MHz | `SPIRAM_MODE_HEX=y`、`SPIRAM_SPEED_200M=y` |
| 分区 | nvs 0x9000+0x6000 / phy 0x1000 / factory 8 MB / spiffs 2 MB | `partitions.csv` |
| 无线协处理器 | ESP32-C6（原工程未启用） | sdkconfig 无 `ESP_HOSTED` 项 |

## 2. 固件目标

当前选型：**`ESP32_GENERIC_P4-PRE_REV3_C6_WIFI` v1.29.0**（已下载验证）

| 芯片修订 | 有无 C6 | `variant` |
|---|---|---|
| 3.x（丝印带 X） | 有 | `C6_WIFI` |
| 3.x | 无 | 空 |
| **0.x / 1.x** | **有** | **`PRE_REV3_C6_WIFI` ← 本板** |
| 0.x / 1.x | 无 | `PRE_REV3` |

## 3. 外设引脚映射

| 外设 | 接口 | 引脚 | 关键参数 |
|---|---|---|---|
| 调试串口 | USB-Serial/JTAG | — | REPL 入口 |
| **显示屏** | MIPI-DSI | RST=27，BL=26 | JD9365，800×800，2-lane@1500Mbps，DPI 80MHz，RGB565，LDO3=2500mV |
| DPI 时序 | — | — | hbp20/hpw20/hfp40，vbp12/vpw4/vfp24 |
| **触摸** | I2C | SDA=7，SCL=8，RST=23，INT=NC | GT911，0x5D 或 0x14，只能轮询 |
| 音频输出 | I2S + I2C | MCLK=13，BCLK=12，LRCK=10，DOUT=9，PA=53 | ES8311 @0x18 |
| 麦克风 | I2S + I2C | DIN=11 | ES7210 @0x40 |
| TF 卡 | SDMMC slot 0，4-bit | CLK=43，CMD=44，D0–D3=39/40/41/42，电源开关=45 | 卡座 VDD 经 AO3401（P-MOS）由 **GPIO45 低电平**导通；IO 电源取 P4 内部 LDO_VO4。实测 40 MHz：读 11.8 MB/s / 写 5.2 MB/s，非对齐缓冲由固件补丁中转（见 DEVGUIDE §9.6） |
| RTC | I2C | 同上总线 | BQ32002，地址待扫 |
| 充电管理 | I2C | 同上总线 | IP2369，地址待扫 |
| RS485 | UART | TX=5，RX=4 | 原工程用硬件半双工 |
| 电源自锁 | GPIO | CTRL=46 | 拉高自锁，拉低断电 |
| 电源键 | GPIO | KEY=49 | 上拉输入，低有效 |
| 无线 | SDIO | — | ESP32-C6，走 esp_hosted |

## 4. 已从旧工程提取的资产

- [x] `sdkconfig` / `sdkconfig.defaults`（芯片修订、Flash、PSRAM、LVGL 配置）
- [x] `partitions.csv`（分区布局）
- [x] BSP 引脚头（`esp32_p4_wifi6_touch_lcd_xc.h`）
- [x] **JD9365 初始化命令表**（`esp32_p4_wifi6_touch_lcd_xc.c` 第 39 行起 —— 点屏核心资产）
- [x] DPI 时序参数
- [ ] 原理图 PDF（如需查上拉/电压域）
- [ ] 板载 LED 是否存在（原工程未使用）

## 5. 验证进度（实测，2026-11-28）

- [x] 串口枚举：`COM3` = 「USB 串行设备」，P4 内置 USB-Serial/JTAG，免驱
- [x] `flash.py --info`：**ESP32-P4 revision v1.0**，双核+LP，晶振 40MHz，MAC `30:ed:a0:e2:3c:77`
- [x] Flash ID：**32MB**（GigaDevice c8 / 4019）
- [x] 烧 `PRE_REV3_C6_WIFI` v1.29.0 @0x2000，Hash 校验通过，REPL 正常
- [x] 运行时自报：`Generic ESP32P4 module with pre revision 3 chip and ESP32C6 hosted WIFI`
- [x] 资源：PSRAM 堆 **31.56 MB**，文件系统 **30.00 MB**
- [x] `i2c.scan()`（总线 8/7）扫到三个器件，与清单一致：
      **0x18 ES8311** / **0x40 ES7210** / **0x5D GT911**
- [x] 电源键 GPIO49 读数正常（松开=1）
- [x] **GT911 触摸驱动初始化通过**，首次读数为 None（无人触摸，符合预期）
- [ ] 触摸坐标实测（需手指按压屏幕）
- [ ] `network.WLAN` 起来（验证 C6 SDIO 链路）
- [ ] TF 卡挂载
- [ ] 屏幕点亮（阶段 3，需 C 模块）
- [ ] BQ32002 / IP2369（板上未装配，驱动已就绪，接入后直接启用）

> 观察：CPU 默认 360 MHz，P4 标称 400 MHz。如需满频可 `machine.freq(400_000_000)`，
> 但会改变 PSRAM/Flash 时序余量，压测后再决定。

> ⚠️ 判断芯片修订只认 `--info` 读出的 revision（或丝印 `X` 后缀）。
> 不要用 `esptool image_info` 里的 `Minimal chip revision` —— P4 上那是 legacy 字段，会显示 `v0.1`，误导选型。
