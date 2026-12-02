"""TF 卡挂载与高速读写。

## 速度：固件已经处理，应用层不用管对齐

ESP32-P4 的 SDMMC 走 DMA，**缓冲必须 128 字节对齐**（一个 cache line）。
IDF 在缓冲未对齐时会用一块只有 512 B 的临时缓冲**逐扇区**收发，
每次事务约 350 us 固定开销——实测 1.35 MB/s 读 / 0.41 MB/s 写。

固件补丁 `patches/fix_sd_alignment.py` 已把这个问题在
`machine_sdcard.c` 的块设备入口修掉：未对齐时经 32 KB 内部对齐缓冲
多扇区搬运；已对齐时走原路径。所以现在 **`f.read()` / `f.write()`
直接写就行，不需要任何特殊缓冲**：

| 路径 | 修之前 | 修之后（40 MHz, 4-bit） |
|---|---|---|
| FAT 读 | 1.35 MB/s | ~11.8 MB/s |
| FAT 写 | 0.41 MB/s | ~5.2 MB/s |

本模块剩下的价值是三件事，与对齐无关：

  1. **上电与错误恢复**：GPIO45 控 AO3401，挂载失败自动 `deinit` 释放 host
     （否则同一进程内再挂会 `ESP_ERR_INVALID_ARG`），支持 `power_cycle()`。
  2. **缓冲复用**：`card.buffer(n)` 按尺寸缓存，省掉反复分配的 GC 压力。
  3. **跨文件系统搬运**：`card.copy()` 一行完成 LittleFS ↔ SD。

`align_probe=True` 是给「换回未打补丁的固件」留的兜底开关，
会花约 71 ms 逐字节探测对齐起点，默认关闭。

## 用法

    import sdcard
    card = sdcard.mount()                 # 上电 + 挂载
    card.copy("/stability.log", "/sd/stability.log")

    buf = card.buffer(65536)              # 可复用读缓冲（非必需）
    with open("/sd/data.bin", "rb") as f:
        while True:
            n = f.readinto(buf)
            if not n:
                break
            handle(buf[:n])

    card.deinit()

## 供电

本板 TF 卡 VDD 由 GPIO45 驱动 AO3401（P 沟道 MOS）开关，
**低电平 = 导通**。不显式驱动时引脚高阻，靠栅极下拉导通，
能用但不受控；断电复用（换卡、卡死自恢复）需要显式控制，所以本模块默认接管。
"""

import os
import time

import machine

from board_config import SDCARD

ALIGN = 128           # P4 SDMMC DMA 对齐要求（一个 cache line）
_SECTOR = 512


