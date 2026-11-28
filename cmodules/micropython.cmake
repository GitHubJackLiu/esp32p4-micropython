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
# 注意：include() 会更新 CMAKE_CURRENT_LIST_DIR 为被包含文件的目录，
# 所以绑定内部的相对路径逻辑不受影响。

include(${CMAKE_CURRENT_LIST_DIR}/dsi_panel/micropython.cmake)

set(LVGL_BINDING_DIR ${CMAKE_CURRENT_LIST_DIR}/third_party/lv_binding_micropython)

if(EXISTS ${LVGL_BINDING_DIR}/micropython.cmake)
    message(STATUS "cmodules: 载入 LVGL 绑定 ${LVGL_BINDING_DIR}")

    # 想在 binding 之外再加编译选项，可在这里用 -D 传入的 LV_CFLAGS 之外的方式补。
    # 默认 LV_CONF_PATH 由 mkrules_usermod.cmake 指向绑定自带的 lv_conf.h
    # （已确认：LV_COLOR_DEPTH=16 / LV_USE_OS=LV_OS_NONE /
    #   LV_USE_STDLIB_MALLOC=LV_STDLIB_MICROPYTHON，正好适配本项目）。
    include(${LVGL_BINDING_DIR}/micropython.cmake)

    # 兼容垫片：binding 仍在调用 MicroPython 1.29 已删除的
    # mp_obj_int_to_bytes_impl，用宏映射到新接口 mp_obj_int_to_bytes。
    # 详见 compat/lvgl_mp_compat.h。
    #
    # 只对生成的 lv_mp.c 生效（LV_MP 由 mkrules_usermod.cmake 定义）。
    # 不用 target_compile_options(usermod ...) 是因为那会把 py/obj.h 强行
    # 塞进 LVGL 自身的每个 .c，可能出现宏/类型冲突。
    if(DEFINED LV_MP AND EXISTS "${LV_MP}")
        set_source_files_properties("${LV_MP}" PROPERTIES
            COMPILE_OPTIONS "-include;${CMAKE_CURRENT_LIST_DIR}/compat/lvgl_mp_compat.h")
        message(STATUS "cmodules: 已为 ${LV_MP} 注入 lvgl_mp_compat.h")
    else()
        message(WARNING "cmodules: LV_MP 未定义，未注入兼容垫片（可能编译失败）")
    endif()
else()
    message(STATUS "cmodules: 未找到 LVGL 绑定，跳过（只编 dsi_panel）")
endif()
