# 开发交接摘要（给新对话 / 新协作者）

> 一页纸。新对话先读这份，需要细节再翻 `README.md` / `docs/DEVGUIDE.md`。

## 项目定位

**平台，不是产品。** 提供已验证的硬件能力层 + 构建/烧录/部署流水线，不含业务逻辑。
新项目从这里起步，只写业务。

## 板卡与版本锚点

| 项 | 值 |
|---|---|
| 板卡 | Waveshare ESP32-P4-WIFI6-Touch-LCD 3.4″，800×800 **圆屏**（四角不可见），JD9365，32 MB Flash |
| 芯片 | ESP32-P4 **rev 1.0**（必须 `PRE_REV3_C6_WIFI` 变体） |
| MicroPython | v1.29.0 |
| ESP-IDF | v5.5.2 |
| LVGL | 9.3.0（绑定 commit 钉死，见 CI） |
| WiFi | 外挂 ESP32-C6，走 `network.WLAN` |

## 三个硬约束（踩过才知道）

1. **烧录偏移 `0x2000`** —— P4 的 bootloader 在 0x2000，不是 0x1000
2. **必须 `PRE_REV3_C6_WIFI`** —— 本板 rev1.x；默认 `C6_WIFI` 要 rev3.0+，烧错静默不启动
3. **P4 无 WiFi/BT 射频** —— 靠外挂 C6

## 铁律：改 C 代码前必须静态自查（用户明确要求）

云编译一次 4–6 分钟，**不能拿 CI 当语法检查器**。提交前逐项过：

| 检查项 | 正确写法 / 原因 |
|---|---|
| 全文无 `STATIC ` | `STATIC` 是 MP 内部宏，USER_C_MODULES 环境未定义 → 一律 `static` |
| 自定义类型用 `MP_DEFINE_CONST_OBJ_TYPE(...)` | MP 1.29 改 slot 布局，手写 `.locals_dict =` 报错 |
| 前向声明 static 与定义一致 | 上述宏生成**非 static**定义，前向声明也必须非 static |
| 字符串字面量全 ASCII | ROM text compression 遇非 ASCII 直接编译失败（注释可中文） |
| IDF API 名逐个查头文件 | 例：`i2s_del_channel` 不是 `i2s_channel_del` |
| `py_compile` 所有改动的 .py | MicroPython 语法差异只能在设备验，但 host 语法先过 |
| 组件依赖位置 | `ports/esp32/main/idf_component.yml`，**不是项目根** |

## 已验证能力

| 能力 | 入口 | 说明 |
|---|---|---|
| 显示 | `dsi_panel`（C 模块） | `info/init/backlight/fill/blit` |
| LVGL UI | `display.py` | `init/show_text/tick/screen/brightness` |
| 触摸 | `indev.py` | `attach_touch/get_touch/stats`；**不要重复创建驱动** |
| 触摸标定 | `touchcal.py` | `run()` 五点仿射（残差 3.9 px）→ `/touch_calib.json`；`echo()` 验证 |
| 性能基线 | `bench.py` | `fps()/mem()/stress()`；全屏 37 fps，局部 171 fps |
| WiFi | `net.py` | `wlan/info/scan/wait_connected/check_internet` |
| 音频播放 | `audio/`（ES8311，纯 Python） | `tone()` 生成正弦 |
| 音频录音 | `audio/es7210.py` | 四路 TDM，`split_tdm32()` 拆包 |
| 全双工 | `audio_duplex`（C 模块） | 同一 channel tx(std)+rx(std32) 双 handle |
| AEC | `aec`（C 模块 + esp-sr 2.4.7） | 纯 AEC，无唤醒词，回声压到 17.6% |
| RTC / 充电 | `rtc/bq32002.py`、`power/ip2369.py` | 本板未装配，驱动就绪 |

## 常用命令

```bash
.venv\Scripts\activate
python tools/flash.py --list              # 列串口
python tools/flash.py --info              # 读芯片修订
python tools/flash.py --flash             # 烧录（擦除 + 写 0x2000）
python tools/deploy.py --repl             # 同步 src/ 并进 REPL
```

云端编译：Actions → `build-firmware` → Run workflow
参数 `mp_ref=v1.29.0  board=ESP32_P4_WS34  variant=PRE_REV3_C6_WIFI  with_lvgl=yes`

## 设备交互要点

