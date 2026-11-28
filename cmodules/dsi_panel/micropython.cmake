# dsi_panel —— ESP32-P4 MIPI-DSI 面板驱动（MicroPython USER_C_MODULES）
#
# 【关键点】MicroPython 的 IDF_COMPONENTS 列表里**没有** esp_lcd / esp_ldo：
#   ... driver esp_adc esp_app_format ... usb vfs
# 直接 include <esp_lcd_mipi_dsi.h> 会链接失败。
#
# 可行做法：本文件由 py/usermod.cmake 加载，而它执行时 IDF_COMPONENTS 尚未定义
# （定义在 esp32_common.cmake 靠后的 list(APPEND IDF_COMPONENTS ...) 里）。
# 这里先 append，随后的官方 append 会继续追加，最终
# idf_component_register(REQUIRES ${IDF_COMPONENTS}) 就会带上这两个组件。
# 若某天 MicroPython 调整了加载顺序导致失效，症状是 esp_lcd_* 符号 undefined。

list(APPEND IDF_COMPONENTS esp_lcd esp_ldo)

add_library(usermod_dsi_panel INTERFACE)

target_sources(usermod_dsi_panel INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mod_dsi_panel.c
    ${CMAKE_CURRENT_LIST_DIR}/jd9365/esp_lcd_jd9365.c
)

target_include_directories(usermod_dsi_panel INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}
    ${CMAKE_CURRENT_LIST_DIR}/jd9365/include
)

target_link_libraries(usermod INTERFACE usermod_dsi_panel)
