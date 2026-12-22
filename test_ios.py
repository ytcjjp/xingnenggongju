"""Offline only. All device, tunnel, DDI and DVT traffic is replaced by local fakes."""

import asyncio
from contextlib import ExitStack
from io import BytesIO
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from PIL import Image

import ios_probe as ios


class Context(SimpleNamespace):
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.closed = True

    async def __aiter__(self):
        for message in self.messages:
            await asyncio.sleep(0)
            yield message
        await asyncio.Event().wait()


class DeviceTests(unittest.TestCase):
    def test_usb_only_enumeration_without_pairing(self):
        usb = SimpleNamespace(serial="USB1", is_usb=True)
        network = SimpleNamespace(serial="WIFI1", is_usb=False)
        ld = Context(all_values={"DeviceName": "测试手机", "ProductVersion": "18.1"})
        with patch.object(ios.usbmux, "list_devices", AsyncMock(return_value=[usb, network])), \
             patch.object(ios, "create_using_usbmux", AsyncMock(return_value=ld)) as connect:
            self.assertEqual(ios.devices(), [{"id": "USB1", "name": "测试手机", "version": "18.1"}])
            self.assertFalse(connect.await_args.kwargs["autopair"])
            self.assertTrue(ld.closed)

    def test_user_apps(self):
        proxy = Context(get_apps=AsyncMock(return_value={
            "com.sample.app": {"CFBundleDisplayName": "Game"},
            "com.example": {"CFBundleName": "App"},
            "org.empty": {},
        }))
        with patch.object(ios, "create_using_usbmux", AsyncMock(return_value=Context())), \
             patch.object(ios, "InstallationProxyService", return_value=proxy):
            self.assertEqual([a["name"] for a in ios.apps("USB1")], ["App", "Game", "org.empty"])
            proxy.get_apps.assert_awaited_once_with(application_type="User")

    def test_apple_service_error_is_actionable(self):
        with patch.object(ios.usbmux, "list_devices", AsyncMock(side_effect=ConnectionRefusedError("private data"))):
            with self.assertRaisesRegex(ios.ProbeError, "Apple Devices") as raised:
                ios.devices()
            self.assertNotIn("private data", str(raised.exception))

    def test_mount_and_tunnel_routes(self):
        for version in ("16.3", "17.2", "17.4", "18.3"):
            with self.subTest(version=version):
                ld = Context(product_version=version, udid="USB1")
                tunnel = Context(close=AsyncMock())
                with patch.object(ios, "create_using_usbmux", AsyncMock(return_value=ld)), \
                     patch.object(ios, "UserspaceRsdTunnel", return_value=tunnel) as user, \
                     patch.object(ios, "get_tunneld_device_by_udid", AsyncMock(return_value=tunnel)) as old, \
                     patch.object(ios, "auto_mount", AsyncMock(side_effect=ios.AlreadyMountedError)) as mount:
                    self.assertIn("已挂载", ios.mount("USB1"))
                    mount.assert_awaited_once_with(ld if version == "16.3" else tunnel, replace=False)
                    self.assertEqual(user.called, version in ("17.4", "18.3"))
                    self.assertEqual(old.await_count, int(version == "17.2"))
                    self.assertEqual(tunnel.close.await_count, old.await_count)

    def test_legacy_tunnel_unavailable(self):
        ld = Context(product_version="17.1", udid="USB1")
        with patch.object(ios, "create_using_usbmux", AsyncMock(return_value=ld)), \
             patch.object(ios, "get_tunneld_device_by_udid", AsyncMock(return_value=None)), \
             patch.object(ios, "auto_mount", AsyncMock()) as mount:
            with self.assertRaisesRegex(ios.ProbeError, "tunneld"):
                ios.mount("USB1")
            mount.assert_not_called()


