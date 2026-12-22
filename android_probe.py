"""Read-only ADB sampler. All commands run on a selected device, without root."""

from collections import deque
import adb_service
import re
import shlex
import subprocess
import time


_SERIAL = adb_service.SERIAL
_APP = re.compile(r"[a-zA-Z][a-zA-Z0-9_]*(?:\.[a-zA-Z][a-zA-Z0-9_]*)*")
_MINI = re.compile(r"com\.tencent\.mm:appbrand([0-9]{1,3})")
_PNG = b"\x89PNG\r\n\x1a\n"


def _run(adb, *args, timeout=8):
    try:
        result = subprocess.run(
            [adb, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("ADB 超时，请检查连接、解锁手机并确认调试授权。") from exc
    except OSError as exc:
        raise RuntimeError(f"无法启动 ADB，请检查工具路径。{exc}") from exc
    if result.returncode:
        error = (result.stderr or result.stdout).decode("utf-8", "replace").strip()
        raise RuntimeError(f"ADB 连接或命令失败（{result.returncode}） {error[:300]}")
    return result.stdout


def _selected(adb, serial, *args, timeout=8):
    if not isinstance(serial, str) or not _SERIAL.fullmatch(serial):
        raise ValueError("无效的 Android 设备序列号。")
    if isinstance(adb, int):
        return adb_service.selected(adb, serial, args, timeout)
    return _run(adb, "-s", serial, *args, timeout=timeout)


def _shell(adb, serial, command, timeout=8):
    return _selected(adb, serial, "shell", command, timeout=timeout).decode("utf-8", "replace")


def devices(adb: str, pin="") -> list[dict]:
    """Use the existing server that owns a phone. Never replace another client's ADB."""
    found, active, blocked = adb_service.discover(pin)
    if not active:
        if not adb:
            raise RuntimeError("未检测到本机 ADB 服务，请安装 Android Platform-Tools。")
        _run(adb, "start-server")
        found, active, blocked = adb_service.discover(pin)
    if not found and blocked:
        raise RuntimeError("Android 设备离线或未授权，请解锁手机并允许 USB 调试。")
    if not found and pin:
        raise RuntimeError("未发现本机指定的 Android 手机，请检查连接。不会自动切换到其他设备。")
    if len(found) == 1:
        describe(found[0])
    return found


def describe(item):
    """Read only the selected phone. Multi-phone scans need no device-side commands."""
    try:
        values = _shell(item["adb_port"], item["id"],
                        "getprop ro.build.version.release; getprop ro.vivo.market.name; "
                        "getprop ro.product.marketname; getprop ro.product.model", 4).splitlines()
        if values:
            item["version"] = values[0].strip()[:32]
        item["name"] = next((v.strip()[:80] for v in values[1:] if v.strip()), item["name"])
    except RuntimeError:
        pass
    item["name"] = item["name"] or "Android 手机"


def _batch(adb, serial, commands, timeout=8):
    # Each section can be denied by the ROM independently. A single adb subprocess
    # avoids per-metric USB round trips and aligns the samples more closely.
    script = "\n".join(f"printf '\\n::PB:{key}::\\n'\n{cmd}" for key, cmd in commands.items())
    text = _shell(adb, serial, script + "\nprintf '\\n::PB:end::\\n'", timeout)
    sections = re.split(r"^::PB:(\w+)::\r?$", text, flags=re.MULTILINE)
    if len(sections) < 3 or sections[-2] != "end":
        raise RuntimeError("ADB 返回不完整，检查 USB 连接后重试。")
    return {key: value.strip() for key, value in zip(sections[1::2], sections[2::2])}


def apps(adb, serial) -> list[dict]:
    data = _batch(adb, serial, {
        "focus": "dumpsys window displays | grep -E 'mCurrentFocus|mFocusedApp' || dumpsys window windows | grep -E 'mCurrentFocus|mFocusedApp'",
        "user": "pm list packages -3", "all": "pm list packages",
    }, timeout=15)
    focus = re.search(r"\b([a-zA-Z][\w.]*)/", data["focus"])
    foreground = focus.group(1) if focus else ""

    def packages(key):
        return {s[8:].strip() for s in data[key].splitlines()
                if s.startswith("package:") and _APP.fullmatch(s[8:].strip())}

    mini = re.search(r"com\.tencent\.mm/(?:com\.tencent\.mm)?\.plugin\.appbrand\.ui\.AppBrandUI(\d{1,3})\b", data["focus"])
    user = packages("user")
    ordered = sorted(user | packages("all"), key=lambda p: (p != foreground, p not in user, p.lower()))
    if not ordered:
        raise RuntimeError("未获取到应用列表，请检查 USB 调试权限。")
    if mini and foreground == "com.tencent.mm":
        foreground += ":appbrand" + mini[1]
        ordered.insert(0, foreground)
    return [{"id": p, "name": ("前台 · 微信小程序 · " if _MINI.fullmatch(p) else
                               "前台 · " if p == foreground else "系统 · " if p not in user else "") + p}
            for p in ordered]


def screenshot(adb, serial) -> bytes:
    image = _selected(adb, serial, "exec-out", "screencap", "-p", timeout=12)
    if not image.startswith(_PNG) or not image.endswith(b"IEND\xaeB\x60\x82"):
        raise RuntimeError("Android 未返回完整的 PNG 截图，请检查连接及系统截屏限制。")
    return image


def _layers(text, app_id):
    # Newer Android uses BLAST layers. The parent or container often has no data.
    mini = _MINI.fullmatch(app_id)
    if mini:
        app_id = "com.tencent.mm"
    # New SF --list output wraps the exact latency key in a layer-state record.
    names = [re.sub(r"^RequestedLayerState\{(.+?#\d+)(?:\s+.*)?\}$", r"\1", s.strip())
             for s in text.splitlines()]
    if mini:
        target = re.compile(r"\.AppBrandUI" + mini[1] + r"\b")
        names = [name for name in names if "SurfaceView" in name and target.search(name)]
    token = re.compile(r"(?<![\w.])" + re.escape(app_id) + r"(?![\w.])")
    candidates = [s for s in names if token.search(s) and len(s) <= 400
                  and not re.search(r"Background for|Splash Screen|ActivityRecord|Letterbox|\x00", s)]
    return sorted(candidates, key=lambda s: ("SurfaceView" not in s, "BLAST" not in s))[:4]


def _surface_times(text):
    # AOSP FrameTracker.dumpStats: desired, actual presentation, ready (ns).
    # INT64_MAX represents an unsignaled fence, *not* a completed frame.
    return sorted({int(t) for t in re.findall(r"^\s*\d+[ \t]+(\d+)[ \t]+-?\d+\s*$", text, re.M)
                   if 0 < int(t) < 2**63 - 1})


def _active_surface(streams, previous):
    """Prefer an active game surface over slightly newer UI overlays."""
    latest = max((times[-1] for _, times in streams if times), default=0)
    recent = [(name, times) for name, times in streams if times and times[-1] >= latest - 250_000_000]

    def rank(pair):
        name, times = pair
        return ("SurfaceView" in name, name == previous, sum(t >= latest - 1_000_000_000 for t in times))

    return max(recent, key=rank, default=("", []))


def _gfx_times(text):
    # Only use one HWUI window; merging windows can falsely double the FPS.
    windows = []
    index = None
    for line in text.splitlines():
        cells = line.strip().split(",")
        if cells[0] == "Flags":
            index = cells.index("FrameCompleted") if "FrameCompleted" in cells else None
            windows.append(set())
        elif index is not None and cells[0] == "0" and len(cells) > index and cells[index].isdigit():
            t = int(cells[index])
            if 0 < t < 2**63 - 1:
                windows[-1].add(t)
    return sorted(max(windows, key=lambda w: max(w, default=0), default=set()))


class _Frames:
    def __init__(self):
        self.key = None
        self.last = None
        self.sampled_at = None
        self.recent = deque(maxlen=3)
        self.moved = False

    def read(self, key, times, notes, now=None):
        if not times:
            self.__init__()
            return {}
        if key != self.key or self.last is None or times[-1] < self.last:
            # Prime only: the device ring buffer can predate the recording.
            self.__init__()
            self.key, self.last = key, times[-1]
            self.sampled_at = now
            notes.append("帧统计预热中")
            return {}
        elapsed = now - self.sampled_at if now is not None and self.sampled_at is not None else 0
        self.sampled_at = now
        if times[-1] == self.last:
            notes.append("本次未观察到新帧")
            return {"fps": 0, "jank": 0, "big_jank": 0} if self.moved else {}

        if self.last in times:
            times = times[times.index(self.last):]
        else:
            # Never count a ring buffer rollover as a single long frame.
            elapsed = 0
            times = [t for t in times if t > self.last]
            self.recent.clear()
            notes.append("帧历史未完整覆盖采样间隔，仅统计可见帧")
        self.last = times[-1]
        if len(times) < 2:
            return {}
        self.moved = True
        intervals = [(b - a) / 1_000_000 for a, b in zip(times, times[1:])]
        jank = big = 0
        for ms in intervals:
            if len(self.recent) == 3 and ms > 2 * sum(self.recent) / 3 and ms > 1000 / 12:
                jank += 1
                big += ms > 125
            self.recent.append(ms)
        avg = sum(intervals) / len(intervals)
        # Include idle time in the observed rate. For a truncated buffer only
        # the frequency within the visible part of the window is known.
        fps = len(intervals) / elapsed if elapsed >= 0.2 else 1000 / avg
        return {"fps": round(fps, 2), "frame_ms": round(avg, 3),
                "jank": jank, "big_jank": big, "frames_ms": [round(x, 3) for x in intervals]}


def _cpu_counters(data):
    values = data["cpu"].split()
    total = idle = process = None
    if len(values) >= 6 and values[0] == "cpu" and all(v.isdigit() for v in values[1:9]):
        # guest and guest_nice are already included in user and nice.
        counters = list(map(int, values[1:9]))
        total, idle = sum(counters), counters[3] + counters[4]
    # comm (field 2) may contain spaces and ')' characters.
    fields = data["process"].rpartition(")")[2].split()
    if len(fields) >= 20 and all(fields[i].isdigit() for i in (11, 12, 19)):
        process = (fields[19], int(fields[11]) + int(fields[12]))
    return total, idle, process


def _cpu(data, previous, result, notes):
    total, idle, proc = current = _cpu_counters(data)
    pid = data["pid"]
    if previous and total is not None and previous[0] is not None and total > previous[0]:
        diff = total - previous[0]
        waiting = idle - previous[1]
        if 0 <= waiting <= diff:
            result["system_cpu"] = round(100 * (diff - waiting) / diff, 2)
        if proc and previous[2] and proc[0] == previous[2][0] and pid == previous[3]:
            used = proc[1] - previous[2][1]
            if 0 <= used <= diff:
                result["cpu"] = round(100 * used / diff, 2)
    if "fallback" in data:
        # ProcessCpuTracker prints relative to one CPU; TOTAL is already normalized.
        text = data["fallback"]
        system = re.search(r"(?m)^(\d+(?:\.\d+)?)% TOTAL:", text)
        if system and "system_cpu" not in result and float(system[1]) <= 100:
            result["system_cpu"] = float(system[1])
        if pid.isdigit() and "cpu" not in result and data["cores"].isdigit():
            match = re.search(r"(?m)^\s*\+?(\d+(?:\.\d+)?)% " + pid + r"/", text)
            cores = int(data["cores"])
            if match and cores > 0 and float(match[1]) <= 100 * cores:
                result["cpu"] = round(float(match[1]) / cores, 2)
        notes.append("CPU 回退至系统 cpuinfo 统计窗口")
    return (*current, pid)


def _network(text, previous, now, result):
    interfaces = {}
    for line in text.splitlines():
        name, _, fields = line.strip().partition(":")
        if not re.fullmatch(r"(?:wlan|eth|rmnet(?:_data)?|ccmni|pdp|swlan|usb)\d+", name):
            continue
        values = fields.split()
        if len(values) >= 9 and values[0].isdigit() and values[8].isdigit():
            interfaces[name] = (int(values[0]), int(values[8]))
    if previous and interfaces and interfaces.keys() == previous[0].keys() and now > previous[1]:
        for i, metric in enumerate(("rx_kbps", "tx_kbps")):
            deltas = [v[i] - previous[0][key][i] for key, v in interfaces.items()]
            if min(deltas) >= 0:
                result[metric] = round(sum(deltas) / 1024 / (now - previous[1]), 3)
    return interfaces, now


def _gauges(data, result):
    # meminfo reports KiB. The older App Summary prints TOTAL: instead of TOTAL PSS:.
    memory = re.search(r"(?m)^\s*TOTAL(?: PSS)?\s*:?\s+([\d,]+)\b", data["memory"])
    if memory:
        result["memory_mb"] = round(int(memory[1].replace(",", "")) / 1024, 2)
    b = {k: int(v) for k, v in re.findall(
        r"(?m)^\s*(level|scale|temperature|status|voltage):\s*(-?\d+)\s*$", data["battery"])}
    if 0 <= b.get("level", -1) <= b.get("scale", 100) and b.get("scale", 100) > 0:
        result["battery"] = round(100 * b["level"] / b.get("scale", 100), 1)
    if -500 <= b.get("temperature", -999) <= 1200:
        result["temperature"] = b["temperature"] / 10
    # Battery current_now is normally µA. Suppress implausible units and charging.
    if (b.get("status") == 3 and 2000 <= b.get("voltage", 0) <= 10000
            and re.fullmatch(r"-?\d+", data["current"])):
        ua = abs(int(data["current"]))
        if 10_000 <= ua <= 20_000_000:
            result["power_mw"] = round(b["voltage"] * ua / 1_000_000, 1)
    gpu = re.fullmatch(r"(\d+(?:\.\d+)?)\s*%?", data["gpu"])
    if gpu and 0 <= float(gpu[1]) <= 100:
        result["gpu"] = float(gpu[1])
    elif re.fullmatch(r"\d+\s+\d+", data["gpu"]):
        busy, total = map(int, data["gpu"].split())
        if 0 <= busy <= total and total:
            result["gpu"] = round(100 * busy / total, 2)


class Probe:
    """One probe per recording. No background process or device configuration changes."""

    def __init__(self, adb, serial, app_id):
        if not isinstance(app_id, str) or len(app_id) > 255 or not (_APP.fullmatch(app_id) or _MINI.fullmatch(app_id)):
            raise ValueError("请填写合法的 Android 应用包名。")
        if not isinstance(serial, str) or not _SERIAL.fullmatch(serial):
            raise ValueError("无效的 Android 设备序列号。")
        self.adb, self.serial, self.app_id = adb, serial, app_id
        self.mini = _MINI.fullmatch(app_id)
        self._cpu = self._network = None
        self._frames = _Frames()
        self._layers = []
        self._refresh = 0
        self._closed = False

    def sample(self) -> dict:
        if self._closed:
            raise RuntimeError("Android 采集已结束。")
        if time.monotonic() >= self._refresh:
            listing = _shell(self.adb, self.serial, "dumpsys SurfaceFlinger --list 2>/dev/null || true")
            self._layers = _layers(listing, self.app_id)
            self._refresh = time.monotonic() + 5
        commands = {
            "pid": f'p=$(pidof {self.app_id}); p=${{p%% *}}; echo "$p"',
            "cpu": "head -n 1 /proc/stat",
            "process": 'if [ -n "$p" ]; then cat "/proc/$p/stat"; fi',
            "network": "cat /proc/net/dev",
            "battery": "dumpsys battery",
            "current": "cat /sys/class/power_supply/battery/current_now",
            "gpu": "cat /sys/class/kgsl/kgsl-3d0/gpu_busy_percentage || cat /sys/class/kgsl/kgsl-3d0/gpubusy",
            "memory": 'if [ -n "$p" ]; then dumpsys meminfo -s "$p"; fi',
        }
        if self._cpu and (self._cpu[0] is None or (self._cpu[3] and self._cpu[2] is None)):
            commands.update(cores="getconf _NPROCESSORS_ONLN", fallback="dumpsys cpuinfo")
        for i, layer in enumerate(self._layers):
            commands[f"sf{i}"] = "dumpsys SurfaceFlinger --latency " + shlex.quote(layer)
        if not self._layers and not self.mini:
            commands["gfx"] = f"dumpsys gfxinfo {self.app_id} framestats"
        data = _batch(self.adb, self.serial, commands)
        now = time.monotonic()
        result, notes = {}, []
        if self.mini:
            notes.append("微信小程序子进程 CPU / PSS，整机网络")
        _gauges(data, result)
        self._network = _network(data["network"], self._network, now, result)
        self._cpu = _cpu(data, self._cpu, result, notes)
        if not data["pid"].isdigit():
            notes.append("未找到主进程，请在手机前台启动目标应用")
            self._frames = _Frames()
            self._refresh = 0
        else:
            streams = [(name, _surface_times(data[f"sf{i}"])) for i, name in enumerate(self._layers)]
            previous = self._frames.key[1] if self._frames.key else None
            name, times = _active_surface(streams, previous)
            if times:
                result["source"] = "SurfaceFlinger · 微信小程序 SurfaceView" if self.mini else "SurfaceFlinger"
            elif self.mini:
                notes.append("未获取到小程序游戏图层的帧时间")
                self._refresh = 0
            else:
                if "gfx" not in data:
                    data["gfx"] = _shell(self.adb, self.serial,
                                         f"dumpsys gfxinfo {self.app_id} framestats 2>/dev/null || true")
                    self._layers = []
                name, times = "gfxinfo", _gfx_times(data["gfx"])
                if times:
                    result["source"] = "gfxinfo"
                    notes.append("仅 HWUI 完帧，可能不覆盖游戏画面")
                else:
                    notes.append("系统未返回可用的帧时间")
            result.update(self._frames.read((data["pid"], name), times, notes, now))
        result["note"] = "；".join(notes)
        return result

    def close(self):
        self._closed = True
