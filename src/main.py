"""ESP32-P4 板级自检入口。

上电后依次验证：
  1. 芯片与固件信息
  2. 板级配置完整性
  3. I2C 总线与挂载器件（GT911 / ES8311 / ES7210 / RTC / 充电 IC）
  4. 电源键电平
  5. 进入心跳

设计原则：不硬编码引脚，全部从 board_config.py 读。

MODE 开关在文件下方（入口开关一节）：默认跑压力测试，屏幕上能看到计数。
"""

import gc
import sys
import time

# 设备上 /lib 需在模块搜索路径里（deploy.py 把 src/lib 同步到 /lib）
if "/lib" not in sys.path:
    sys.path.append("/lib")

try:
    import os

    _uname = os.uname()
except Exception:
    _uname = None

try:
    import machine
except ImportError:
    machine = None

try:
    import board_config as cfg
except ImportError:
    cfg = None


def rule(ch="=", n=46):
    print(ch * n)


# ===================== 入口开关 =====================
# 上电跑什么，改这一行就够。正式应用把自己的入口函数加进分发即可。
#   selftest  板级自检 + 心跳（原来的行为）
#   fps       三种刷新场景耗时（无界面，串口输出）
#   mem       控件数量 → 堆占用
#   stress    控件压力测试，屏幕上有 HUD 计数
#   touch     触摸五点标定，屏幕上有靶心，按提示点
#   touchview 标定后验证：十字跟随手指，显示坐标
#   icons     图标网格刷新演示（内置 SYMBOL 图标，带 fps）
#   idle      仅启动动画 + 待机，应用开发从这里开始
#   volt      GPIO22 分压电池电压监测，屏幕实时显示
#   stability 长期稳定性测试应用：常用控件自动演示 + 刷新率/内存/存储 HUD
MODE = "stability"

# 上电先播 2 秒子量科技 logo 动画，再进入上面的 MODE。
# 调试时可改成 False 直接进 MODE。
SPLASH_ON_BOOT = True


def banner():
    rule()
    print(" ESP32-P4 MicroPython 板级自检")
    if _uname:
        print(f" machine : {_uname.machine}")
        print(f" version : {_uname.version}")
    print(f" impl    : {sys.implementation.name}")
    if machine:
        try:
            print(f" cpu     : {machine.freq() // 1_000_000} MHz")
        except Exception:
            pass
    print(f" free mem: {gc.mem_free() // 1024} KiB")
    if cfg:
        print(f" board   : {cfg.BOARD_NAME}")
    rule()
    print()


def show_config():
    if not cfg:
        print("[!] 找不到 board_config.py，跳过配置展示")
        return
    d = getattr(cfg, "DISPLAY", {})
    if d:
        print(f"[cfg] 屏: {d.get('driver_ic')} {d.get('width')}x{d.get('height')} "
              f"{d.get('lane_num')}-lane@{d.get('lane_bitrate_mbps')}Mbps "
              f"DPI {d.get('dpi_clock_mhz')}MHz RST=GPIO{d.get('reset')} BL=GPIO{d.get('backlight')}")
    t = getattr(cfg, "TOUCH", {})
    if t:
        print(f"[cfg] 触摸: {t.get('chip')} addr={t.get('i2c_addr')} RST=GPIO{t.get('reset')}")
    a = getattr(cfg, "I2S_AUDIO", {})
    if a:
        print(f"[cfg] 音频: {a.get('dac')}+{a.get('adc')} MCLK={a.get('mclk')} "
              f"BCLK={a.get('bclk')} LRCK={a.get('lrck')} PA=GPIO{a.get('pa_enable')}")
    s = getattr(cfg, "SDCARD", {})
    if s:
        print(f"[cfg] TF卡: CLK={s.get('sck')} CMD={s.get('cmd')} D={s.get('data')}")
    p = getattr(cfg, "POWER", {})
    if p:
        print(f"[cfg] 电源: CTRL=GPIO{p.get('ctrl')} KEY=GPIO{p.get('key')}")
    for label, key in (("RTC", "RTC"), ("充电", "CHARGER")):
        d = getattr(cfg, key, None)
        if not d:
            continue
        a = d.get("addr")
        addr = ("0x%02X" % a) if isinstance(a, int) else "?"
        flag = "已装配" if d.get("installed") else "未装配"
        print(f"[cfg] {label}: {d.get('chip')} @{addr} {flag}")
    print()


