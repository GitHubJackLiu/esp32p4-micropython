"""长期稳定性测试应用 v2 —— 800x800 圆形屏，按网页设计稿布局。

布局（逻辑坐标 800x800，中心 400,400）
----------------------------------------
- 最外围：270 度仪表盘环（arc + scale + 指针），半径约 350
- 中心：大数值 + 单位 + 峰值
- 左右 HUD：REFRESH / HEAP USED / FLASH USED / UPTIME
- 中部左列：MODE 下拉 + SENSOR 复选框
- 中部右列：POWER 开关 + BRIGHTNESS 滑条
- 波形：按键上方的实时曲线（lv.line）
- 6 键八音盒：D4 E4 F4 G4 A4 B4，水平排列
- 底部状态栏：VBAT / KEY / LOOP / GC

刷新策略
--------
- 自动刷新：仪表盘、曲线、HUD 参数、底部状态
- 静态可交互：按键（点击发声）、下拉、复选、开关、滑条（用户操作才变化）

入口：main.py 的 MODE = "stability"。
"""

import gc
import math
import os
import time

import esp32
import lvgl as lv

import display

# ---------------------------------------------------------------- 配置
BG = 0x04070D
PANEL = 0x0A1824
CYAN = 0x00E5FF
GREEN = 0x00FF9D
PINK = 0xFF5C9D
WHITE = 0xE6F6FF
DIM = 0x5B7A93
DIMMER = 0x35536B

F14 = lv.font_montserrat_14
F16 = lv.font_montserrat_16
F24 = lv.font_montserrat_24

# 仪表盘指示条：橙色。arc 不支持渐变填充（lv_draw_arc_dsc_t 只有单个
# color 字段，set_style_bg_grad_* 对 ARC 无效），要渐变只能拆成多段
# 固定颜色的弧去拼，收益不值这个复杂度。
ORANGE = 0xFF9500


def _pick_font(candidates, fallback):
    """挑第一个编进固件的字号。

    lv_conf 里只有部分 montserrat 字号会被编进来，直接写
    lv.font_montserrat_48 在没编的固件上是 AttributeError。
    这里按大→小依次试，选中的字号写进启动日志，换固件后一眼能看出
    到底用上了哪个。
    """
    for name in candidates:
        f = getattr(lv, name, None)
        if f is not None:
            return f, name
    return fallback, "fallback"


# 中心大数字：800 圆屏的视觉主体。用离线生成的 64px 位图字体
# （src/fonts/num64.bin，只含 0-9，8KB，binfont_create_from_buffer 加载）。
#
# 不要用 set_style_transform_scale() 放大 F24：那是让 LVGL 每次绘制都
# 重新采样放大后的位图，实测 fps 从 20 掉到 3，而且放大后是糊的。
# 真字体 + 4bpp 灰度 = 既清晰又不额外开销。
F_BIG, F_BIG_NAME = _pick_font(
    ("font_montserrat_48", "font_montserrat_40", "font_montserrat_36",
     "font_montserrat_32", "font_montserrat_28"), F24)

NUM_FONT_PATH = "/fonts/num64.bin"
_num_font = {"obj": None, "buf": None, "name": None}   # buf 必须一直持有，否则被 GC 后字模就野了


def _load_num_font():
    """加载 64px 数字字体。文件缺失就退回固件里能用的最大字号。"""
    if _num_font["obj"] is not None:
        return _num_font["obj"]
    try:
        with open(NUM_FONT_PATH, "rb") as f:
            buf = f.read()
        obj = lv.binfont_create_from_buffer(buf, len(buf))
        _num_font["buf"] = buf          # 保引用
        _num_font["obj"] = obj
        _num_font["name"] = "num64 64px"
        print("[stab] num64 loaded: %d bytes" % len(buf))
        return obj
    except Exception as e:
        print("[stab] num64 unavailable (%s), fallback %s" % (e, F_BIG_NAME))
        _num_font["obj"] = F_BIG
        _num_font["name"] = F_BIG_NAME
        return F_BIG


WAVE_N = 36
WAVE_W = 468
WAVE_H = 88

ADC_PIN = 22
RATIO = (10000.0 + 5100.0) / 5100.0   # GPIO22 分压比 2.9608

ANIM_MS = 16            # 动画节拍，与 LVGL 刷新定时器同周期（16ms≈60Hz）。
                        # 两者不对齐时，节拍改好的值要等下一个刷新周期才上屏，
                        # 平均多等半个周期，实测就是 30Hz 封顶的原因。
REFR_MS = 16            # LVGL 刷新定时器周期。默认 LV_DEF_REFR_PERIOD=33ms，
                        # 这是 30fps 的硬上限，不压下来节拍调到多少都没用。
