# 本板只有一种变体：P4 rev1.x + 外挂 C6（实测 revision v1.0，必须 PRE_REV3，
# 否则默认变体要求 rev3.0+ 会静默不启动）。
list(APPEND SDKCONFIG_DEFAULTS
    boards/sdkconfig.p4_pre_rev3
    boards/sdkconfig.p4_wifi_common
    boards/sdkconfig.p4_wifi_c6
    # flash 模式/频率与分区表统一写在 sdkconfig.board 里（最后加载，优先级最高）
    boards/ESP32_P4_WS34/sdkconfig.board
)

list(APPEND MICROPY_DEF_BOARD
    MICROPY_HW_BOARD_NAME="Waveshare ESP32-P4-WIFI6-Touch-LCD 3.4in pre-rev3 C6"
    MICROPY_PY_NETWORK_WLAN=1
    MICROPY_PY_BLUETOOTH=1
)