def scan_i2c():
    if not cfg or not machine:
        return
    bus = (getattr(cfg, "I2C_BUS", None) or [None])[0]
    if not bus:
        return
    known = {v: k for k, v in getattr(cfg, "I2C_DEVICES", {}).items()}
    # GT911 双地址
    known.setdefault(0x5D, "gt911")
    known.setdefault(0x14, "gt911")

    print(f"[i] I2C{bus['id']} 扫描 (SCL={bus['scl']}, SDA={bus['sda']}) ...")
    try:
        from machine import I2C, Pin

        i2c = I2C(bus["id"], scl=Pin(bus["scl"]), sda=Pin(bus["sda"]), freq=bus.get("freq", 400_000))
        found = i2c.scan()
    except Exception as e:
        print(f"[!] I2C 初始化失败: {e}")
        print("    高版本固件用 I2C(id, scl=, sda=)，老固件用 I2C(scl=, sda=)；按报错调整")
        return

    if not found:
        print("[!] 总线上没扫到任何器件")
        return
    for addr in found:
        name = known.get(addr, "?")
        print(f"    0x{addr:02X}  {name}")
    missing = []
    for name, addr in getattr(cfg, "I2C_DEVICES", {}).items():
        if addr in found:
            continue
        # GT911 两个地址任一命中都算在线
        if name == "gt911" and (0x14 in found or 0x5D in found):
            continue
        missing.append(name)
    if missing:
        print("[!] 未响应: %s（可能未上电/地址不同）" % ", ".join(missing))
    print()


def check_power_key():
    if not cfg or not machine:
        return
    p = getattr(cfg, "POWER", None)
    if not p:
        return
    try:
        from machine import Pin

        key = Pin(p["key"], Pin.IN, Pin.PULL_UP)
        level = key.value()
        pressed = (level == 0) if p.get("key_active_low", True) else (level == 1)
        print(f"[i] 电源键 GPIO{p['key']} 电平={level} {'（按下）' if pressed else '（松开）'}")
    except Exception as e:
        print(f"[!] 电源键读取失败: {e}")
    print()


def check_touch():
    if not cfg or not machine:
        return
    tcfg = getattr(cfg, "TOUCH", None)
    if not tcfg:
        return
    try:
        # 优先复用 display/indev 已经建好的实例。
        # GT9271 每次构造都会复位芯片，地址由复位瞬间 INT 电平决定（本板 INT 悬空），
        # 重复构造会把地址在 0x5D / 0x14 之间改掉，导致先建的实例全部读写失败。
        tp = None
        try:
            import indev

            tp = indev.get_touch()
        except ImportError:
            pass

        if tp is None:
            from machine import I2C, Pin

            import touch

            bus = (getattr(cfg, "I2C_BUS", None) or [None])[0]
            if not bus:
                return
            i2c = I2C(bus["id"], scl=Pin(bus["scl"]), sda=Pin(bus["sda"]),
                      freq=bus.get("freq", 400_000))
            tp = touch.create(tcfg, i2c)
            reused = False
        else:
            reused = True

        print(f"[✔] 触摸 {tcfg.get('chip')} 就绪 @ 0x{tp.addr:02X}"
              f"{'（复用 display 已建实例）' if reused else ''}")
        print(f"    当前读数: {tp.read()}")
        if hasattr(tp, "diagnose"):
            print(f"    诊断: {tp.diagnose()}")
    except Exception as e:
        print(f"[!] 触摸初始化失败: {e}")
    print()


def _aux_i2c():
    """按需创建辅助 I2C 总线（30/31），用于 RTC 与充电 IC。"""
    from machine import I2C, Pin

    b = getattr(cfg, "I2C_BUS_AUX", None) if cfg else None
    if not b:
        return None
    return I2C(b["id"], scl=Pin(b["scl"]), sda=Pin(b["sda"]), freq=b.get("freq", 100_000))


def check_rtc():
    rcfg = getattr(cfg, "RTC", None) if cfg else None
    if not rcfg:
        return
    if not rcfg.get("installed", False):
        print(f"[–] RTC {rcfg.get('chip')}：驱动已就绪，本板未装配，跳过")
        print()
        return
    try:
        import rtc

        dev = rtc.create(rcfg, _aux_i2c())
        t = dev.read()
        print(f"[✔] RTC {rcfg.get('chip')} @0x{dev.addr:02X}: "
              f"{t[0]}-{t[1]:02d}-{t[2]:02d} {t[3]:02d}:{t[4]:02d}:{t[5]:02d} 周{t[6]}")
        print(f"    状态 {dev.diagnose()}  可信={dev.valid()}")
    except Exception as e:
        print(f"[!] RTC 初始化失败: {e}")
    print()