GAUGE_EVERY = 5         # 大仪表盘每 5 帧更新一次 → 标称 80ms，实测约 104ms。
                        # 原来 10：一个 1.45s 的正弦周期只采到 7 个点，
                        # 弧在过零点一步能跳掉 42% 量程，肉眼看是「一顿一顿」。
                        # 改成 5 后一个周期 14 个点、单步最大 22%，代价约 +11% CPU。
HUD_MS = 500            # HUD 参数
FLASH_MS = 300000       # statvfs 实测 193ms/次（LittleFS 遍历），绝不能高频调。
                        # 存储占用几分钟才变一点，5 分钟一次足够。
LOG_MS = 10000          # 串口日志：10 秒一条，不碰文件系统
FILE_LOG_MS = 300000    # 本轮关掉写文件，只测 NVS
                        # 单测「读文件」是否闪屏。
READ_PROBE_MS = 10 ** 9  # ⚠️ 实验：本轮关闭读探针，只测写
NVS_PROBE_MS = 3000     # ⚠️ 实验：3 秒一次 NVS set+commit
LOG_LINES_MAX = 100     # 攒满 100 行就重写文件，避免无限增大的追加越来越慢
# GC 交给 MicroPython 自动管理。实测手动调 gc.collect() 每次要 12ms，
# 而调 gc.threshold() 反而会让堆碎片化（fps 22→7），所以两边都不碰。
# GC 阈值不要动：实测把 gc.threshold 设小（8192）会让堆碎片化，
# fps 从 22 掉到 7、cpu 94%，比自动 GC 差得多。默认 -1 最好。
SPIKE_US = 30000        # 单次 timer_handler 超过 30ms 记为一次尖峰

# 开机自动响两声（间隔 200ms，模拟连按），用来量 I2S 写入耗时。
# 第二声是关键：上一段还没放完，缓冲剩余空间不足时 write 会阻塞多久。
# 验证完把这个元组改成 () 即可关掉。
BEEP_SELFTEST_MS = ()      # 要复测就填 (2500, 2700)，空元组=关闭

NOTE_NAMES = ("D4", "E4", "F4", "G4", "A4", "B4")
NOTE_HZ = [293.66, 329.63, 349.23, 392.00, 440.00, 493.88]
NOTE_COLORS = (CYAN, 0x00E5FF, GREEN, 0xB6FF57, 0xFFD166, PINK)

# 预生成中心数值字符串：每帧 "%02d" % v 都会新建一个字符串对象，
# 堆涨得快就更容易撞上自动 GC。查表 = 零分配。
VAL_TXT = tuple("%02d" % i for i in range(101))
PEAK_TXT = tuple("PEAK %02d / 100" % i for i in range(101))


# ---------------------------------------------------------------- 小工具
def _set_refr_period(ms):
    """改 LVGL 刷新定时器的周期（默认 LV_DEF_REFR_PERIOD = 33ms）。

    这个定时器是 lv_display_create 时建的，决定「多久尝试把脏区刷一次」，
    和我们主循环里调 timer_handler 的频率是两件事；33ms 就是 30fps 的硬上限。

    绑定层把它挂成 display_t 的方法（disp.get_refr_timer()），
    不是模块级函数。别写成 lv.display_refr_timer(disp) —— 那是别的符号，
    传 display 指针进去会直接 Load access fault 崩机（已踩过）。
    timer_t 只有 set_period，没有 get_period。
    """
    try:
        disp = lv.display_get_default()
    except Exception as e:
        return "no display: %s" % e
    if disp is None:
        return "no default display"
    try:
        tmr = disp.get_refr_timer()
    except Exception as e:
        return "get_refr_timer failed: %s" % e
    if tmr is None:
        return "refr timer is None"
    try:
        tmr.set_period(ms)
        return "ok, period set to %dms" % ms
    except Exception as e:
        return "set_period failed: %s" % e


def _txt(parent, text, x, y, w, h, color=WHITE, font=F14, align=None):
    lab = lv.label(parent)
    lab.set_text(text)
    lab.set_pos(x, y)
    lab.set_size(w, h)
    lab.set_style_text_color(lv.color_hex(color), 0)
    lab.set_style_text_font(font, 0)
    if align is not None:
        lab.set_style_text_align(align, 0)
    return lab


def _center(parent, text, color=WHITE, font=F16):
    lab = lv.label(parent)
    lab.set_text(text)
    lab.set_style_text_color(lv.color_hex(color), 0)
    lab.set_style_text_font(font, 0)
    lab.center()
    return lab


