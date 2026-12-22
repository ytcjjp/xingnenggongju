"""Windows USB iOS collector. No device access at import time or during self-test."""

import asyncio
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from io import BytesIO
import math
import threading
import time

from packaging.version import Version
from PIL import Image
from pymobiledevice3 import usbmux
from pymobiledevice3.exceptions import AlreadyMountedError
from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel
from pymobiledevice3.services.diagnostics import DiagnosticsService
from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfo
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.graphics import Graphics
from pymobiledevice3.services.dvt.instruments.network_statistics import NetworkStatistics
from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl
from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot
from pymobiledevice3.services.dvt.instruments.sysmontap import Sysmontap
from pymobiledevice3.services.installation_proxy import InstallationProxyService
from pymobiledevice3.services.mobile_image_mounter import auto_mount
from pymobiledevice3.tunneld.api import get_tunneld_device_by_udid


class ProbeError(RuntimeError):
    pass


def check_dependencies():
    """Exercise delayed imports used by the frozen application without probing USB."""
    from pymobiledevice3.services.cryptexd import CryptexdService

    return all((CryptexdService, UserspaceRsdTunnel, DvtProvider, NetworkStatistics, Graphics, Sysmontap))


def _explain(exc):
    if isinstance(exc, ProbeError):
        return exc
    code = type(exc).__name__
    if isinstance(exc, (ImportError, ModuleNotFoundError)):
        help_text = f"iOS 组件缺失，请重装完整版（{exc.name}）"
    elif "Usbmuxd" in code or isinstance(exc, ConnectionRefusedError):
        help_text = "请安装 Apple Devices 或 iTunes，并确认 Apple Mobile Device Service 正在运行"
    elif "DeviceNotFound" in code or "NoDevice" in code or "Terminated" in code or "Closed" in code:
        help_text = "设备已断开，请重新插入 USB 数据线、解锁并刷新设备"
    elif any(k in code for k in ("Pair", "Trust", "Passcode", "Password", "Locked")):
        help_text = "请解锁 iPhone，在手机上选择“信任此电脑”后重试"
    elif isinstance(exc, TimeoutError):
        help_text = "设备响应超时，请检查 USB、信任授权和开发者模式"
    elif any(k in code for k in ("Image", "Manifest", "Cryptex", "TSS", "BuildIdentity", "Request", "HTTP")):
        help_text = "请检查网络、系统版本及开发者镜像是否可用"
    else:
        help_text = "请检查 USB 信任、开发者模式及开发者镜像，确认应用已在前台运行"
    # Exception text can contain pairing details, paths and identifiers. Do not export it.
    return ProbeError(f"iOS 连接失败（{code}）。{help_text}。")


def _run(coro, timeout=20):
    # DTX's SSL handoff and PyTCP need a selector on Windows. Keep it local to
    # this operation so other parts of the desktop app keep their own policy.
    try:
        return asyncio.run(asyncio.wait_for(coro, timeout), loop_factory=asyncio.SelectorEventLoop)
    except Exception as exc:
        raise _explain(exc) from None


def _usb(serial, pair=True):
    if not serial or not isinstance(serial, str):
        raise ProbeError("请先选择一台 iOS 设备。")
    return create_using_usbmux(serial=serial, connection_type="USB", autopair=pair, pair_timeout=12)


async def _list_devices():
    async def describe(item):
        result = {"id": item.serial, "name": f"iOS · {item.serial[-6:]}", "version": ""}
        # Enumeration must not prompt every plugged-in phone to pair.
        with suppress(Exception):
            async with asyncio.timeout(3), await _usb(item.serial, pair=False) as ld:
                values = ld.all_values
                result["name"] = values.get("DeviceName") or values.get("ProductType") or result["name"]
                result["version"] = values.get("ProductVersion") or ""
        return result

    return await asyncio.gather(*(describe(d) for d in await usbmux.list_devices() if d.is_usb))


def devices():
    return _run(_list_devices(), 8)


