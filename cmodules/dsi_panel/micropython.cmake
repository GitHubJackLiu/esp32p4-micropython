# dsi_panel —— ESP32-P4 MIPI-DSI 面板驱动（MicroPython USER_C_MODULES）
#
# 【关于 esp_lcd / esp_ldo 依赖】
# MicroPython 的 main 组件 REQUIRES 列表里没有这两个组件：
#   app_update bootloader_support bt driver esp_adc ... usb vfs
# 直接 include <esp_lcd_mipi_dsi.h> 会 fatal error: No such file or directory。
#
# 曾尝试在这里 list(APPEND IDF_COMPONENTS esp_lcd esp_ldo)，**实测不生效**：
# 该变量在本文件被 include 时尚未定义，后续 register 拿不到。
#
# 现方案：由 CI（.github/workflows/firmware.yml「注入 IDF 组件依赖」步骤）
# 直接改 ports/esp32/esp32_common.cmake，把两个组件塞进 REQUIRES。
# 若将来改成自定义 board 方式构建，这段 patch 要一并迁走。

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
