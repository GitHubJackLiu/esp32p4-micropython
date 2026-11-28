#!/usr/bin/env python3
"""ESP32-P4 MicroPython 固件烧录工具。

用法:
    python tools/flash.py --list                列出本机串口
    python tools/flash.py --info                读取芯片型号/修订/Flash 信息（需先插板）
    python tools/flash.py --download            按 config/board.json 下载固件到 firmware/
    python tools/flash.py --flash               擦除 + 烧录（自动选串口）
    python tools/flash.py --flash --port COM5   指定串口
    python tools/flash.py --flash --no-erase    跳过擦除（保留文件系统）

注意: ESP32-P4 的固件烧录偏移是 0x2000，不是 0x1000。
"""

import argparse
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "board.json"
FIRMWARE_DIR = ROOT / "firmware"
PY = sys.executable


def load_config() -> dict:
    with CONFIG.open(encoding="utf-8") as f:
        cfg = json.load(f)
    for key in ("chip_rev",):
        if str(cfg.get(key, "")).startswith("TODO"):
            print(f"[!] config/board.json 里的 {key} 还是 TODO，请先确认芯片修订版本。")
    return cfg


def firmware_name(cfg: dict) -> str:
    mp = cfg["micropython"]
    slug = mp["board_slug"]
    variant = mp.get("variant") or ""
    parts = [slug] + ([variant] if variant else []) + [mp["release_date"], mp["version"]]
    return "-".join(parts) + ".bin"


def firmware_url(cfg: dict, name: str) -> str:
    return f"{cfg['micropython']['base_url']}/{name}"


def list_ports() -> list[tuple[str, str]]:
    from serial.tools import list_ports as lp

    return [(p.device, p.description) for p in lp.comports()]


def pick_port(cfg: dict, override: str | None) -> str:
    if override:
        return override
    want = cfg.get("serial", {}).get("port", "auto")
    if want and want.lower() != "auto":
        return want
    ports = list_ports()
    if not ports:
        sys.exit("[x] 没找到任何串口。检查 USB 线（要数据线，不是充电线）和驱动。")
    # 优先真实 USB 串口，排除主板 COM1 和 ELTIMA 虚拟串口
    def score(item):
        dev, desc = item
        d = desc.lower()
        if "eltima" in d or "virtual" in d:
            return 2
        if "acpi" in d or dev.upper() == "COM1":
            return 1
        return 0

    ports.sort(key=score)
    if score(ports[0]) >= 2:
        print("[!] 只找到虚拟串口，很可能板子没插。仍尝试使用:", ports[0])
    print(f"[i] 自动选择串口: {ports[0][0]} ({ports[0][1]})")
    if len(ports) > 1:
        print("    其它候选:", ", ".join(f"{d}({desc})" for d, desc in ports[1:]))
        print("    选错了请用 --port 指定")
    return ports[0][0]


def esptool(args: list[str]) -> int:
    cmd = [PY, "-m", "esptool"] + args
    print("[$]", " ".join(cmd))
    return subprocess.call(cmd)


def cmd_info(cfg: dict, port: str | None) -> None:
    p = pick_port(cfg, port)
    esptool(["--chip", cfg["chip"], "--port", p, "--before", "default_reset", "flash_id"])
    esptool(["--chip", cfg["chip"], "--port", p, "--before", "default_reset", "chip_id"])


def cmd_download(cfg: dict) -> None:
    name = firmware_name(cfg)
    dest = FIRMWARE_DIR / name
    FIRMWARE_DIR.mkdir(exist_ok=True)
    if dest.exists():
        print(f"[=] 已存在，跳过下载: {dest}  ({dest.stat().st_size / 1048576:.1f} MiB)")
        return
    url = firmware_url(cfg, name)
    print(f"[i] 下载 {url}")
    tmp = dest.with_suffix(".bin.part")
    try:
        with urllib.request.urlopen(url, timeout=60) as r, tmp.open("wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while chunk := r.read(65536):
                f.write(chunk)
                done += len(chunk)
                if total:
                    print(f"\r    {done * 100 / total:5.1f}%  {done / 1048576:.1f}/{total / 1048576:.1f} MiB", end="")
    except Exception as e:
        tmp.unlink(missing_ok=True)
        sys.exit(f"\n[x] 下载失败: {e}\n    检查 board_slug/variant/version 是否正确，或手动下载后放到 firmware/ 目录。")
    print()
    tmp.replace(dest)
    print(f"[✔] 保存到 {dest}  ({dest.stat().st_size / 1048576:.1f} MiB)")


def cmd_flash(cfg: dict, port: str | None, erase: bool, baud: int | None,
              fw_path: str | None = None) -> None:
    if fw_path:
        fw = Path(fw_path)
        if not fw.exists():
            sys.exit(f"[x] 指定的固件不存在: {fw}")
        print(f"[i] 使用指定固件: {fw.name}  ({fw.stat().st_size / 1048576:.2f} MiB)")
    else:
        name = firmware_name(cfg)
        fw = FIRMWARE_DIR / name
        if not fw.exists():
            print(f"[i] 本地没有固件，先下载 {name}")
            cmd_download(cfg)
        if not fw.exists():
            sys.exit("[x] 固件缺失，中止。")

    p = pick_port(cfg, port)
    baud = baud or cfg["flash"]["baud"]

    if erase:
        print("[i] 擦除整片 Flash（会清空文件系统和所有 .py）")
        if esptool(["--chip", cfg["chip"], "--port", p, "erase_flash"]) != 0:
            sys.exit("[x] 擦除失败。")

    rc = esptool([
        "--chip", cfg["chip"],
        "--port", p,
        "--baud", str(baud),
        "write_flash",
        cfg["flash"]["offset"],
        str(fw),
    ])
    if rc != 0:
        print("[!] 烧录失败。常见原因：波特率过高（去掉 --baud 试 115200）、板子没进下载模式、USB 线质量差。")
        sys.exit(rc)
    print(f"[✔] 烧录完成（偏移 {cfg['flash']['offset']}）。复位后接 REPL 验证。")
    print("    下一步: python tools/deploy.py --repl")


def main() -> None:
    ap = argparse.ArgumentParser(description="ESP32-P4 MicroPython 烧录工具")
    ap.add_argument("--list", action="store_true", help="列出串口")
    ap.add_argument("--info", action="store_true", help="读取芯片信息")
    ap.add_argument("--download", action="store_true", help="只下载固件")
    ap.add_argument("--flash", action="store_true", help="烧录固件")
    ap.add_argument("--port", help="串口，如 COM5")
    ap.add_argument("--baud", type=int, help="烧录波特率，默认取 config")
    ap.add_argument("--firmware", help="指定固件 bin 路径（默认按 config 命名去 firmware/ 找）")
    ap.add_argument("--no-erase", dest="erase", action="store_false", help="不擦除 Flash")
    ap.set_defaults(erase=True)
    a = ap.parse_args()

    cfg = load_config()

    if a.list:
        ports = list_ports()
        if not ports:
            print("(没有串口)")
        for dev, desc in ports:
            print(f"{dev:<8} {desc}")
        return
    if a.info:
        cmd_info(cfg, a.port)
        return
    if a.download:
        cmd_download(cfg)
        return
    if a.flash:
        cmd_flash(cfg, a.port, a.erase, a.baud, a.firmware)
        return
    ap.print_help()
    print(f"\n当前固件目标: {firmware_name(cfg)}")


if __name__ == "__main__":
    main()
