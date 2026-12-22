"""Share existing loopback ADB servers without invoking a mismatched ADB client."""
import re
import socket
import time


PORTS = (5037, 5038)
SERIAL = re.compile(r"[a-zA-Z0-9_\[][a-zA-Z0-9_.:\[\]%-]{0,254}")


class ServiceError(RuntimeError):
    pass


def _read(conn, n):
    buf = bytearray()
    while len(buf) < n:
        block = conn.recv(n-len(buf))
        if not block:
            raise ServiceError("ADB 提前关闭连接，请重新扫描设备。")
        buf.extend(block)
    return bytes(buf)


def _text(conn):
    length = _read(conn, 4)
    if not re.fullmatch(b"[0-9a-fA-F]{4}", length):
        raise ServiceError("ADB 返回了无效的数据长度。")
    return _read(conn, int(length, 16)).decode("utf-8", "replace")


def _send(conn, service):
    payload = service.encode("utf-8")
    if not 0 < len(payload) <= 65535:
        raise ValueError("无效的 ADB 请求长度")
    conn.sendall(f"{len(payload):04x}".encode("ascii") + payload)
    status = _read(conn, 4)
    if status == b"FAIL":
        raise ServiceError(_text(conn)[:240])
    if status != b"OKAY":
        raise ServiceError("本机端口未返回 ADB 响应。")


def query(port, service):
    with socket.create_connection(("127.0.0.1", port), timeout=1.2) as conn:
        _send(conn, service)
        return _text(conn)


def discover(pin=""):
    """Return (online targets, any reachable server, any unauthorized/offline target)."""
    if pin and not SERIAL.fullmatch(pin):
        raise ValueError("本地设备配置里的序列号无效。")
    found = {}
    active = blocked = False
    for port in PORTS:
        try:
            version = query(port, "host:version")
            if not re.fullmatch("[0-9a-fA-F]{4}", version):
                continue
            active = True
            if pin:
                # An exact target query avoids even listing unrelated connected phones.
                state = query(port, f"host-serial:{pin}:get-state")
                if state == "device":
                    return [{"id": pin, "name": "", "version": "", "adb_port": port}], True, False
                blocked |= state in ("offline", "unauthorized")
                continue
            for row in query(port, "host:devices-l").splitlines():
                parts = row.split()
                if len(parts) < 2 or not SERIAL.fullmatch(parts[0]):
                    continue
                blocked |= parts[1] in ("offline", "unauthorized")
                if parts[1] == "device":
                    model = next((x[6:].replace("_", " ") for x in parts[2:] if x.startswith("model:")), "")
                    found.setdefault(parts[0], dict(id=parts[0], name=model or parts[0],
                                                     version="", adb_port=port))
        except ConnectionRefusedError:
            continue
        except (OSError, ServiceError) as exc:
            # A port is occupied. Never run a CLI that could replace its server.
            active = True
            blocked |= any(x in str(exc).lower() for x in ("unauthorized", "offline"))
    return list(found.values()), active, blocked


def selected(port, serial, args, timeout):
    if port not in PORTS or not SERIAL.fullmatch(serial):
        raise ValueError("无效的 ADB 设备或端口")
    if len(args) == 2 and args[0] == "shell":
        service = "shell:" + args[1]
    elif args == ("exec-out", "screencap", "-p"):
        service = "exec:screencap -p"
    else:
        raise ValueError("不支持的设备请求")
    deadline = time.monotonic() + timeout
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=min(2, timeout)) as conn:
            _send(conn, "host:transport:" + serial)
            _send(conn, service)
            data = bytearray()
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                conn.settimeout(remaining)
                block = conn.recv(65536)
                if not block:
                    return bytes(data)
                data.extend(block)
                if len(data) > 64 * 1024 * 1024:
                    raise ServiceError("ADB 返回的数据过大，请重新扫描设备。")
    except (OSError, ServiceError) as exc:
        raise ServiceError(f"ADB {port} 无法访问所选手机，请检查授权并重新扫描。{exc}") from exc
