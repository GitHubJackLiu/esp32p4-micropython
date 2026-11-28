# 自研模块放这里

`src/lib/` 下的 `.py` 会：

1. 被 `tools/deploy.py` 同步到设备的 `:lib/` 目录
2. 在阶段 B（CI 自编译固件）时作为 **frozen 模块** 编进固件，省 RAM、加快导入

写模块时注意：
- 不要 import 主机侧库（`pathlib`、`requests` 等），设备上没有
- 优先用 `machine` / `time` / `struct` / `array`
- 能用 `const()` 的常量就用，减少 RAM 占用
- 模块顶层不要有耗时初始化，放到函数里惰性执行
