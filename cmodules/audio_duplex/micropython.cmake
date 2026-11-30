# audio_duplex —— 全双工 I2S C 模块
#
# 不依赖额外 IDF 组件：driver/i2s_std.h 与 i2s_tdm.h 已由 MicroPython 的
# main 组件 REQUIRES 里的 driver 提供（machine_i2s.c 也在用 i2s_std.h）。

add_library(usermod_audio_duplex INTERFACE)

target_sources(usermod_audio_duplex INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mod_audio_duplex.c
)

target_include_directories(usermod_audio_duplex INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}
)

target_link_libraries(usermod INTERFACE usermod_audio_duplex)

message(STATUS "audio_duplex: 全双工 I2S (TX std + RX TDM4) 已启用")
