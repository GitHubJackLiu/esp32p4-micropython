// Waveshare ESP32-P4-WIFI6-Touch-LCD 3.4" 板级配置
//
// 内容与官方 ESP32_GENERIC_P4 的 mpconfigboard.h 一致：本板没有额外的
// 引脚/外设宏需要声明（显示屏与触摸由 usermod 的 dsi_panel + 纯 Python 驱动处理）。
// 板名由 mpconfigvariant_*.cmake 里的 MICROPY_DEF_BOARD 覆盖。
//
// 差异化配置在 sdkconfig.board（32 MiB flash + 4 MiB app 分区）。

#ifndef MICROPY_HW_BOARD_NAME
#define MICROPY_HW_BOARD_NAME "Waveshare ESP32-P4-WIFI6-Touch-LCD"
#endif

#ifndef MICROPY_HW_MCU_NAME
#define MICROPY_HW_MCU_NAME "ESP32-P4"
#endif

#define MICROPY_PY_ESPNOW                (0)

#define MICROPY_PY_MACHINE_SDCARD           (1)
#define MICROPY_HW_SDMMC_LDO_CHAN_ID        (4)

#ifndef USB_SERIAL_JTAG_PACKET_SZ_BYTES
#define USB_SERIAL_JTAG_PACKET_SZ_BYTES (64)
#endif

// 让 UART REPL 可用（本板用 USB-Serial/JTAG 直连，两个口都试得到）
#define MICROPY_HW_ENABLE_UART_REPL     (1)

#define MICROPY_PY_MACHINE_I2S          (1)

// 默认关 WiFi/BT，由 WIFI 变体打开
#ifndef MICROPY_PY_NETWORK_WLAN
#define MICROPY_PY_NETWORK_WLAN         (0)
#endif
#ifndef MICROPY_PY_BLUETOOTH
#define MICROPY_PY_BLUETOOTH            (0)
#endif