class CounterTests(unittest.TestCase):
    def test_core_count_and_delta(self):
        parser = ios._Sysmon(42, ["procAge", "cpuTotalUser", "cpuTotalSystem", "physFootprint"])
        row = {"SystemCPUUsage": {"CPU_TotalLoad": 150}, "CPUCount": 6}
        self.assertIsNone(parser.update(row))
        first = parser.update({"Processes": {"42": [100, 25, 5, 1048576]}})
        self.assertEqual(first, {"memory_mb": 1})
        parser.update(row)
        second = parser.update({"Processes": {42: [200, 125, 25, 2097152]}})
        self.assertEqual(second, {"memory_mb": 2, "cpu": 20, "system_cpu": 25})
        reset = parser.update({"Processes": {42: [10, 1, 1, 0]}})
        self.assertNotIn("cpu", reset)
        self.assertNotIn("system_cpu", reset)

    def test_cpu_usage_fallback_and_missing_app(self):
        parser = ios._Sysmon(42, ["cpuUsage"])
        row = {"CPUCount": 6, "Processes": {42: [132.0]}}
        self.assertEqual(parser.update(row), {})
        self.assertEqual(parser.update(row), {"cpu": 22})
        self.assertIsNone(parser.update({"Processes": {}}))
        self.assertIsNone(parser.update({"Processes": {}}))
        with self.assertRaisesRegex(ios.ProbeError, "已退出"):
            parser.update({"Processes": {7: [20]}})

    def test_graphics_not_estimated(self):
        self.assertEqual(ios._graphics({"CoreAnimationFramesPerSecond": 0, "Device Utilization %": 14}),
                         {"fps": 0, "gpu": 14})
        self.assertEqual(ios._graphics({"CoreAnimationFramesPerSecond": float("nan"), "Device Utilization %": -1}), {})

    def test_battery_never_calls_charging_power_app_power(self):
        info = SimpleNamespace(level=80, temperature=28.6, voltage=4000, instant_amperage=-580,
                               is_charging=False, external_connected=True)
        self.assertEqual(ios._battery(info), {"temperature": 28.6, "battery": 80})
        info.external_connected = False
        self.assertEqual(ios._battery(info)["power_mw"], 2320)
        info.is_charging = True
        self.assertNotIn("power_mw", ios._battery(info))

    def test_network_counter_reset(self):
        a = {"time": 10, "net.rx.bytes": 10000, "net.tx.bytes": 1000}
        result, old = ios._traffic(a, None)
        self.assertEqual(result, {})
        b = {"time": 12, "net.rx.bytes": 12048, "net.tx.bytes": 5096}
        result, old = ios._traffic(b, old)
        self.assertEqual(result, {"rx_kbps": 1.0, "tx_kbps": 2.0})
        self.assertEqual(ios._traffic(dict(a, time=13), old)[0], {})


class SessionTests(unittest.TestCase):
    def test_cancel_during_pairing(self):
        started = threading.Event()

        async def wait_pair(**kwargs):
            started.set()
            await asyncio.Event().wait()

        with patch.object(ios, "create_using_usbmux", wait_pair):
            probe = ios.Probe("USB1", "com.test")
            try:
                self.assertTrue(started.wait(timeout=3))
                probe.cancel()
                with self.assertRaisesRegex(ios.ProbeError, "已停止"):
                    probe.sample()
            finally:
                probe.close()
            self.assertFalse(probe.worker.is_alive())

    def test_stream_and_concurrent_screenshot_share_one_tunnel(self):
        data = BytesIO()
        Image.new("RGB", (3, 2)).save(data, "TIFF")
        fields = ["pid", "physFootprint", "cpuUsage"]
        services = {
            "UserspaceRsdTunnel": Context(),
            "DvtProvider": Context(),
            "ProcessControl": Context(process_identifier_for_bundle_identifier=AsyncMock(return_value=9)),
            "DeviceInfo": Context(sysmon_process_attributes=AsyncMock(return_value=fields)),
            "Sysmontap": Context(messages=[{"CPUCount": 6}, {"Processes": {9: [9, 3 * 1048576, 0]}}]),
            "Graphics": Context(messages=[{"CoreAnimationFramesPerSecond": 900}]),
            "NetworkStatistics": Context(messages=[]),
            "DiagnosticsService": Context(get_battery_info=AsyncMock(return_value=None)),
            "Screenshot": Context(get_screenshot=AsyncMock(return_value=data.getvalue())),
        }
        ld = Context(product_version="17.5")
        with ExitStack() as stack:
            stack.enter_context(patch.object(ios, "create_using_usbmux", AsyncMock(return_value=ld)))
            calls = {name: stack.enter_context(patch.object(ios, name, return_value=value))
                     for name, value in services.items()}
            probe = ios.Probe("USB1", "com.test")
            try:
                sample = probe.sample()
                self.assertEqual(sample["memory_mb"], 3)
                self.assertNotIn("fps", sample)
                png = ios.screenshot("USB1")
                self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
                calls["UserspaceRsdTunnel"].assert_called_once_with(serial="USB1", remotepairing_fallback=False)
                calls["Screenshot"].assert_called_once_with(services["DvtProvider"])
            finally:
                probe.close()
            self.assertTrue(ld.closed and services["UserspaceRsdTunnel"].closed)
            self.assertFalse(probe.worker.is_alive())


if __name__ == "__main__":
    unittest.main()
