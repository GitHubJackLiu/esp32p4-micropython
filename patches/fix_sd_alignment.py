#!/usr/bin/env python3
"""给 MicroPython 的 machine_sdcard.c 打「对齐中转」补丁。

背景
----
IDF 的 sdmmc_read_sectors() / sdmmc_write_sectors()（components/sdmmc/
sdmmc_cmd.c）在缓冲区不满足 cache line 对齐时，会走一条兜底分支：

    tmp_buf = heap_caps_malloc(block_size, MALLOC_CAP_DMA);   // 只有 512 B
    for (i = 0; i < block_count; i++) {
        sdmmc_read_sectors_dma(card, tmp_buf, blk + i, 1, ...);   // 逐扇区
    }

即「每 512 字节发一次 SD 事务」。每次事务有约 350 us 固定开销
（CMD 下发 + 等 busy + CMD13 查状态），与单次传输长度无关，
所以无论把 freq 提到 40/50 MHz、还是把 chunk 调大，吞吐都不动。

MicroPython 的 GC 堆只保证 8 字节对齐，所以 os.mount 之后所有
f.read() / f.write() 天然落在这条路径上。实测（32 GB FAT32，slot0，
4-bit，40 MHz）：

    FAT 读  1.35 MB/s   ->  11.8 MB/s
    FAT 写  0.41 MB/s   ->   5.2 MB/s

改法
----
只在 MicroPython 的块设备入口（readblocks / writeblocks）加一层包装：

  * 缓冲区已对齐  -> 直接走原路径，零开销
  * 未对齐        -> 经一块 128B 对齐、32 KB 的内部 DMA 缓冲，
                     按「多扇区」分块搬运，让驱动走多块 DMA 路径

MicroPython 的 FATFS 挂载也是通过 blockdev 协议调这两个函数，
所以改这里等价于覆盖了 Python 侧全部 SD 访问，不需要改 IDF。

为什么不直接改 IDF（sdmmc_cmd.c）
----
那样覆盖更广（含未来 C 侧直接调用），但会动到 DMA / cache msync 的
内部语义，且补丁面更大。当前所有 SD 访问都经 MicroPython，
改入口足够，风险最小。

用法
----
    python3 patches/fix_sd_alignment.py <path-to-ports/esp32/machine_sdcard.c>

脚本对重复执行幂等：检测到 MARKER 直接跳过。锚点不匹配时以退出码 1
中止（MicroPython / IDF 升级导致源码变化，需要人工复查）。
"""

import io
import sys

MARKER = "MICROPY_SD_ALIGN_PATCH"

# ---------------------------------------------------------------- 1. include
INC_OLD = '#include "sdmmc_cmd.h"\n#include "esp_log.h"\n'
INC_NEW = ('#include "sdmmc_cmd.h"\n'
           '#include "esp_log.h"\n'
           '#include "esp_heap_caps.h"  // %s\n'
           '#include <stdint.h>         // %s: uintptr_t\n' % (MARKER, MARKER))

# ---------------------------------------------------------------- 2. helper
ANCHOR = "static mp_obj_t machine_sdcard_readblocks(mp_obj_t self_in, mp_obj_t block_num, mp_obj_t buf) {"

