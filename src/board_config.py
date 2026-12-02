"""板级引脚与外设配置 —— 唯一事实来源。

数据来源：referCode/managed_components/waveshare__esp32_p4_wifi6_touch_lcd_xc
         + referCode/sdkconfig + referCode/main/main.c

约定：引脚号写芯片 GPIO 编号，不是板上丝印（MicroPython 约定）。
"""

BOARD_NAME = "Waveshare ESP32-P4-WIFI6-Touch-LCD (3.4in 800x800 JD9365)"

# ============================================================
# 显示：MIPI-DSI，2 lane @1500Mbps，DPI 80MHz，RGB565
# 注意：MicroPython 官方固件没有 DSI 驱动，见 docs/PORTING.md
# ============================================================
DISPLAY = {
    "bus": "mipi-dsi",
    "driver_ic": "JD9365",
    "width": 800,
    "height": 800,
    "lane_num": 2,
    "lane_bitrate_mbps": 1500,
    "dpi_clock_mhz": 80,
    "color_format": "RGB565",
    "reset": 27,              # BSP_LCD_RST
    "backlight": 26,          # BSP_LCD_BACKLIGHT，PWM 调光
    "backlight_pwm_hz": 5000,
    "backlight_pwm_bits": 10,
    "backlight_active_low": True,   # BSP 用 LEDC output_invert=1；C 模块内部已处理极性
    "backlight_ledc_chan": 7,       # C 模块固定用 LEDC ch7/timer3，避开 machine.PWM 默认从 ch0 分配
    "mipi_phy_ldo_chan": 3,   # LDO_VO3 → VDD_MIPI_DPHY
    "mipi_phy_ldo_mv": 2500,
    "timing": {
        "hsync_back_porch": 20,
        "hsync_pulse_width": 20,
        "hsync_front_porch": 40,
        "vsync_back_porch": 12,
        "vsync_pulse_width": 4,
        "vsync_front_porch": 24,
    },
}

# ============================================================
# 触摸：GT911，I2C 从机
# 地址取决于上电时 INT 电平：0x5D（浮空/高）或 0x14（拉低）
# ============================================================
TOUCH = {
    "chip": "GT911",
    "i2c_addr": (0x5D, 0x14),
    "reset": 23,               # BSP_LCD_TOUCH_RST
    "int": None,               # BSP_LCD_TOUCH_INT = NC，只能轮询
    "width": 800,
    "height": 800,
}

# ============================================================
# I2C 总线
#   主总线 8/7    板载器件：GT911 / ES8311 / ES7210
#   辅助总线 30/31 RTC(BQ32002) + 充电(IP2369)，来源 referCode 的独立总线
#                  本板当前未装配 → 见 RTC / CHARGER 的 installed 标记
# ============================================================
I2C_BUS = [
    {"id": 0, "scl": 8, "sda": 7, "freq": 400_000},
]

I2C_BUS_AUX = {"id": 1, "scl": 30, "sda": 31, "freq": 100_000}

# 主总线上应能扫到的器件
I2C_DEVICES = {
    "es8311": 0x18,   # 音频 DAC/ADC（扬声器侧）
    "es7210": 0x40,   # 麦克风 ADC
    "gt911": 0x5D,    # 触摸（另一地址 0x14）
}

# ============================================================
# 音频：ES8311（DAC，扬声器）+ ES7210（ADC，麦克风），I2S 全双工
# ============================================================
I2S_AUDIO = {
    "id": 0,
    "mclk": 13,
    "bclk": 12,
    "lrck": 10,
    "dout": 9,     # P4 → ES8311 SDIN
    "din": 11,     # ES7210 SDOUT → P4
    "pa_enable": 53,   # 功放使能，高有效
    "dac": "ES8311",
    "adc": "ES7210",
}

# ============================================================
# TF 卡：SDMMC slot 0（IOMUX 固定引脚）4-bit
# 供电：GPIO45 -> AO3401（P 沟道 MOS）开关卡座 VDD，低电平导通。
#       不驱动时引脚高阻，靠栅极下拉也是导通（实测吞吐相同），
#       但要断电复位卡就必须显式控制，所以由 lib/sdcard.py 接管。
# 速度：MUST 用 128B 对齐缓冲，否则驱动退化成单扇区事务，
#       40 MHz 下 11.8 MB/s -> 1.35 MB/s（见 docs/DEVGUIDE.md §9.6）
# ============================================================
SDCARD = {
    "slot": 0,
    "width": 4,
    "freq": 40_000_000,   # = SDMMC_FREQ_HIGHSPEED；实测 40M 下 16.7 MB/s 裸块读
    "sck": 43,
    "cmd": 44,
    "data": (39, 40, 41, 42),
    "pwr": 45,            # AO3401 栅极，低=导通
    "pwr_active_low": True,
    "ldo": 4,             # P4 内部 LDO_VO4 提供卡座 IO 电源（BSP 同款）
    "mount": "/sd",
    # 固件已修（patches/fix_sd_alignment.py）：未对齐缓冲由 32KB 内部
    # DMA 缓冲分块中转，应用层不再需要自己找对齐起点。
    # 仅当换回未打补丁的固件时才需要置 True。
    "align_probe": False,
}

# ============================================================
# RS485（原工程业务链路，保留为通用 UART 能力）
# 原实现：UART 半双工 UART_MODE_RS485_HALF_DUPLEX，TX=5 RX=4
# ============================================================
RS485 = {
    "uart_id": 1,
    "tx": 5,
    "rx": 4,
    "baud": 9600,
    "de_pin": None,   # 原工程用 P4 硬件半双工，无独立 DE；如需软件 DE 待补
}

# ============================================================
# 电源管理：自锁 + 电源键
# ============================================================
POWER = {
    "ctrl": 46,       # POWER_CTRL_GPIO，拉高自锁，拉低断电
    "key": 49,        # POWER_KEY_GPIO，低有效（上拉输入）
    "key_active_low": True,
}

# ============================================================
# RTC：BQ32002（外挂模块，走辅助 I2C 总线）
# 驱动已移植：src/lib/rtc/bq32002.py
# 本板暂未装配 → installed=False，main.py 会跳过扫描与初始化
# ============================================================
RTC = {
    "chip": "bq32002",
    "addr": 0x68,
    "bus": "aux",
    "installed": False,
}

# ============================================================
# 充电管理：IP2369（外挂模块，与 RTC 共用辅助总线）
# 驱动已移植：src/lib/power/ip2369.py
# 本板暂未装配 → installed=False
# ============================================================
CHARGER = {
    "chip": "ip2369",
    "addr": 0x75,          # 手册 8bit 0xEA/0xEB → 7bit 0x75
    "bus": "aux",
    "int_pin": 21,
    "bat_v_min": 7.00,     # 2S 锂电
    "bat_v_max": 8.38,
    "filter_window": 10,
    "installed": False,
}

# ============================================================
# 无线：P4 无射频，WiFi6 由外挂 ESP32-C6 提供（SDIO + esp_hosted）
# 固件必须是 PRE_REV3_C6_WIFI（原工程 rev 1.x 芯片）
# ============================================================
C6_WIFI_ENABLED = True

# ============================================================
# 业务相关（已在移植中剥离，此处仅备忘）
# ============================================================
# 已剥离：雨量计校准逻辑、echo_task 协议解析、auto_send_timer 定时上报、
#        nvs_save 参数持久化、ui-circle LVGL 界面
