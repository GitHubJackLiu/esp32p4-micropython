# bench_lfs.py - LittleFS 挂载参数对比：默认 cache 128B vs 大 cache
#
# 目的：验证「写 flash 阻塞 199ms」是 prog 次数放大，还是 4KB 擦除尖峰。
#
# 用法（设备停在 REPL，未跑 main.py）：
#   .venv/Scripts/python -m mpremote connect COM3 run src/bench_lfs.py
#
# 只写两个临时文件，测完删除；结束前恢复 _boot.py 的默认挂载参数。

import os
import time
import gc

import vfs
import esp32

TAG = "[lfs]"

LINE = b"2026-12-02 11:00:00 boot ok tick=000000 c=1234\n"   # 约 49 B
CHUNK = b"x" * 1024
APPENDS = 10
CREATES = 10
STREAM_LOOPS = 64        # 64 KB
REWRITES = 3             # 同尺寸覆盖写，逼出 erase

PATH = "/_lfs_bench.log"
BIG = "/_lfs_big.bin"

# name, readsize, progsize, lookahead, mtime
# cache_size = MIN(4096, 4 * MAX(readsize, progsize))
GROUPS = (
    ("default rs=32   ps=32   cache=128", 32, 32, 32, True),
    ("mid     rs=256  ps=256  cache=1024", 256, 256, 64, True),
    ("tuned   rs=1024 ps=1024 cache=4096", 1024, 1024, 256, False),
)


def _now():
    return time.ticks_us()


def _ms(dus):
    return dus / 1000.0


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def remount(rs, ps, la, mt):
    # 根挂载点可能已不存在（上一组中途失败），umount 失败不算错
    try:
        vfs.umount("/")
    except OSError:
        pass
    bdev = esp32.Partition.find(esp32.Partition.TYPE_DATA, label="vfs")[0]
    fs = vfs.VfsLfs2(bdev, readsize=rs, progsize=ps, lookahead=la, mtime=mt)
    vfs.mount(fs, "/")


def stat(name, vals):
    n = len(vals)
    if n == 0:
        return
    av = sum(vals) // n
    mx = max(vals)
    mn = min(vals)
    slow = 0
    for v in vals:
        if v >= 20000:
            slow += 1
    print("  %-10s n=%-3d avg=%7.1f ms  min=%7.1f  max=%7.1f  >=20ms:%d"
          % (name, n, _ms(av), _ms(mn), _ms(mx), slow))


def bench_statvfs():
    gc.collect()
    t0 = _now()
    st = os.statvfs("/")
    return time.ticks_diff(_now(), t0), st


def bench_append(n):
    res = []
    for _ in range(n):
        t0 = _now()
        f = open(PATH, "ab")
        f.write(LINE)
        f.close()
        res.append(time.ticks_diff(_now(), t0))
    return res


def bench_create(n):
    res = []
    for i in range(n):
        p = "/_lfs_c%d.tmp" % i
        _rm(p)
        t0 = _now()
        f = open(p, "wb")
        f.write(LINE)
        f.close()
        res.append(time.ticks_diff(_now(), t0))
    for i in range(n):
        _rm("/_lfs_c%d.tmp" % i)
    return res


def bench_stream(loops):
    res = []
    _rm(BIG)
    with open(BIG, "wb") as f:
        for _ in range(loops):
            t0 = _now()
            f.write(CHUNK)
            res.append(time.ticks_diff(_now(), t0))
    return res


def bench_rewrite(loops, times):
    out = []
    for _ in range(times):
        t0 = _now()
        with open(BIG, "wb") as f:
            for _ in range(loops):
                f.write(CHUNK)
        out.append(time.ticks_diff(_now(), t0))
    return out


def run_group(name, rs, ps, la, mt, do_remount):
    print("")
    print("== %s ==" % name)
    if do_remount:
        t0 = _now()
        remount(rs, ps, la, mt)
        print("  remount    %7.1f ms" % _ms(time.ticks_diff(_now(), t0)))

    gc.collect()
    d, st = bench_statvfs()
    print("  statvfs    %7.1f ms   block=%d count=%d free=%d"
          % (_ms(d), st[0], st[2], st[3]))

    _rm(PATH)
    stat("append50B", bench_append(APPENDS))
    stat("create50B", bench_create(CREATES))
    stat("stream1K", bench_stream(STREAM_LOOPS))

    t0 = _now()
    rw = bench_rewrite(STREAM_LOOPS, REWRITES)
    total = time.ticks_diff(_now(), t0)
    print("  rewrite64K c1=%7.1f  c2=%7.1f  c3=%7.1f  ms"
          % (_ms(rw[0]), _ms(rw[1]), _ms(rw[2])))
    kbs = (STREAM_LOOPS * REWRITES * 1000.0) / _ms(total) if total else 0.0
    print("  rewrite avg speed  %6.1f KB/s  (%d KB in %.1f ms)"
          % (kbs, STREAM_LOOPS * REWRITES, _ms(total)))

    _rm(PATH)
    _rm(BIG)


def main():
    print(TAG, "start")
    st = os.statvfs("/")
    print(TAG, "before block=%d count=%d free=%d"
          % (st[0], st[2], st[3]))

    for i, g in enumerate(GROUPS):
        try:
            run_group(g[0], g[1], g[2], g[3], g[4], i != 0)
        except OSError as e:
            print(TAG, "group failed:", e)
            # 挂载失败会把根文件系统弄丢，立刻拉回默认参数
            try:
                remount(32, 32, 32, True)
                print(TAG, "recovered with default mount")
            except OSError as e2:
                print(TAG, "recover failed:", e2, "- soft reset needed")

    print("")
    print("-- restore default (rs=32 ps=32) --")
    t0 = _now()
    remount(32, 32, 32, True)
    print("  remount    %7.1f ms" % _ms(time.ticks_diff(_now(), t0)))
    st = os.statvfs("/")
    print(TAG, "after  block=%d count=%d free=%d"
          % (st[0], st[2], st[3]))
    print(TAG, "done")


main()