async def _list_apps(serial):
    async with await _usb(serial) as ld, InstallationProxyService(ld) as proxy:
        installed = await proxy.get_apps(application_type="User")
    apps = [{"id": k, "name": data.get("CFBundleDisplayName") or data.get("CFBundleName") or k}
            for k, data in installed.items() if k and isinstance(data, dict)]
    return sorted(apps, key=lambda app: app["name"].casefold())


def apps(serial):
    return _run(_list_apps(serial), 30)


@asynccontextmanager
async def _developer(ld, serial):
    version = Version(ld.product_version)
    if version < Version("17"):
        yield ld
    elif version < Version("17.4"):
        # CoreDeviceProxy was not yet available. Reuse only a matching tunnel.
        try:
            rsd = await get_tunneld_device_by_udid(ld.udid or serial)
        except Exception:
            rsd = None
        if rsd is None:
            raise ProbeError("iOS 17.0–17.3 需要额外安装 pymobiledevice3 并以管理员身份运行 "
                             "pymobiledevice3 remote tunneld，或升级至 iOS 17.4 及以上。")
        try:
            yield rsd
        finally:
            await rsd.close()
    else:
        async with UserspaceRsdTunnel(serial=serial, remotepairing_fallback=False) as rsd:
            yield rsd


async def _mount(serial):
    async with await _usb(serial) as ld, _developer(ld, serial) as provider:
        try:
            await auto_mount(provider, replace=False)
        except AlreadyMountedError:
            return "开发者镜像已挂载。"
    return "已挂载开发者镜像。"


def mount(serial):
    """Explicit opt-in only. May download a DDI and request personalization from Apple."""
    return _run(_mount(serial), 300)


async def _capture(dvt):
    async with Screenshot(dvt) as service:
        data = await service.get_screenshot()
    with Image.open(BytesIO(data)) as image:
        if image.format == "PNG":
            image.verify()
            return data
        output = BytesIO()
        image.convert("RGB").save(output, "PNG")
        return output.getvalue()


async def _standalone_capture(serial):
    async with await _usb(serial) as ld, _developer(ld, serial) as provider, DvtProvider(provider) as dvt:
        return await _capture(dvt)


# PyTCP has a single process-global stack. While collecting, screenshots must
# share the existing DVT connection, even when the UI calls from another thread.
_active_lock = threading.Lock()
_active = {}


def screenshot(serial):
    with _active_lock:
        probe = _active.get(serial)
        if probe is not None:
            if probe.dvt is None or probe.closed:
                raise ProbeError("iOS 采集连接尚未就绪，请在采样后重试。")
            future = asyncio.run_coroutine_threadsafe(_capture(probe.dvt), probe.loop)
    if probe is None:
        return _run(_standalone_capture(serial), 35)
    try:
        return future.result(timeout=10)
    except Exception as exc:
        future.cancel()
        raise _explain(exc) from None


def _finite(value, low=0, high=math.inf):
    return (isinstance(value, (float, int)) and not isinstance(value, bool)
            and math.isfinite(value) and low <= value <= high)


def _graphics(row):
    result = {}
    for attr, key, bound in (("CoreAnimationFramesPerSecond", "fps", 500),
                             ("Device Utilization %", "gpu", 100)):
        if _finite(row.get(attr), high=bound):
            result[key] = round(row[attr], 2)
    return result


def _battery(info):
    result = {}
    if info is None:
        return result
    if _finite(info.level, high=100):
        result["battery"] = info.level
    if _finite(info.temperature, -50, 120):
        result["temperature"] = round(info.temperature, 2)
    # USB charging current cannot establish how much power the phone consumes.
    current = info.instant_amperage
    if (info.external_connected is False and info.is_charging is False
            and _finite(current, -30000, -1) and _finite(info.voltage, 1000, 20000)):
        result["power_mw"] = round(-current * info.voltage / 1000, 1)
    return result


