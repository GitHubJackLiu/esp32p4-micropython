# 固件清单与构建记录

自编译固件统一走 GitHub Actions 云编译（`.github/workflows/firmware.yml`），
本地只负责烧录。

## 最新固件

| 项 | 值 |
|---|---|
| 文件 | `ESP32_P4_WS34-PRE_REV3_C6_WIFI-20261130-fd5a8c4.bin` |
| 大小 | 2 897 648 字节（2.76 MiB） |
| 构建时间 | 2026-11-30 13:41（GMT+8） |
| 源码 commit | `fd5a8c4` |
| CI run | [#46360597349](https://github.com/GitHubJackLiu/esp32p4-micropython/actions/runs/46360597349)（success） |
| 产物名 | `firmware-ESP32_P4_WS34-PRE_REV3_C6_WIFI-39` |
| MD5 | `1d227213a3d5881368de114ea53e8ea4` |
| SHA256 | `e8804798a5405f3ac108844e5e85269c32e68fdcf09770bd4a3d400fb78266ba` |

镜像校验（`esptool image-info`）：

```
Chip ID       : 18 (ESP32-P4)
Flash size    : 32MB
Flash freq    : 80m
Flash mode    : DIO   ← 正常，bootloader 自己升 quad
Chip revision : min v0.1 / max v1.99   （覆盖本板 rev1.0）
Segments      : 3
Entry point   : 0x4ff29ed0
```

## 烧录

```bash
python tools/flash.py --flash --firmware firmware/ESP32_P4_WS34-PRE_REV3_C6_WIFI-20261130-fd5a8c4.bin
```

擦整片 flash 后，`src/` 下的 Python 需重新部署：

```bash
python tools/deploy.py --repl
```

## 本版包含的能力

| 层 | 内容 |
|---|---|
| 固件 | MicroPython v1.29.0 + LVGL 9.3.0 + 自定义板级 `ESP32_P4_WS34`；`LV_USE_FONT_COMPRESSED=1`（中文 binfont 可用）、`LV_USE_SYSMON=1` + `LV_USE_PERF_MONITOR=1`（FPS/CPU 监控）、`LV_USE_LOG=1`（Python 层 `lv.log_register_print_cb` 可控，回调格式串已修补） |
| C 模块 | `dsi_panel`（JD9365 800×800）、`audio_duplex`（全双工 I2S）、`aec`（esp-sr 2.4.7 纯 AEC） |
| 应用 | `main.py` 板级自检 + MODE 入口分发、`bench.py` 帧率/内存/压力基线、`demo_icons.py` 图标网格刷新（约 204 fps）、`touchcal.py` 五点触摸标定 |
| 驱动 | `display.py` / `indev.py` / `net.py` / `audio/`（ES8311 播放 + ES7210 四路录音） |

## 构建参数

```
mp_ref        = v1.29.0
board         = ESP32_P4_WS34
variant       = PRE_REV3_C6_WIFI
with_lvgl     = yes
```

## 历史

| 日期 | commit | 说明 |
|---|---|---|
| 2026-11-30 | `fd5a8c4` | 当前版本：开启 SYSMON/LOG 并修补日志回调格式串 |
| 2026-11-30 | `510063b` | 开启压缩字体解码，中文 binfont 可用 |
| 2026-11-30 | `da11552` | 应用层 demo + 基线 + 标定，音频链路完整 |
| 2026-11-30 | `c498306` | AEC 首次编译通过（esp-sr 2.4.7 引入） |
| 2026-11-30 | `7e07d15` | 全双工 audio_duplex 打通（双 std 32bit） |

> 更早的官方预编译固件 `ESP32_GENERIC_P4-PRE_REV3_C6_WIFI-20260824-v1.29.0.bin`
> 是无 LVGL、无自定义 C 模块的起点版本，仅作对照保留。
