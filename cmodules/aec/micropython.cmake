# aec —— esp-sr 纯 AEC 的 MicroPython 封装
#
# esp-sr 组件由 CI 在 ports/esp32/main/idf_component.yml 中声明，
# 组件管理器自动拉到 managed_components/espressif__esp-sr。
# main 组件的 REQUIRES 已由 CI 注入 espressif__esp-sr。

add_library(usermod_aec INTERFACE)

target_sources(usermod_aec INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mod_aec.c
)

target_include_directories(usermod_aec INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}
)

target_link_libraries(usermod INTERFACE usermod_aec)

message(STATUS "aec: esp-sr AEC 模块已启用")