def _traffic(row, previous):
    timestamp = row.get("time")
    if isinstance(timestamp, datetime):
        timestamp = timestamp.timestamp()
    if not _finite(timestamp):
        timestamp = time.monotonic()
    totals = (timestamp, row.get("net.rx.bytes"), row.get("net.tx.bytes"))
    result = {}
    if previous and timestamp > previous[0]:
        for index, metric in enumerate(("rx_kbps", "tx_kbps"), 1):
            old, new = previous[index], totals[index]
            if _finite(old) and _finite(new) and new >= old:
                result[metric] = round((new - old) / (timestamp - previous[0]) / 1024, 2)
    return result, totals


class _Sysmon:
    """Decode adjacent DVT system/process messages, never infer per-frame jank from FPS."""

    def __init__(self, pid, attributes):
        self.pid, self.attributes = pid, attributes
        self.cores = self.last_cpu = self.system_cpu = None
        self.saw_system = self.saw_process = False
        self.missing = 0

    def update(self, row):
        cores = row.get("CPUCount") or row.get("EnabledCPUs")
        if _finite(cores, 1, 256):
            self.cores = cores
        if "SystemCPUUsage" in row:
            load = (row["SystemCPUUsage"] or {}).get("CPU_TotalLoad")
            self.system_cpu = None
            if self.saw_system and self.cores and _finite(load, high=100 * self.cores):
                self.system_cpu = round(load / self.cores, 2)
            self.saw_system = True
        if "Processes" not in row:
            return None
        processes = row["Processes"]
        raw = processes.get(self.pid, processes.get(str(self.pid)))
        if raw is None:
            self.missing += 1
            if self.missing >= 3:
                raise ProbeError("目标应用进程已退出。请在手机上重新打开应用并开始新的采集。")
            return None
        self.missing = 0
        values = raw if isinstance(raw, dict) else dict(zip(self.attributes, raw, strict=True))
        result = {}
        if self.system_cpu is not None:
            result["system_cpu"] = self.system_cpu
            self.system_cpu = None
        if _finite(values.get("physFootprint")):
            result["memory_mb"] = round(values["physFootprint"] / (1024 * 1024), 2)
        # procAge and both cumulative CPU times use the same units. Prefer
        # deltas to avoid host scheduling jitter or OS-dependent cpuUsage units.
        current = tuple(values.get(k) for k in ("procAge", "cpuTotalUser", "cpuTotalSystem"))
        prev, self.last_cpu = self.last_cpu, current if all(map(_finite, current)) else None
        if self.saw_process and self.cores:
            usage = values.get("cpuUsage")
            if prev and self.last_cpu:
                elapsed, user, system = (a - b for a, b in zip(current, prev))
                usage = (user + system) * 100 / elapsed if elapsed > 0 and min(user, system) >= 0 else None
            if _finite(usage, high=100 * self.cores):
                result["cpu"] = round(usage / self.cores, 2)
        self.saw_process = True
        return result


