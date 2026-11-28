# ESP32-P4 MicroPython 项目

把 `referCode`（雨量计校准器，ESP-IDF/C）**剥离业务、保留硬件驱动**，重写成 MicroPython 应用。
开发全部在 Python 环境完成，固件编译走 GitHub Actions 云编译，本地只负责烧录和部署。

板卡：**Waveshare ESP32-P4-WIFI6-Touch-LCD（3.4″ 800×800，JD9365）**，芯片 rev 1.x，32 MB Flash。

## 现状

| 项 | 状态 |
|---|---|
| 主机工具链 | ✅ esptool 5.7.0 + mpremote 1.29.0（项目内 `.venv`） |
| 本地 ESP-IDF | ⚠️ v5.3.4，**低于 P4 所需的 5.5.2**，故本地不编固件 |
| 固件 | ✅ `PRE_REV3_C6_WIFI` v1.29.0 已下载校验 |
| 硬件清单 | ✅ 已从 `referCode` 提取，见 `docs/HARDWARE.md` |
| 移植评估 | ✅ 见 `docs/PORTING.md`（含 14 项外设可行性分级） |
| 云编译 | 阶段 A 就绪；阶段 B 待首跑 |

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