HELPER = '''// ---------------------------------------------------------------------------
// %(m)s
//
// IDF's sdmmc_read_sectors()/sdmmc_write_sectors() fall back to a single
// 512-byte bounce buffer when the caller's buffer is not cache-line aligned,
// issuing one SD transaction per sector (about 350us of fixed overhead each).
// MicroPython's GC heap only guarantees 8-byte alignment, so every
// f.read()/f.write() on a mounted FAT volume lands in that path and runs at
// roughly 1/6 of the bus speed.
//
// This wrapper stages unaligned transfers through one large aligned buffer in
// chunks of many sectors so the driver can use the multi-block DMA path.
// Aligned callers keep the original path, so nothing gets slower.
// ---------------------------------------------------------------------------
#define SD_BNC_BYTES (32 * 1024)
#define SD_BNC_ALIGN (128)

static uint8_t *s_sd_bnc;

static esp_err_t sd_sectors_batched(sdmmc_card_t *card, void *data,
    size_t start_block, size_t block_count, bool is_write) {
    if (block_count == 0) {
        return ESP_OK;
    }
    if (((uintptr_t)data %% SD_BNC_ALIGN) == 0) {
        return is_write
               ? sdmmc_write_sectors(card, data, start_block, block_count)
               : sdmmc_read_sectors(card, data, start_block, block_count);
    }
    if (s_sd_bnc == NULL) {
        s_sd_bnc = heap_caps_aligned_alloc(SD_BNC_ALIGN, SD_BNC_BYTES,
            MALLOC_CAP_DMA | MALLOC_CAP_INTERNAL);
    }
    if (s_sd_bnc == NULL) {
        // Out of internal DMA memory: keep the driver's own fallback.
        return is_write
               ? sdmmc_write_sectors(card, data, start_block, block_count)
               : sdmmc_read_sectors(card, data, start_block, block_count);
    }
    size_t block_size = card->csd.sector_size;
    size_t max_blocks = SD_BNC_BYTES / block_size;
    uint8_t *cur = (uint8_t *)data;
    esp_err_t err = ESP_OK;
    while (block_count > 0) {
        size_t n = block_count < max_blocks ? block_count : max_blocks;
        size_t bytes = n * block_size;
        if (is_write) {
            memcpy(s_sd_bnc, cur, bytes);
            err = sdmmc_write_sectors(card, s_sd_bnc, start_block, n);
        } else {
            err = sdmmc_read_sectors(card, s_sd_bnc, start_block, n);
            if (err == ESP_OK) {
                memcpy(cur, s_sd_bnc, bytes);
            }
        }
        if (err != ESP_OK) {
            break;
        }
        cur += bytes;
        start_block += n;
        block_count -= n;
    }
    return err;
}
// %(m)s end

''' % {"m": MARKER}

# ---------------------------------------------------------------- 3. call sites
READ_OLD = ("    err = sdmmc_read_sectors(&(self->card), bufinfo.buf, "
            "mp_obj_get_int(block_num), bufinfo.len / _SECTOR_SIZE(self));")
READ_NEW = ("    // %s: stage unaligned buffers through a large aligned one\n"
            "    err = sd_sectors_batched(&(self->card), bufinfo.buf, "
            "mp_obj_get_int(block_num),\n"
            "        bufinfo.len / _SECTOR_SIZE(self), false);" % MARKER)

WRITE_OLD = ("    err = sdmmc_write_sectors(&(self->card), bufinfo.buf, "
             "mp_obj_get_int(block_num), bufinfo.len / _SECTOR_SIZE(self));")
WRITE_NEW = ("    // %s: stage unaligned buffers through a large aligned one\n"
             "    err = sd_sectors_batched(&(self->card), bufinfo.buf, "
             "mp_obj_get_int(block_num),\n"
             "        bufinfo.len / _SECTOR_SIZE(self), true);" % MARKER)


def main():
    if len(sys.argv) != 2:
        sys.stderr.write("usage: %s <machine_sdcard.c>\n" % sys.argv[0])
        return 2

    path = sys.argv[1]
    src = io.open(path, encoding="utf-8").read()

    if MARKER in src:
        print("[i] 已打过补丁，跳过: %s" % path)
        return 0

    # 锚点必须全部命中，否则说明源码结构变了，宁可中止也不要静默改错。
    missing = [name for name, anchor in (
        ("include", INC_OLD),
        ("readblocks", ANCHOR),
        ("sdmmc_read_sectors call", READ_OLD),
        ("sdmmc_write_sectors call", WRITE_OLD),
    ) if anchor not in src]
    if missing:
        sys.stderr.write("[x] 锚点缺失: %s\n" % ", ".join(missing))
        sys.stderr.write("    MicroPython 源码可能已变更，请人工复查，不要盲目放行。\n")
        return 1

    src = src.replace(INC_OLD, INC_NEW, 1)
    src = src.replace(ANCHOR, HELPER + ANCHOR, 1)
    src = src.replace(READ_OLD, READ_NEW, 1)
    src = src.replace(WRITE_OLD, WRITE_NEW, 1)

    io.open(path, "w", encoding="utf-8", newline="\n").write(src)

    # 自检：改完必须恰好出现 3 处分片 + 1 处 helper。
    checks = {
        "helper": src.count("static esp_err_t sd_sectors_batched(sdmmc_card_t *card, void *data,"),
        "read call": src.count("bufinfo.len / _SECTOR_SIZE(self), false);"),
        "write call": src.count("bufinfo.len / _SECTOR_SIZE(self), true);"),
    }
    bad = {k: v for k, v in checks.items() if v != 1}
    if bad:
        sys.stderr.write("[x] 自检失败: %r\n" % (bad,))
        return 1

    print("[i] 已打补丁: %s" % path)
    print("[i] 中转缓冲 %d KB，对齐 %d B，仅对未对齐缓冲生效"
          % (32, 128))
    return 0


if __name__ == "__main__":
    sys.exit(main())
