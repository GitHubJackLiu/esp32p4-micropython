#!/usr/bin/env python3
"""把 src/ 同步到设备文件系统，并可选软复位 / 进 REPL。

用法:
    python tools/deploy.py                同步 src/ → 设备，然后软复位
    python tools/deploy.py --no-reset     只同步，不复位
    python tools/deploy.py --repl         同步 + 复位 + 进 REPL（Ctrl-] 退出）
    python tools/deploy.py --port COM5    指定串口
    python tools/deploy.py --clean        先删设备上的 src 相关目录（慎用）

VS Code 插件（Pymakr 等）与本脚本互不冲突，脚本是兜底通道：
P4 是新芯片，插件识别不到时用这个。
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
CONFIG = ROOT / "config" / "board.json"
PY = sys.executable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from flash import list_ports, pick_port  # noqa: E402


def mp(port: str, extra: list[str]) -> int:
    cmd = [PY, "-m", "mpremote", "connect", port] + extra
    print("[$]", " ".join(cmd))
    return subprocess.call(cmd)


def collect() -> list[tuple[Path, str]]:
    """返回 [(本地文件, 设备上的相对路径)]。"""
    if not SRC.exists():
        sys.exit(f"[x] 源码目录不存在: {SRC}")
    items = []
    for f in sorted(SRC.rglob("*")):
        if not f.is_file():
            continue
        if f.suffix not in (".py", ".json", ".txt", ".csv", ".html", ".bin"):
            continue
        items.append((f, f.relative_to(SRC).as_posix()))
    if not items:
        sys.exit("[x] src/ 下没有可部署的文件")
    return items


def main() -> None:
    ap = argparse.ArgumentParser(description="同步源码到 ESP32 设备")
    ap.add_argument("--port")
    ap.add_argument("--no-reset", dest="reset", action="store_false")
    ap.add_argument("--repl", action="store_true")
    ap.set_defaults(reset=True)
    a = ap.parse_args()

    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    port = pick_port(cfg, a.port)

    items = collect()
    dirs = sorted({str(Path(rel).parent.as_posix()) for _, rel in items} - {"."})

    # 1) 建目录（已存在会报错，忽略）
    for d in dirs:
        parts = d.split("/")
        for i in range(1, len(parts) + 1):
            sub = "/".join(parts[:i])
            subprocess.call(
                [PY, "-m", "mpremote", "connect", port, "fs", "mkdir", f":{sub}"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    # 2) 一次性批量拷贝，只连一次串口
    extra: list[str] = []
    for i, (local, rel) in enumerate(items):
        if i:
            extra.append("+")
        extra += ["fs", "cp", str(local), f":{rel}"]
    rc = mp(port, extra)
    if rc != 0:
        sys.exit(f"[x] 文件同步失败（退出码 {rc}）")
    print(f"[✔] 已同步 {len(items)} 个文件")

    # 3) 复位
    if a.reset:
        subprocess.call([PY, "-m", "mpremote", "connect", port, "reset"])
        print("[✔] 软复位完成，main.py 已启动")

    if a.repl:
        print("[i] 进入 REPL，退出按 Ctrl-]")
        subprocess.call([PY, "-m", "mpremote", "connect", port, "repl"])


if __name__ == "__main__":
    main()