def check_charger():
    ccfg = getattr(cfg, "CHARGER", None) if cfg else None
    if not ccfg:
        return
    if not ccfg.get("installed", False):
        print(f"[–] 充电 {ccfg.get('chip')}：驱动已就绪，本板未装配，跳过")
        print()
        return
    try:
        import power

        dev = power.create(ccfg, _aux_i2c())
        st = dev.status()
        print(f"[✔] 充电 {ccfg.get('chip')} @0x{dev.addr:02X}: {st['voltage']:.3f}V "
              f"{st['percent']}%（滤波 {st['percent_avg']}%）"
              f" 充电={st['charging']} 充满={st['full']}")
    except Exception as e:
        print(f"[!] 充电 IC 初始化失败: {e}")
    print()


def _check_display_pattern(backlight_pct=60):
    """纯 blit 的几何自检图样（固件没编 LVGL 时用）。"""
    try:
        import dsi_panel
    except ImportError:
        print("[–] dsi_panel 未编入本固件，跳过屏幕自检（需自编译固件）")
        print()
        return False

    try:
        info = dsi_panel.info()
        if not info.get("ready"):
            dsi_panel.init()
            info = dsi_panel.info()

        import boot_screen

        boot_screen.draw(dsi_panel, info["width"], info["height"])

        # 背光渐亮，避免突然全亮刺眼，也能顺便验证 PWM 是否线性
        for pct in range(0, backlight_pct + 1, 10):
            dsi_panel.backlight(pct)
            time.sleep_ms(40)
        dsi_panel.backlight(backlight_pct)

        print(f"[✔] 屏 {info['width']}x{info['height']} {info['driver']} 已点亮"
              f"（无 LVGL，显示几何自检图样），背光 {backlight_pct}%")
        print("    图样: 100px 网格验偏移缩放 | 白框验全幅 | 角块 红左上/绿右上/蓝左下/白右下")
    except Exception as e:
        print(f"[!] 屏幕初始化失败: {e}")
        print("    常见原因: LDO 供电异常 / DSI 排线松动 / 背光 PWM 通道冲突")
        print()
        return False
    print()
    return True


def check_display(backlight_pct=60):
    """屏幕自检：优先走 LVGL，失败则退回 blit 几何图样。

    屏幕是最直观的「固件是否活着」指示器，放在自检最前面。
    """
    try:
        import display

        info = display.init(backlight=backlight_pct, touch=True)
        if display.touch_attached():
            display.show_touch_test("TOUCH TEST")
            print("[✔] 触摸已接入 LVGL indev，屏幕上有个按钮可以点")
        else:
            display.show_text("LVGL READY")
            print("[–] 触摸未接入，界面不可交互")
        print(f"[✔] LVGL {info['width']}x{info['height']} {info['color_format']}"
              f" 已就绪，绘制缓冲 {info['buf_bytes'] // 1024} KB ({info['buf_lines']} 行)")
        print(f"    背光 {backlight_pct}%")
        print()
        return True
    except ImportError:
        pass
    except Exception as e:
        print(f"[!] LVGL 初始化失败，退回几何图样: {e}")

    return _check_display_pattern(backlight_pct)


def check_wifi():
    """WiFi 自检（板载 C6，经 esp-hosted 走 SDIO）。

    注意 C6 有独立 NVS，可能存着以前写入的账号并自动连接，
    所以“是否已联网”和“能否联网”要分开看。
    """
    if not cfg or not getattr(cfg, "C6_WIFI_ENABLED", False):
        print("[–] WiFi 未启用（board_config.C6_WIFI_ENABLED=False），跳过")
        print()
        return

    try:
        import net

        if not net.available():
            print("[–] 固件未编入 WiFi（需要 C6_WIFI 变体）")
            print()
            return

        w = net.wlan()
        # C6 从断电到可用要十几秒（自身启动 + hosted 建链 + WPA 握手），
        # 实测开机第 4 秒往往还是 STAT_IDLE。所以这里**只等 1 秒**，
        # 不阻塞开机；真正的结论交给 heartbeat 里的延迟复查。
        time.sleep_ms(1000)
        info = net.info()

        print(f"[✔] WiFi MAC {info['mac']}  {info['status']}")
        if info.get("connected"):
            ip, _mask, gw, _dns = info["ifconfig"]
            print(f"    已连接 IP={ip} GW={gw} RSSI={info.get('rssi')} dBm")
            ok, detail = net.check_internet()
            print(f"    联网自检: {'通过' if ok else '失败'}  {detail}")
        else:
            print("    C6 尚在启动/握手（约需十几秒），20 秒后复查；"
                  "应用需要联网时用 net.wait_connected()")
    except Exception as e:
        print(f"[!] WiFi 初始化失败: {e}")
    print()


