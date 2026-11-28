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
    ${CMAKE_CURRENT_LIST_DIR}/lvgl_disp.c
)

target_include_directories(usermod_dsi_panel INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}
    ${CMAKE_CURRENT_LIST_DIR}/jd9365/include
)

# LVGL 适配层：只有绑定存在时才编译真实现（lvgl_disp.c 内部用
# #ifdef DSI_PANEL_WITH_LVGL 关掉，无条件编译是为了保证
# dsi_lvgl_deinit() 符号始终存在）。
# LVGL_BINDING_DIR 与 DSI_PANEL_WITH_LVGL 由上层 cmodules/micropython.cmake 设置。
if(DSI_PANEL_WITH_LVGL)
    target_compile_definitions(usermod_dsi_panel INTERFACE DSI_PANEL_WITH_LVGL=1)
    target_include_directories(usermod_dsi_panel INTERFACE ${LVGL_BINDING_DIR}/lvgl)
    message(STATUS "dsi_panel: 启用 LVGL 适配层（${LVGL_BINDING_DIR}/lvgl）")
else()
    message(STATUS "dsi_panel: 无 LVGL，仅编基础显示功能")
endif()

# esp_lcd_jd9365.c 在创建面板时会打印版本号，用的宏由组件管理器根据
# idf_component.yml 自动生成。我们是手动拷入源码，没有那套生成文件，
# 所以这里补上，否则编译报 ESP_LCD_JD9365_VER_* undeclared。
target_compile_definitions(usermod_dsi_panel INTERFACE
    ESP_LCD_JD9365_VER_MAJOR=1
    ESP_LCD_JD9365_VER_MINOR=0
    ESP_LCD_JD9365_VER_PATCH=0
)

target_link_libraries(usermod INTERFACE usermod_dsi_panel)