class Probe:
    """One event loop per connection. sample() consumes only the newest unread row."""

    def __init__(self, serial, app_id):
        if not serial or not app_id:
            raise ProbeError("请先选择 iOS 设备和目标应用。")
        self.serial, self.app_id = serial, app_id
        self.cv = threading.Condition()
        self.closed = self.started = False
        self.latest = self.error = self.loop = self.task = self.dvt = None
        self.extra = {}
        self.warnings = []
        self.worker = threading.Thread(target=self._worker, name="iOS-DVT", daemon=True)
        with _active_lock:
            if _active:
                raise ProbeError("已有 iOS 采集连接，请等待上次采集完成。")
            _active[serial] = self
        self.worker.start()

    def _worker(self):
        try:
            asyncio.run(self._collect(), loop_factory=asyncio.SelectorEventLoop)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.error = _explain(exc)
        finally:
            with _active_lock:
                _active.pop(self.serial, None)
            with self.cv:
                self.closed = True
                self.cv.notify_all()

    async def _collect(self):
        with self.cv:
            if self.closed:
                return
            self.loop, self.task = asyncio.get_running_loop(), asyncio.current_task()
        async with await _usb(self.serial) as ld, _developer(ld, self.serial) as provider, DvtProvider(provider) as dvt:
            async with ProcessControl(dvt) as control:
                pid = await control.process_identifier_for_bundle_identifier(self.app_id)
            if not _finite(pid, 1, 2**31 - 1):
                raise ProbeError("未找到应用进程，请先在 iPhone 上打开目标应用并保持前台。")
            # Ask for just the relevant supported columns. Fetching every field
            # for every process each second would add unnecessary overhead.
            async with DeviceInfo(dvt) as info:
                supported = await info.sysmon_process_attributes()
            fields = [key for key in ("pid", "physFootprint", "procAge", "cpuTotalUser", "cpuTotalSystem",
                                      "cpuUsage") if key in supported]
            parser = _Sysmon(pid, fields)
            async with Sysmontap(dvt, fields, ["vmFreeCount"], interval_ms=1000) as stream:
                self.dvt = dvt
                tasks = [asyncio.create_task(self._optional(label, service)) for label, service in (
                    ("图形", self._graphics_stream(dvt)), ("网络", self._network_stream(dvt, pid)),
                    ("电池", self._battery_stream(ld)))]
                try:
                    async for row in stream:
                        if not isinstance(row, dict):
                            continue
                        data = parser.update(row)
                        if data is not None:
                            self._publish(data)
                    raise ProbeError("iOS 性能数据流已中断，请检查 USB 连接。")
                finally:
                    self.dvt = None
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)

    async def _optional(self, label, coro):
        try:
            await coro
        except Exception as exc:
            self.warnings.append(f"{label}不可用（{type(exc).__name__}）")

    async def _graphics_stream(self, dvt):
        async with Graphics(dvt) as stream:
            first = True
            async for row in stream:
                if isinstance(row, dict):
                    if not first:  # The initial Core Animation sample covers a partial second.
                        self.extra["graphics"] = (time.monotonic(), _graphics(row))
                    first = False

    async def _network_stream(self, dvt, pid):
        async with NetworkStatistics(dvt, [pid]) as stream:
            last = None
            async for batch in stream:
                row = batch.get(pid, batch.get(str(pid)))
                if row:
                    values, last = _traffic(row, last)
                    self.extra["traffic"] = (time.monotonic(), values)

    async def _battery_stream(self, ld):
        async with DiagnosticsService(ld) as service:
            while True:
                info = await service.get_battery_info()
                self.extra["battery"] = (time.monotonic(), _battery(info))
                await asyncio.sleep(4)

    def _publish(self, row):
        now = time.monotonic()
        for kind, (stamp, values) in list(self.extra.items()):
            if now - stamp < (6 if kind == "battery" else 1.8):
                row.update(values)
            if kind != "battery":
                self.extra.pop(kind)
        row["source"] = "iOS DVT · Sysmontap / Graphics"
        row["note"] = "；".join(["FPS/GPU 整屏，CPU/物理占用/网络为应用主进程", *self.warnings])
        with self.cv:
            self.latest = row
            self.cv.notify_all()

    def sample(self):
        with self.cv:
            if not self.cv.wait_for(lambda: self.closed or self.latest is not None, 7 if self.started else 40):
                raise ProbeError("iOS 采样超时。请检查连接、前台应用、开发者模式和镜像。")
            if self.closed:
                raise self.error or ProbeError("iOS 采集已停止。")
            result, self.latest, self.started = self.latest, None, True
            return result

    def cancel(self):
        """Wake a pending sample immediately, even during pairing or tunnel setup."""
        with self.cv:
            if not self.closed:
                self.closed = True
                self.cv.notify_all()
                if self.loop:
                    with suppress(RuntimeError):
                        self.loop.call_soon_threadsafe(self.task.cancel)

    def close(self):
        self.cancel()
        if self.worker is not threading.current_thread():
            self.worker.join(timeout=2)
