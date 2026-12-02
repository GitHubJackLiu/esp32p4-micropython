# boot.py - 每次上电 / 软复位执行（在冻结的 _boot.py 之后）
#
# 目的：重挂 LittleFS，换掉 MicroPython 的默认 cache 粒度。
#
# _boot.py 里是 vfs.mount(bdev, "/")，只传 1 个参数，走了
# readsize=32 / progsize=32 的默认值，cache_size = MIN(4096, 4*32) = 128 B。
# 实测（src/bench_lfs.py，COM3）：
#
#   cache 128 B : statvfs 212 ms, create50B avg 172 / max 1668 ms
#   cache 4 KB  : statvfs  22 ms, create50B avg  67 / max  159 ms
#
# 不做格式化、不迁移数据，磁盘格式不变。整段删掉即回退默认。

TUNED = True
READ_SIZE = 1024
PROG_SIZE = 1024
LOOKAHEAD = 256
MTIME = False           # 少一次 8 字节 attr 提交，约 20% 收益


def _remount(read_size, prog_size, lookahead, mtime):
    import vfs
    import esp32

    try:
        vfs.umount("/")
    except OSError:
        pass
    bdev = esp32.Partition.find(esp32.Partition.TYPE_DATA, label="vfs")[0]
    fs = vfs.VfsLfs2(bdev,
                     readsize=read_size,
                     progsize=prog_size,
                     lookahead=lookahead,
                     mtime=mtime)
    vfs.mount(fs, "/")


if TUNED:
    try:
        _remount(READ_SIZE, PROG_SIZE, LOOKAHEAD, MTIME)
        print("[boot] lfs tuned rs=%d ps=%d la=%d mtime=%s"
              % (READ_SIZE, PROG_SIZE, LOOKAHEAD, MTIME))
    except Exception as e:
        # 挂载失败必须立刻拉回默认，否则根文件系统没了，后续 import 全崩
        print("[boot] lfs tuned failed: %s" % e)
        try:
            _remount(32, 32, 32, True)
            print("[boot] lfs fallback to default")
        except Exception as e2:
            print("[boot] lfs FATAL %s / %s" % (e, e2))