def _state_set(obj, checked):
    try:
        obj.set_state(lv.STATE.CHECKED, bool(checked))
    except Exception:
        pass


def _hms(sec):
    return "%02d:%02d:%02d" % (sec // 3600, (sec % 3600) // 60, sec % 60)


# ---------------------------------------------------------------- 八音盒音色
# 音色 PCM 离线生成（tools/make_tones.py → src/tones.bin）。
# 设备端现算要 7.7 秒（6 音 × 6000 采样 × 5 泛音的 sin/exp），
# 直接读文件是毫秒级。格式：6 段等长 stereo int16 @ 24kHz / 250ms。
TONES_FILE = "/tones.bin"
TONE_MS = 250
TONE_RATE = 24000
# I2S 发送缓冲必须**大于一整段音色**，否则 write() 阻塞。
# 250ms / 24kHz / stereo int16 = 6000 帧 × 4B = 24 KB，原来 ibuf 只有 8 KB，
# 多出的 16 KB 只能边放边等 → 按键回调（在 lv.timer_handler 里）卡约 200ms，
# 屏幕看起来就是"按一下顿一下"。
# 给到 64 KB（约 2.7 段）后整段一次拷进 DMA 立刻返回，连按也不再阻塞；
# 32 KB 只够 1.3 段，紧接着按第二下仍会卡 120~200ms。
TONE_IBUF = 65536


def _load_tones():
    """返回 6 段 PCM。文件缺失时返回 None，按键静音但不崩。"""
    try:
        with open(TONES_FILE, "rb") as f:
            data = f.read()
        seg = len(data) // len(NOTE_HZ)
        if seg <= 0:
            return None
        return [data[i * seg:(i + 1) * seg] for i in range(len(NOTE_HZ))]
    except Exception as e:
        print("[stab] tones load failed: %s" % e)
        return None


def _init_audio():
    try:
        from machine import I2C, Pin
        import audio
        import board_config as cfg

        b = cfg.I2C_BUS[0]
        i2c = I2C(b["id"], scl=Pin(b["scl"]), sda=Pin(b["sda"]),
                  freq=b.get("freq", 400000))
        a = cfg.I2S_AUDIO
        dac = audio.create("es8311", i2c, pa_pin=a["pa_enable"])
        dac.init(rate=TONE_RATE)
        dac.set_volume_pct(70)
        ibuf = TONE_IBUF
        try:
            tx = audio.i2s_tx(rate=TONE_RATE, ibuf=ibuf)
        except Exception as e:
            ibuf = 8192
            print("[stab] ibuf %d rejected (%s), fallback %d"
                  % (TONE_IBUF, e, ibuf))
            tx = audio.i2s_tx(rate=TONE_RATE, ibuf=ibuf)
        print("[stab] i2s ibuf %d B, tone payload %d B"
              % (ibuf, TONE_RATE * 4 * TONE_MS // 1000))

        state = {"tones": None, "write_max": 0}

        def warm():
            t0 = time.ticks_ms()
            state["tones"] = _load_tones()
            print("[stab] tones loaded in %d ms"
                  % time.ticks_diff(time.ticks_ms(), t0))

        def beep(idx):
            tones = state["tones"]
            if tones is None:
                return
            buf = tones[idx % len(tones)]
            t0 = time.ticks_us()
            try:
                tx.write(buf)
            except Exception:
                return
            dt = time.ticks_diff(time.ticks_us(), t0)
            if dt > state["write_max"]:
                state["write_max"] = dt
                # 这段落在 LVGL 事件回调里，超过一帧就是按键卡顿
                print("[stab] beep write %.1f ms (%d B)"
                      % (dt / 1000.0, len(buf)))

        print("[stab] music box ready: %d notes, %dHz volume 70%%"
              % (len(NOTE_HZ), TONE_RATE))
        return beep, warm, True
    except Exception as e:
        print("[stab] audio disabled: %s" % e)

        def beep(idx):
            pass

        def warm():
            pass

        return beep, warm, False


def _init_adc():
    try:
        from machine import ADC, Pin

        adc = ADC(Pin(ADC_PIN))
        adc.atten(ADC.ATTN_11DB)
        print("[stab] ADC GPIO%d ready" % ADC_PIN)
        return adc
    except Exception as e:
        print("[stab] ADC disabled: %s" % e)
        return None


def _read_vbat(adc):
    """读电池电压。实测 ADC 单次 0.15ms，但原来插了 3 次 sleep_ms(2)
    硬阻塞 6ms，是每 500ms 卡一下的次要原因，全部去掉。"""
    if adc is None:
        return -1.0
    try:
        u = 0
        for _ in range(4):
            u += adc.read_uv()
        return u / 4.0 / 1000000.0 * RATIO
    except Exception:
        return -1.0


def _flash_info():
    """⚠️ 返回值一定要缓存着用：os.statvfs 在 LittleFS 上要 193ms。"""
    try:
        v = os.statvfs("/")
        total = v[1] * v[2]
        free = v[1] * v[4]
        used_pct = (total - free) * 100 // total if total else 0
        return used_pct, free // 1024
    except Exception:
        return -1, -1


def _probe_read():
    """实验用：三种读路径各测一次，打印耗时。
    小文件 open/read/close、大文件整体读、目录列举。"""
    out = []

    t0 = time.ticks_us()
    try:
        with open("/touch_calib.json", "rb") as f:
            n = len(f.read())
        out.append("cfg%d=%.1f" % (n, time.ticks_diff(time.ticks_us(), t0) / 1000.0))
    except OSError:
        out.append("cfgERR")

    t0 = time.ticks_us()
    try:
        with open("/stability.log", "rb") as f:
            n = len(f.read())
        out.append("log%d=%.1f" % (n, time.ticks_diff(time.ticks_us(), t0) / 1000.0))
    except OSError:
        out.append("logERR")

    t0 = time.ticks_us()
    try:
        n = len(os.listdir("/"))
        out.append("ls%d=%.1f" % (n, time.ticks_diff(time.ticks_us(), t0) / 1000.0))
    except OSError:
        out.append("lsERR")

    print("[read]", " ".join(out))


# ---------------------------------------------------------------- 界面
def _build(scr):
    scr.set_style_bg_color(lv.color_hex(BG), 0)
    w = {}

    # ---- 最外围仪表盘：半径 350，圆心 400,400 ----
    arc = lv.arc(scr)
    arc.set_pos(50, 50)
    arc.set_size(700, 700)
    arc.set_range(0, 100)
    arc.set_start_angle(135)
    arc.set_end_angle(405)
    arc.set_value(0)
    try:
        arc.set_style_arc_width(14, lv.PART.MAIN)
        arc.set_style_arc_color(lv.color_hex(0x142C3E), lv.PART.MAIN)
        arc.set_style_arc_width(14, lv.PART.INDICATOR)
        arc.set_style_arc_color(lv.color_hex(ORANGE), lv.PART.INDICATOR)
        arc.set_style_arc_rounded(True, lv.PART.INDICATOR)
    except Exception:
        pass

    scale = lv.scale(scr)
    scale.set_pos(50, 50)
    scale.set_size(700, 700)
    scale.set_mode(lv.scale.MODE.ROUND_INNER)
    scale.set_total_tick_count(21)
    scale.set_major_tick_every(5)
    scale.set_label_show(False)
    scale.set_range(0, 100)
    scale.set_angle_range(270)
    # 要和 arc 的 135°→405° 完全重合。LVGL 的 0° 在 3 点方向、顺时针为正，
    # 所以起点角就是 rotation=135。写成 -135 会让刻度整体偏 180°。
    scale.set_rotation(135)

    # 指针已移除。实测 lv.line 指针一移动，脏区是「两端点外接矩形」，
    # 会迫使下层 arc 环整块重新光栅化：完整盘 32.5ms → 无指针 11.5ms。
    # 外圈 INDICATOR 弧段本身就是指示，配合中心大数字更干净。
    w["arc"] = arc
    w["scale"] = scale

    # ---- 中心数值 / 单位 / 峰值 ----
    # 64px 位图字体，行高约 78，框高给 80 免得上下被裁。
    gval = _txt(scr, "00", 310, 262, 180, 80, WHITE, _load_num_font(),
                lv.TEXT_ALIGN.CENTER)
    w["gval"] = gval
    w["gunit"] = _txt(scr, "SYSTEM LOAD", 240, 392, 320, 22, DIM, F14,
                      lv.TEXT_ALIGN.CENTER)
    w["gpeak"] = _txt(scr, "PEAK 00 / 100", 240, 416, 320, 20, DIMMER, F14,
                      lv.TEXT_ALIGN.CENTER)

    # ---- 左右 HUD ----
    w["hud_fps"] = _txt(scr, "REFRESH", 205, 155, 150, 22, DIM, F14)
    w["hud_fps_v"] = _txt(scr, "-- FPS", 205, 178, 150, 34, WHITE, F24)
    w["hud_heap"] = _txt(scr, "HEAP USED", 205, 222, 150, 22, DIM, F14)
    w["hud_heap_v"] = _txt(scr, "-- KB", 205, 245, 150, 34, WHITE, F24)
    w["hud_cpu"] = _txt(scr, "CPU LOAD", 262, 289, 93, 22, DIM, F14)
    w["hud_cpu_v"] = _txt(scr, "-- %", 262, 312, 93, 34, CYAN, F24)

    w["hud_flash"] = _txt(scr, "FLASH USED", 445, 155, 150, 22, DIM, F14,
                          lv.TEXT_ALIGN.RIGHT)
    w["hud_flash_v"] = _txt(scr, "-- %", 445, 178, 150, 34, WHITE, F24,
                            lv.TEXT_ALIGN.RIGHT)
    w["hud_up"] = _txt(scr, "UPTIME", 445, 222, 150, 22, DIM, F14,
                       lv.TEXT_ALIGN.RIGHT)
    w["hud_up_v"] = _txt(scr, "00:00:00", 445, 245, 150, 34, GREEN, F24,
                         lv.TEXT_ALIGN.RIGHT)
    w["hud_gfx"] = _txt(scr, "GFX LOAD", 445, 289, 93, 22, DIM, F14,
                        lv.TEXT_ALIGN.RIGHT)
    w["hud_gfx_v"] = _txt(scr, "-- %", 445, 312, 93, 34, PINK, F24,
                          lv.TEXT_ALIGN.RIGHT)

    # ---- 中部左列：MODE 下拉 + SENSOR 复选 ----
    _txt(scr, "MODE", 146, 292, 100, 18, DIMMER, F14)
    dd = lv.dropdown(scr)
    dd.set_pos(146, 312)
    dd.set_size(110, 34)
    dd.set_options("AUTO\nMANUAL\nANALOG")
    dd.set_selected(0)
    try:
        dd.set_style_bg_color(lv.color_hex(PANEL), 0)
        dd.set_style_border_color(lv.color_hex(CYAN), 0)
        dd.set_style_border_width(1, 0)
    except Exception:
        pass
    w["dd"] = dd

    _txt(scr, "SENSOR", 146, 362, 100, 18, DIMMER, F14)
    cb = lv.checkbox(scr)
    cb.set_pos(146, 382)
    cb.set_text("ENABLE")
    cb.set_style_text_color(lv.color_hex(WHITE), 0)
    _state_set(cb, True)
    w["cb"] = cb

    # ---- 中部右列：POWER 开关 + BRIGHTNESS 滑条 ----
    _txt(scr, "POWER", 548, 292, 106, 18, DIMMER, F14, lv.TEXT_ALIGN.RIGHT)
    sw = lv.switch(scr)
    sw.set_pos(602, 314)
    sw.set_size(52, 28)
    _state_set(sw, True)
    w["sw"] = sw

    _txt(scr, "BRIGHTNESS", 548, 362, 106, 18, DIMMER, F14,
         lv.TEXT_ALIGN.RIGHT)
    sld = lv.slider(scr)
    sld.set_pos(548, 384)
    sld.set_size(106, 22)
    sld.set_range(5, 100)
    sld.set_value(65, 0)
    try:
        sld.set_style_bg_color(lv.color_hex(PANEL), 0)
    except Exception:
        pass
    w["sld"] = sld

    # ---- 波形：按键上方 ----
    wp = lv.obj(scr)
    wp.set_pos(160, 442)
    wp.set_size(480, 100)
    wp.set_style_bg_color(lv.color_hex(0x061420), 0)
    wp.set_style_bg_opa(200, 0)
    wp.set_style_border_width(1, 0)
    wp.set_style_border_color(lv.color_hex(CYAN), 0)
    wp.set_style_radius(6, 0)
    wave = lv.line(wp)
    wave.set_pos(6, 6)
    wave.set_size(WAVE_W, WAVE_H)
    pts = [lv.point_precise_t() for _ in range(WAVE_N)]
    for i, p in enumerate(pts):
        p.x = int(i * WAVE_W / (WAVE_N - 1))
        p.y = WAVE_H // 2
    wave.set_points(pts, WAVE_N)
    try:
        wave.set_style_line_width(3, 0)
        wave.set_style_line_color(lv.color_hex(GREEN), 0)
    except Exception:
        pass
    w["wave"] = wave
    w["wave_pts"] = pts
    w["wave_live"] = _txt(scr, "SIGNAL / LIVE WAVEFORM", 160, 418, 360, 20,
                          DIM, F14)

    # ---- 6 键八音盒：水平排列 ----
    btns = []
    for i in range(6):
        b = lv.button(scr)
        b.set_pos(198 + i * 69, 562)
        b.set_size(60, 64)
        b.set_style_bg_color(lv.color_hex(PANEL), 0)
        b.set_style_bg_opa(220, 0)
        b.set_style_border_width(1, 0)
        b.set_style_border_color(lv.color_hex(CYAN), 0)
        b.set_style_radius(9, 0)
        b.set_style_pad_all(0, 0)
        _center(b, NOTE_NAMES[i], NOTE_COLORS[i], F24)
        btns.append(b)
    w["btns"] = btns

    # ---- 底部状态栏 ----
    w["st_vbat"] = _txt(scr, "VBAT -- V", 195, 660, 100, 20, DIM, F14)
    w["st_key"] = _txt(scr, "KEY 000", 300, 660, 90, 20, DIM, F14)
    w["st_loop"] = _txt(scr, "LOOP 0/s", 400, 660, 100, 20, DIM, F14)
    w["st_gc"] = _txt(scr, "GC 15s", 505, 660, 100, 20, DIM, F14)

    return w


# ---------------------------------------------------------------- 主循环
def run():
    t_boot = time.ticks_ms()
    display.init(touch=True)
    scr = lv.screen_active()
    w = _build(scr)
    print("[stab] ui build %d ms" % time.ticks_diff(time.ticks_ms(), t_boot))

    # 先把界面推上屏，再做音频音色相关的 I/O。
    # 反过来会让用户看着启动动画结束后黑屏等待。
    lv.timer_handler()

    beep, audio_warm, audio_ok = _init_audio()
    adc = _init_adc()
    audio_warm()
    print("[stab] ready in %d ms" % time.ticks_diff(time.ticks_ms(), t_boot))

    s = {
        "refr": 0, "loop": 0, "fps": 0, "loophz": 0,
        "presses": 0, "last": "--", "peak": 0, "phase": 0, "vbat": -1.0,
        "busy_us": 0, "render_us": 0, "render_max": 0, "spikes": 0,
        "fill_us": 0, "fill_n": 0, "hud_us": 0, "hud_n": 0,
        "p_rend_us": 0, "p_rend_n": 0, "p_refr": 0,
        "beep_tested": 0, "cpu": 0, "gfx": 0,
        "flash_pct": -1, "flash_free": -1, "flash_due": True, "log_lines": 0,
        "t_anim": time.ticks_ms(), "t_hud": time.ticks_ms(),
        "t_flash": time.ticks_ms(), "t_fps": time.ticks_ms(),
        "t_log": time.ticks_ms(), "t_file": time.ticks_ms(),
        "t_read": time.ticks_ms(),
        "t_nvs": time.ticks_ms(), "nvs_cnt": 0,
        "start": time.ticks_ms(),
    }

    # 实验：NVS 句柄（独立命名空间，不碰用户参数）
    try:
        nvs = esp32.NVS("stabbench")
    except Exception as e:
        nvs = None
        print("[nvs] init fail %s" % e)

    # 文本缓存：set_text 相同内容 LVGL 仍会 invalidate 一次，
    # 而 HUD 的 10 个 label 分散在整屏，脏区一合并就是大面积重绘。
    # 只写真正变化的那几个，能省掉大部分无效重绘。
    shown = {}

    def _put(key, text):
        if shown.get(key) == text:
            return
        shown[key] = text
        w[key].set_text(text)

    # 真实显示刷新率：统计 LVGL REFR_READY
    try:
        disp = lv.display_get_default()

        def _on_refr(e):
            s["refr"] += 1
            s["p_refr"] += 1

        disp.add_event_cb(_on_refr, lv.EVENT.REFR_READY, None)
        print("[stab] refresh counter attached")
    except Exception as e:
        print("[stab] refresh counter unavailable: %s" % e)

    print("[stab] refr timer %s" % _set_refr_period(REFR_MS))

    # 亮度滑条：仅用户操作时触发
    def _on_bright(e):
        v = w["sld"].get_value()
        display.brightness(v)

    w["sld"].add_event_cb(_on_bright, lv.EVENT.VALUE_CHANGED, None)

    # 6 个音键：仅点击触发发声，不自动演示
    for i, b in enumerate(w["btns"]):
        def _on_btn(e, idx=i):
            s["presses"] += 1
            s["last"] = NOTE_NAMES[idx]
            beep(idx)

        b.add_event_cb(_on_btn, lv.EVENT.CLICKED, None)

    print("[stab] running: gauge+wave %dHz, audio=%s"
          % (1000 // ANIM_MS, audio_ok))
    print("[stab] center font %s, gauge every %d ticks"
          % (_num_font["name"] or F_BIG_NAME, GAUGE_EVERY))
    print("[stab] keys: %s" % " ".join(NOTE_NAMES))

    # ---- 堆信息（GC 走 MicroPython 自动策略，不干预）----
    print("[stab] heap total=%dK alloc=%dK thr=%s"
          % ((gc.mem_alloc() + gc.mem_free()) // 1024,
             gc.mem_alloc() // 1024, gc.threshold()))

    while True:
        busy_t0 = time.ticks_us()
        lv.timer_handler()
        render_us = time.ticks_diff(time.ticks_us(), busy_t0)
        s["render_us"] += render_us
        s["p_rend_us"] += render_us        # 10 秒窗口累计，供 [prof] 用
        s["p_rend_n"] += 1
        if render_us > s["render_max"]:
            s["render_max"] = render_us
        if render_us > SPIKE_US:
            s["spikes"] += 1
        s["loop"] += 1
        now = time.ticks_ms()

        if s["beep_tested"] < len(BEEP_SELFTEST_MS) and \
                time.ticks_diff(now, s["start"]) >= \
                BEEP_SELFTEST_MS[s["beep_tested"]]:
            idx = s["beep_tested"]
            s["beep_tested"] += 1
            beep(idx)                     # 看 beep write 日志

        # ---- 仪表盘 + 波形（自动刷新）----
        if time.ticks_diff(now, s["t_anim"]) >= ANIM_MS:
            s["t_anim"] = now
            s["phase"] += 1
            ph = s["phase"]
            t_fill = time.ticks_us()          # 数据填充计时起点
            # 大仪表盘降频：面积 700x700，每帧全量重绘代价高
            if ph % GAUGE_EVERY == 0:
                v = int(50 + 48 * math.sin(ph * 0.09))
                s["peak"] = max(s["peak"], v)
                try:
                    w["arc"].set_value(v)
                    w["gval"].set_text(VAL_TXT[v])
                    w["gpeak"].set_text(PEAK_TXT[s["peak"]])
                except Exception:
                    pass
            pts = w["wave_pts"]
            for i, p in enumerate(pts):
                p.y = int(WAVE_H / 2 + math.sin((i + ph) * 0.34)
                         * (26 + 10 * math.sin(ph * 0.05)))
            try:
                w["wave"].set_points(pts, WAVE_N)
            except Exception:
                pass
            s["fill_us"] += time.ticks_diff(time.ticks_us(), t_fill)
            s["fill_n"] += 1

        # ---- 每秒结算刷新率 / CPU 忙时 / 渲染占比 ----
        # CPU：主循环里除 sleep_ms(1) 之外都在干活，用忙时/墙钟估算占用率。
        # 渲染占比：lv.timer_handler() 耗时占窗口的比例（本板无独立 GPU，
        # LVGL 是 CPU 软件光栅化 + DMA flush，这个数等价于图形负载）。
        s["busy_us"] += time.ticks_diff(time.ticks_us(), busy_t0)
        if time.ticks_diff(now, s["t_fps"]) >= 1000:
            dt = time.ticks_diff(now, s["t_fps"])
            s["t_fps"] = now
            s["fps"] = s["refr"] * 1000 // max(1, dt)
            s["loophz"] = s["loop"] * 1000 // max(1, dt)
            # busy_us / (dt_ms * 1000us) * 100 = busy_us // dt_ms // 10
            s["cpu"] = min(100, s["busy_us"] // max(1, dt) // 10)
            s["gfx"] = min(100, s["render_us"] // max(1, dt) // 10)
            s["refr"] = 0
            s["loop"] = 0
            s["busy_us"] = 0
            s["render_us"] = 0

        # ---- HUD / 状态栏参数（自动刷新）----
        if time.ticks_diff(now, s["t_hud"]) >= HUD_MS:
            s["t_hud"] = now
            t_hud = time.ticks_us()
            s["vbat"] = _read_vbat(adc)          # 0.6ms
            alloc = gc.mem_alloc()               # 0.7ms
            up = time.ticks_diff(now, s["start"]) // 1000

            # 存储占用：只在需要时才真的 statvfs（193ms，很贵）
            if s["flash_due"] or \
                    time.ticks_diff(now, s["t_flash"]) >= FLASH_MS:
                s["t_flash"] = now
                s["flash_due"] = False
                s["flash_pct"], s["flash_free"] = _flash_info()

            _put("hud_fps_v", "%d FPS" % s["fps"])
            _put("hud_heap_v", "%d KB" % (alloc // 1024))
            _put("hud_cpu_v", "%d %%" % s["cpu"])
            _put("hud_flash_v", "%d %%" % s["flash_pct"])
            _put("hud_up_v", _hms(up))
            _put("hud_gfx_v", "%d %%" % s["gfx"])
            _put("st_vbat", "VBAT %.2f V" % s["vbat"]
                 if s["vbat"] > 0 else "VBAT -- V")
            _put("st_key", "KEY %03d" % s["presses"])
            _put("st_loop", "LOOP %d/s" % s["loophz"])
            s["hud_us"] += time.ticks_diff(time.ticks_us(), t_hud)
            s["hud_n"] += 1

        # ---- 串口 / 文件日志 ----
        if time.ticks_diff(now, s["t_log"]) >= LOG_MS:
            s["t_log"] = now
            # 不在这里调 statvfs，直接用 HUD 缓存值
            alloc = gc.mem_alloc()
            up = time.ticks_diff(now, s["start"]) // 1000

            # 分项耗时（10 秒窗口累计，次数是窗口内总次数不是每秒）：
            #   fill  = Python 侧算值 + set_text/set_points
            #   hud   = HUD 那 10 个 label 的取值与赋值
            #   render= 每次 lv.timer_handler()，多数是空转
            #   perfr = 每次「有效刷新」（REFR_READY）摊到的渲染时间
            fill_ms = s["fill_us"] / 1000.0 / max(1, s["fill_n"])
            hud_ms = s["hud_us"] / 1000.0 / max(1, s["hud_n"])
            rend_ms = s["p_rend_us"] / 1000.0 / max(1, s["p_rend_n"])
            perfr_ms = s["p_rend_us"] / 1000.0 / max(1, s["p_refr"])
            frame_ms = fill_ms + perfr_ms
            print("[prof] 10s: fill=%.2fms x%d  hud=%.2fms x%d  "
                  "render=%.2fms x%d  refr=%d  perfr=%.2fms  "
                  "frame=%.2fms  cap=%.1ffps"
                  % (fill_ms, s["fill_n"], hud_ms, s["hud_n"],
                     rend_ms, s["p_rend_n"], s["p_refr"], perfr_ms,
                     frame_ms, 1000.0 / frame_ms if frame_ms > 0 else 0))
            s["fill_us"] = 0
            s["fill_n"] = 0
            s["hud_us"] = 0
            s["hud_n"] = 0
            s["p_rend_us"] = 0
            s["p_rend_n"] = 0
            s["p_refr"] = 0
            msg = ("[stab] up=%s fps=%d cpu=%d%% gfx=%d%% loop=%d/s "
                   "heap=%dK flash=%d%% free=%dK vbat=%.2f btn=%d last=%s "
                   "rmax=%.1fms spikes=%d"
                   % (_hms(up), s["fps"], s["cpu"], s["gfx"], s["loophz"],
                      alloc // 1024, s["flash_pct"], s["flash_free"],
                      s["vbat"], s["presses"], s["last"],
                      s["render_max"] / 1000.0, s["spikes"]))
            s["render_max"] = 0
            s["spikes"] = 0
            print(msg)
            if time.ticks_diff(now, s["t_file"]) >= FILE_LOG_MS:
                s["t_file"] = now
                t0 = time.ticks_us()
                try:
                    s["log_lines"] += 1
                    mode = "w" if s["log_lines"] > LOG_LINES_MAX else "a"
                    if mode == "w":
                        s["log_lines"] = 1
                    with open("/stability.log", mode) as f:
                        f.write(msg + "\n")
                    # 不要在这里置 flash_due：写文件后紧跟 statvfs(193ms)
                    # 会叠出一次长阻塞，和整分钟闪屏同步。
                    print("[stab] log write %.1f ms (%s)"
                          % (time.ticks_diff(time.ticks_us(), t0) / 1000.0,
                             mode))
                except Exception as e:
                    print("[stab] log write failed: %s" % e)

        # ---- 实验：NVS commit 探针（对比 LittleFS，判断是否所有 flash 写都闪）----
        if time.ticks_diff(now, s["t_nvs"]) >= NVS_PROBE_MS:
            s["t_nvs"] = now
            try:
                t0 = time.ticks_us()
                s["nvs_cnt"] += 1
                nvs.set_i32("cnt", s["nvs_cnt"])
                nvs.commit()
                print("[nvs] commit %.1f ms" %
                      (time.ticks_diff(time.ticks_us(), t0) / 1000.0))
            except Exception as e:
                print("[nvs] fail %s" % e)

        # ---- 实验：文件读取探针（5 秒一次）----
        if time.ticks_diff(now, s["t_read"]) >= READ_PROBE_MS:
            s["t_read"] = now
            _probe_read()

        # 让出 1ms 给 IDF 的 WiFi/IDLE 任务，别用 5ms：
        # 30Hz 时这 5ms 藏在空闲间隙里没人察觉，刷新周期压到 16ms 后
        # 它就直接计入每帧（16.6+5=21.6ms → 46fps 封顶），实测是 60Hz
        # 跑不到 60 的主因。
        time.sleep_ms(1)
