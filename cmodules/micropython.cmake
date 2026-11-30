# 所有自研 / 第三方 MicroPython C 模块的统一入口。
#
# 【为什么要有这个文件】
# MicroPython 的 ports/esp32/Makefile 里：
#     CMAKE_ARGS += -DUSER_C_MODULES=${USER_C_MODULES}
# 这个展开**没有加引号**，且直接进 shell 命令行。CMake 的多值列表用分号分隔，
# 所以 USER_C_MODULES="a;b" 会被 shell 当成两条命令（`idf.py -DUSER_C_MODULES=a`
# 然后 `b build`），构建直接崩。
#
# 因此本项目只向 USER_C_MODULES 传**一个**目录（cmodules/），
# 由本文件按需 include 各个模块的 micropython.cmake。
#
# 【LVGL 绑定】
# lv_binding_micropython 不是本项目的一部分，CI 在构建前把它 clone 到
# cmodules/third_party/lv_binding_micropython（.gitignore 已排除）。
# 找不到时自动跳过，保证不装 LVGL 也能编出可用固件。
#
# 【顺序要求】
# 先算出 LVGL 是否存在并设置变量，再 include dsi_panel —— 因为 dsi_panel
# 的 cmake 要根据这些变量决定是否编译 LVGL 适配层、是否加 lvgl 头文件路径。
#
# 注意：include() 会更新 CMAKE_CURRENT_LIST_DIR 为被包含文件的目录，
# 所以绑定内部的相对路径逻辑不受影响。

set(LVGL_BINDING_DIR ${CMAKE_CURRENT_LIST_DIR}/third_party/lv_binding_micropython)

if(EXISTS ${LVGL_BINDING_DIR}/micropython.cmake)
    set(DSI_PANEL_WITH_LVGL 1)
    message(STATUS "cmodules: 检测到 LVGL 绑定 ${LVGL_BINDING_DIR}")
else()
    set(DSI_PANEL_WITH_LVGL 0)
    message(STATUS "cmodules: 未找到 LVGL 绑定，只编 dsi_panel")
endif()

include(${CMAKE_CURRENT_LIST_DIR}/dsi_panel/micropython.cmake)
include(${CMAKE_CURRENT_LIST_DIR}/audio_duplex/micropython.cmake)
include(${CMAKE_CURRENT_LIST_DIR}/aec/micropython.cmake)

if(DSI_PANEL_WITH_LVGL)
    # 默认 LV_CONF_PATH 由 mkrules_usermod.cmake 指向绑定自带的 lv_conf.h
    # （已确认：LV_COLOR_DEPTH=16 / LV_USE_OS=LV_OS_NONE /
    #   LV_USE_STDLIB_MALLOC=LV_STDLIB_MICROPYTHON，正好适配本项目）。
    include(${LVGL_BINDING_DIR}/micropython.cmake)

    # 关于 MicroPython 1.29 的 API 不兼容（mp_obj_int_to_bytes_impl 被移除）：
    # 不在 CMake 层修，而是由 CI 在构建前修补 binding 的 gen/gen_mpy.py。
    # 原因：lv_mp.c 会被编译两次（main 组件一次、项目可执行目标一次），
    # 而 set_source_files_properties / target_compile_options 都是目录或目标作用域，
    # 覆盖不全。改生成器模板则两条路径同时生效。
endif()