class Card:
    """已挂载的 TF 卡。所有大块读写都走对齐缓冲。"""

    def __init__(self, mount_point=None, freq=None, width=None,
                 power_pin=None, power_active_low=None, align_probe=None):
        cfg = SDCARD
        self.mount_point = mount_point or cfg.get("mount", "/sd")
        self.freq = freq or cfg.get("freq", 40_000_000)
        self.width = width or cfg.get("width", 4)
        self.power_pin = cfg.get("pwr", 45) if power_pin is None else power_pin
        self.power_active_low = (cfg.get("pwr_active_low", True)
                                 if power_active_low is None else power_active_low)
        # 固件补丁已处理非对齐缓冲，默认不探测（省 71 ms）
        self.align_probe = (cfg.get("align_probe", False)
                            if align_probe is None else align_probe)
        self.sd = None
        self._bufs = {}          # size -> (backing bytearray, memoryview)

        self._power_on()
        try:
            self.sd = machine.SDCard(slot=cfg.get("slot", 0),
                                     width=self.width, freq=self.freq)
        except Exception as e:
            raise OSError("SDCard init failed: %r" % (e,))
        try:
            try:
                os.mkdir(self.mount_point)
            except OSError:
                pass
            os.mount(self.sd, self.mount_point)
        except Exception as e:
            # 挂载失败必须把 host 释放掉，否则同一进程内再挂会 ESP_ERR_INVALID_ARG
            try:
                self.sd.deinit()
            except Exception:
                pass
            self.sd = None
            raise OSError("SD mount failed: %r" % (e,))

    # ---------------- 供电 ----------------
    def _power_on(self, delay_ms=120):
        if self.power_pin is None:
            return
        try:
            machine.Pin(self.power_pin, machine.Pin.OUT, value=self._on_level())
        except Exception:
            return
        time.sleep_ms(delay_ms)

    def _on_level(self):
        return 0 if self.power_active_low else 1

    def power_cycle(self, off_ms=200):
        """断电再上电，卡挂死时用来复位（需重新 mount）。"""
        if self.power_pin is None:
            return
        machine.Pin(self.power_pin, machine.Pin.OUT, value=1 - self._on_level())
        time.sleep_ms(off_ms)
        machine.Pin(self.power_pin, machine.Pin.OUT, value=self._on_level())
        time.sleep_ms(120)

    # ---------------- 对齐缓冲（仅兜底用） ----------------
    def _probe_offset(self, backing):
        """在一段内存里找出 128B 对齐的起点。

        只有 align_probe=True（换回未打补丁的固件）时才需要。
        用 8 KB 读判断：对齐 ~0.9 ms，未对齐 ~5.7 ms，差 6 倍。
        步长 8 是因为 m_malloc 保证 8 字节对齐；判别不明显再用步长 4。
        """
        if self.sd is None:
            return 0
        total = len(backing)
        probe_len = min(8192, total - ALIGN)
        probe_len = (probe_len // _SECTOR) * _SECTOR
        if probe_len < _SECTOR:
            return 0
        span = min(ALIGN, total - probe_len)
        view = memoryview(backing)

        def scan(step):
            best_off, best, worst = 0, None, 0
            for off in range(0, span, step):
                mv = view[off:off + probe_len]
                t0 = time.ticks_us()
                self.sd.readblocks(0, mv)
                dt = time.ticks_diff(time.ticks_us(), t0)
                if best is None or dt < best:
                    best_off, best = off, dt
                if dt > worst:
                    worst = dt
            return best_off, best, worst

        off, best, worst = scan(8)
        if worst and best * 2 > worst:      # 判别不明显 -> 细化步长
            off, best, worst = scan(4)
        return off

    def buffer(self, nbytes=65536):
        """返回可复用的 memoryview（按尺寸缓存）。

        固件已处理对齐，这里只是省掉反复分配的 GC 压力；
        align_probe=True 时才额外找对齐起点。
        """
        if nbytes in self._bufs:
            return self._bufs[nbytes][1]
        if self.align_probe:
            # 每次新分配的块基址不同，必须单独探一次
            backing = bytearray(nbytes + ALIGN)
            off = self._probe_offset(backing)
        else:
            backing = bytearray(nbytes)
            off = 0
        mv = memoryview(backing)[off:off + nbytes]
        self._bufs[nbytes] = (backing, mv)
        return mv

    # ---------------- 文件搬运 ----------------
    def read_into(self, path, buf, on_chunk=None):
        """整文件读进内存。buf 建议用 card.buffer() 复用，非必需。"""
        total = 0
        with open(path, "rb") as f:
            while True:
                n = f.readinto(buf)
                if not n:
                    break
                total += n
                if on_chunk:
                    on_chunk(buf[:n])
        return total

    def write_file(self, path, data):
        """一次性写入 bytes/memoryview。"""
        with open(path, "wb") as f:
            f.write(data)

    def copy(self, src, dst, chunk=65536):
        """大文件搬运，返回字节数。跨文件系统（如 LittleFS -> SD）同样适用。"""
        buf = self.buffer(chunk)
        total = 0
        with open(src, "rb") as fi, open(dst, "wb") as fo:
            while True:
                n = fi.readinto(buf)
                if not n:
                    break
                fo.write(buf[:n])
                total += n
        return total

    # ---------------- 信息 / 自检 ----------------
    def info(self):
        try:
            st = os.statvfs(self.mount_point)
            total = st[2] * st[0]
            free = st[3] * st[0]
            return {"total_kb": total // 1024, "free_kb": free // 1024}
        except OSError:
            return {"total_kb": -1, "free_kb": -1}

    def speedtest(self, mb=2, chunk=65536):
        """跑一遍真实路径的读写，返回 (read_kb, write_kb)。"""
        buf = self.buffer(chunk)
        path = self.mount_point + "/_speed.bin"
        n = mb * 1024 * 1024 // chunk
        try:
            t0 = time.ticks_us()
            with open(path, "wb") as f:
                for _ in range(n):
                    f.write(buf)
            w = time.ticks_diff(time.ticks_us(), t0)

            t0 = time.ticks_us()
            got = 0
            with open(path, "rb") as f:
                while True:
                    k = f.readinto(buf)
                    if not k:
                        break
                    got += k
            r = time.ticks_diff(time.ticks_us(), t0)
            return (got * 1000000.0 / r / 1024.0, n * chunk * 1000000.0 / w / 1024.0)
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    def deinit(self):
        try:
            os.umount(self.mount_point)
        except Exception:
            pass
        if self.sd is not None:
            try:
                self.sd.deinit()
            except Exception:
                pass
            self.sd = None
        self._bufs = {}


def mount(**kw):
    """挂载并返回 Card。卡不存在时抛 OSError。"""
    return Card(**kw)