def _report_wifi_late():
    """开机约 20 秒后复查 WiFi —— C6 从断电到联网要十几秒，此时才有结论。"""
    try:
        import net

        if not net.available():
            return
        if net.wait_connected(timeout_s=10):
            info = net.info()
            ok, detail = net.check_internet()
            print(f"[wifi] 延迟复查: 已连接 IP={info['ifconfig'][0]} "
                  f"RSSI={info.get('rssi')} 联网={'通过' if ok else '失败'}  {detail}")
        else:
            print("[wifi] 延迟复查: 仍未连接（C6 的 NVS 里可能没有可用账号）")
    except Exception as e:
        print(f"[wifi] 延迟复查失败: {e}")


def heartbeat():
    """主循环：有 LVGL 就持续泵 timer_handler，让界面保持响应。"""
    tick = None
    try:
        import display

        if display.lvgl_available():
            tick = display.tick
    except ImportError:
        pass

    # WiFi 延迟复查：开机那会儿 C6 还在启动，20 秒后才判断才准
    wifi_pending = bool(cfg and getattr(cfg, "C6_WIFI_ENABLED", False))
    wifi_at = time.ticks_add(time.ticks_ms(), 20000)

    loops = 0
    ticks = 0
    last_print = time.ticks_ms()
    while True:
        if tick:
            tick()
            time.sleep_ms(8)
            ticks += 1
        else:
            time.sleep_ms(200)
        loops += 1

        now = time.ticks_ms()
        if wifi_pending and time.ticks_diff(now, wifi_at) >= 0:
            wifi_pending = False
            _report_wifi_late()

        if time.ticks_diff(now, last_print) >= 5000:
            last_print = now
            msg = f"[hb] tick={ticks:06d} free={gc.mem_free() // 1024}K"
            if not tick:
                msg = f"[hb] {loops:06d} free={gc.mem_free() // 1024}K"
            print(msg)


def idle():
    """启动动画结束后的待机态，应用层从这里接手。"""
    print("[i] 启动完成，进入待机。Ctrl-C 进 REPL")
    while True:
        time.sleep_ms(1000)


def main():
    print("[i] MODE = %s" % MODE)
    # volt / stability 模式用 LVGL 实时显示：先建 display，再播 splash。
    # 若先裸 blit 播动画再 init LVGL，软复位时 C 层状态残留会 Load access fault。
    if MODE in ("volt", "stability", "gauge", "benchfill"):
        try:
            import display

            display.init(touch=(MODE == "stability"))
        except Exception as e:
            print("[!] LVGL 初始化失败: %s" % e)
    if SPLASH_ON_BOOT:
        try:
            import boot_splash

            boot_splash.run()
        except Exception as e:
            print("[!] 启动动画失败，跳过: %s" % e)
    if MODE == "idle":
        idle()
        return
    if MODE == "volt":
        import voltage_monitor

        voltage_monitor.run()
        return
    if MODE == "stability":
        import stability_app

        stability_app.run()
        return
    if MODE == "gauge":
        import bench_gauge

        bench_gauge.run(20)
        return
    if MODE == "benchfill":
        import bench_fill

        bench_fill.run(30)
        return
    if MODE == "selftest":
        _selftest()
        return
    if MODE == "touch":
        import touchcal

        touchcal.run()
        return
    if MODE == "touchview":
        import touchcal

        touchcal.echo()
        return
    if MODE == "icons":
        import demo_icons

        demo_icons.run()
        return
    try:
        import bench
    except ImportError as e:
        print("[!] 测试模块不可用: %s" % e)
        return
    if MODE == "fps":
        bench.fps()
    elif MODE == "mem":
        bench.mem()
    elif MODE == "stress":
        bench.stress()
    else:
        print("[!] 未知 MODE: %s（可选 selftest / fps / mem / stress / touch / volt / stability）" % MODE)


def _selftest():
    banner()
    show_config()
    check_display()
    scan_i2c()
    check_power_key()
    check_touch()
    check_wifi()
    check_rtc()
    check_charger()
    print("[i] 自检结束，进入心跳。Ctrl-C 中断进 REPL")
    rule("-")
    heartbeat()


if __name__ == "__main__":
    main()
