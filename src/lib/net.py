"""WiFi 封装（板载 ESP32-C6 协处理器）。

P4 本身**没有射频**，WiFi/BLE 由板载 C6 通过 SDIO 提供（esp-hosted）。
对上层来说就是标准的 `network.WLAN`，不需要任何特殊 API。

实测坑（务必注意）：
  **调用 `active(True)` 后立刻 `scan()` 会返回 0 个 AP**，不是没信号，
  而是 hosted 链路还没建好。等 1~2 秒再扫就正常（实测第二次扫到 26 个）。
  本模块的 `scan()` 默认带 2000ms 等待。

另一个现象：C6 有自己的 NVS，**可能存着以前写进去的 WiFi 账号并自动连接**。
本板首次验证时就发现已自动拿到 IP（192.168.0.217，rssi -71）。
所以「能不能上网」和「有没有配过网」是两件事，`info()` 会把两者都列出来。
"""

import time

# MicroPython esp32 的网络状态码
STATUS_TEXT = {
    1000: "STAT_IDLE",
    1001: "STAT_CONNECTING",
    1002: "STAT_WRONG_PASSWORD",
    1003: "STAT_NO_AP_FOUND",
    1004: "STAT_CONNECT_FAIL",
    1010: "STAT_GOT_IP",
}


def available():
    """固件是否编入了 WiFi（P4 需 C6_WIFI 变体）。"""
    try:
        import network
    except ImportError:
        return False
    return hasattr(network, "WLAN")


def wlan():
    """取 STA 对象并确保已 active。"""
    import network

    w = network.WLAN(network.STA_IF)
    if not w.active():
        w.active(True)
    return w


def scan(wait_ms=2000):
    """扫描周围 AP。默认先等 2 秒让 hosted 链路就绪（见模块文档）。"""
    w = wlan()
    time.sleep_ms(wait_ms)
    return w.scan()


def connect(ssid, password, timeout=15):
    """连接指定 AP。已连接则直接返回 True。"""
    w = wlan()
    if w.isconnected():
        return True
    w.connect(ssid, password)
    for _ in range(int(timeout) * 10):
        if w.isconnected():
            return True
        time.sleep_ms(100)
    return False


def wait_connected(timeout_s=15, poll_ms=250):
    """等待联网（含 C6 自身启动 + hosted 建链 + WPA 握手）。

    实测 C6 从**断电**到拿到 IP 需要十几秒：开机第 4 秒时仍是 STAT_IDLE，
    一分钟后才稳定 STAT_GOT_IP。所以任何"需要联网"的逻辑都应该调这个，
    而不是在开机瞬间判断。
    """
    w = wlan()
    for _ in range(int(timeout_s * 1000 / poll_ms)):
        if w.isconnected():
            return True
        time.sleep_ms(poll_ms)
    return w.isconnected()


def disconnect():
    w = wlan()
    try:
        w.disconnect()
    except Exception:
        pass


def status_text():
    w = wlan()
    code = w.status()
    return "%s(%d)" % (STATUS_TEXT.get(code, "UNKNOWN"), code)


def info():
    """当前 WiFi 状态摘要（不会主动连网）。"""
    w = wlan()
    d = {
        "active": w.active(),
        "connected": w.isconnected(),
        "status": status_text(),
        "mac": ":".join("%02x" % b for b in w.config("mac")),
    }
    if w.isconnected():
        d["ifconfig"] = w.ifconfig()
        try:
            d["rssi"] = w.status("rssi")
        except Exception:
            pass
    return d


def check_internet(host="www.baidu.com", port=80, timeout=6):
    """做一次最小 HTTP 请求，验证 DNS + TCP 真的通。

    返回 (ok, detail)。ok=False 时 detail 是异常描述。
    """
    import socket

    try:
        ai = socket.getaddrinfo(host, port)
        addr = ai[0][-1]
        s = socket.socket()
        s.settimeout(timeout)
        s.connect(addr)
        s.send(b"GET / HTTP/1.0\r\nHost: %s\r\n\r\n" % host.encode())
        head = s.recv(48)
        s.close()
        line = head.split(b"\r\n")[0].decode("utf-8", "replace")
        return (line.startswith("HTTP/"), "%s %s" % (addr, line))
    except Exception as e:
        return (False, "%s: %s" % (type(e).__name__, e))