`main.py` 用 `MODE` 开关分发（`selftest` / `fps` / `mem` / `stress` / `touch` / `touchview` /
`idle` / `volt` / `stability` / `gauge` / `benchfill`），当前默认 `stability`。

`stability`（`src/stability_app.py`）是**长期稳定性测试的正式应用**，不是演示脚本：
800×800 圆屏上最外围 270° 仪表盘（arc 指示，**无指针**）+ 左右 HUD（FPS/HEAP/CPU/
FLASH/UPTIME/GFX）+ 中部下拉/复选/开关/亮度滑条 + 实时波形 + 6 键八音盒 + 底部状态栏。
只自动刷新仪表盘/波形/参数，控件仅在用户操作时变化。

实测性能：**23~24 fps，主循环 105~120 次/秒，CPU 40%，图形负载 35%**。
串口每 10 秒一行，5 分钟追加一条到 `/stability.log`。
读数中 `rmax`（渲染单次最长耗时）和 `spikes`（>30ms 次数）才是判断卡顿的依据。

音色来自 `src/tones.bin`（6 段 stereo int16 @24kHz/250ms，共 144 KB），
由 `python tools/make_tones.py` 离线生成。**不要在设备上现算**：实测 7682 ms，
启动会黑屏等 7.7 秒；读文件只要 244 ms。

启动流程：`display.init` → `boot_splash` 播 72 号字 → `stability_app.run()`
建界面（19 ms）→ 刷首帧 → 载音色 → 进主循环，全程约 668 ms。

默认不再进心跳。`selftest` 模式会进心跳占住 REPL，要执行命令先发 Ctrl-C：

```python
import serial, time
s = serial.Serial('COM3', 115200, timeout=0.2)
s.write(b'\x03'); time.sleep(0.8)      # 中断心跳
s.reset_input_buffer()
s.write(b"import xxx; xxx.run()\r\n")
```

不要用 `mpremote exec` —— 会重复软复位，main.py 又跑起来。

## 高频坑速查

| 现象 | 对策 |
|---|---|
| 屏亮但全黑 | 背光**低电平有效**，`display.backlight()` 已处理 |
| 触摸地址在 0x5D/0x14 间漂移 | 驱动被重复创建，用 `indev.get_touch()` |
| `print(lv_obj)` / `dir(lv_obj)` 直接 panic | **禁止打印或枚举 lv 对象**（绑定在 MP 1.29 上的缺陷），只按已知 API 名调用 |
| 触摸整体偏移 | 已修：`/touch_calib.json` 仿射系数，`touchcal.run()` 重标 |
| 界面隔一会儿顿一下 | 主循环混进同步阻塞，按 DEVGUIDE §2.5 的表逐项查（statvfs 193ms / 指针 24ms / 写文件 199ms） |
| 每整分钟闪一下 | 写日志阻塞 199ms，已拉到 5 分钟一次 |
| `bytearray * int` TypeError | MicroPython 不支持，用 `bytes * int` |
| `array.frombytes` 不存在 | 用 `struct.unpack_from` 逐项拆 |
| `machine.I2S` 没有 `read()` | 只有 `readinto(buf)` |
| 播放+录音不能同时 | 同 id 单例，用 `audio_duplex` |
| AEC 只处理几帧 | `write()` 阻塞，tone 要短（10ms） |

完整踩坑表见 `docs/DEVGUIDE.md` §9（分域整理，全部实机验证）。

## 文档索引

| 文件 | 内容 |
|---|---|
| `README.md` | 为什么这样做、架构决策、构建细节 |
| `docs/DEVGUIDE.md` | **应用开发参考**（Python 层）：显示/触摸/音频/AEC/WiFi/电源的用法与坑 |
| `docs/HARDWARE.md` | 硬件资源清单（引脚、器件地址） |
| `docs/PORTING.md` | 移植可行性评估与分阶段路线 |
| `docs/ADR-001-display-architecture.md` | 显示层分层理由 |

## 当前未完成

- UI 压力测试：已测，600 控件不崩。原「控件多→`Load address misaligned`」是误判，
  真因是 `print/dir` lv 对象，见高频坑
- 双缓冲 / 分块异步 flush：仅在全屏 60 fps 有硬需求时做（现 37 fps）
- 电源管理（自锁 GPIO46 / 长按关机 GPIO49）：未做
- 长稳 24h、换屏能力：P2，有需求再做
