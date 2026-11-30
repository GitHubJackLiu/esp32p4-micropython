"""GPIO22 电池电压监测 —— 10K/5.1K 分压采样，屏幕实时显示。

硬件：
    电池正极 --[10K]-- GPIO22 --[5.1K]-- GND
    GPIO22 测的是 5.1K 的对地电压，电池电压 = V_adc * (10 + 5.1) / 5.1。

换算：
    machine.ADC.read_uv() 返回微伏，固件已按衰减档位校准，直接除以 1e6 得伏特。
    分压比 2.9608，8.4V 电池 -> ADC 端约 2.84V，在 3.3V 安全范围内。

用法：
    import voltage_monitor
    voltage_monitor.run()        # 无限循环，Ctrl-C 退出
"""
import time

PIN = 22
R_TOP = 10000.0
R_BOTTOM = 5100.0
RATIO = (R_TOP + R_BOTTOM) / R_BOTTOM  # 2.9608
SAMPLES = 8          # 每次显示的采样次数
SAMPLE_DELAY_MS = 5  # 采样间隔
REFRESH_MS = 400     # 屏幕刷新间隔

FONT_PATH = "/fonts/volt36.bin"


def read_battery(adc):
    """返回 (电池电压 V, ADC 端电压 V)。多次采样取平均，抑制抖动。"""
    total = 0
    for _ in range(SAMPLES):
        total += adc.read_uv()
        time.sleep_ms(SAMPLE_DELAY_MS)
    adc_v = total / SAMPLES / 1000000.0
    return adc_v * RATIO, adc_v


def run():
    from machine import Pin, ADC
    import display
    import lvgl as lv

    # main.py 在 splash 之前已完成 display.init()，这里复用，避免重建 LVGL。
    display.init(touch=False)

    adc = ADC(Pin(PIN))
    # 11dB 衰减覆盖到约 3.3V 满量程，ADC 端最高 2.84V，留有余量
    adc.atten(ADC.ATTN_11DB)

    scr = lv.screen_active()
    scr.set_style_bg_color(lv.color_hex(0x000000), 0)

    # 加载中文字体（含 电池电压 与数字）
    with open(FONT_PATH, "rb") as f:
        font_buf = f.read()
    font = lv.binfont_create_from_buffer(font_buf, len(font_buf))

    title = lv.label(scr)
    title.set_text("电池电压")
    title.set_style_text_font(font, 0)
    title.set_style_text_color(lv.color_hex(0x00D0FF), 0)
    title.set_style_text_align(lv.TEXT_ALIGN.CENTER, 0)
    title.set_width(800)
    title.set_y(280)

    value = lv.label(scr)
    value.set_style_text_font(font, 0)
    value.set_style_text_color(lv.color_hex(0x00FF88), 0)
    value.set_style_text_align(lv.TEXT_ALIGN.CENTER, 0)
    value.set_width(800)
    value.set_y(340)

    print("[volt] GPIO22 分压 %.4f, %d samples, %d ms refresh" % (
        RATIO, SAMPLES, REFRESH_MS))

    try:
        while True:
            batt, adc_v = read_battery(adc)
            value.set_text("%.2f V" % batt)
            print("[volt] batt=%.3fV adc=%.3fV" % (batt, adc_v))
            for _ in range(REFRESH_MS // 5):
                lv.timer_handler()
                time.sleep_ms(5)
    finally:
        adc.deinit()
