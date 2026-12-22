"""No real ADB servers or hardware are contacted by these tests."""
from unittest import TestCase
from unittest.mock import patch
from pathlib import Path

import adb_service
import android_probe
import app


class ServerTests(TestCase):
    @patch("adb_service.query")
    @patch("android_probe._run")
    @patch("android_probe._shell")
    def test_target_only_on_secondary_server(self, shell, run, query):
        query.side_effect = ["0020", adb_service.ServiceError("device not found"), "0029", "device"]
        shell.return_value = "17\niQOO 15\n\nV2505A\n"
        phones = android_probe.devices("old-adb", "TEST123")
        self.assertEqual(phones, [dict(id="TEST123", name="iQOO 15", version="17", adb_port=5038)])
        run.assert_not_called()
        self.assertEqual([c.args for c in query.call_args_list], [
            (5037, "host:version"), (5037, "host-serial:TEST123:get-state"),
            (5038, "host:version"), (5038, "host-serial:TEST123:get-state")])
        self.assertEqual(shell.call_args.args[:2], (5038, "TEST123"))

    @patch("adb_service.query")
    @patch("android_probe._run")
    @patch("android_probe._shell")
    def test_target_missing_never_selects_other_device(self, shell, run, query):
        query.side_effect = ["0020", "unknown", "0029", adb_service.ServiceError("device not found")]
        with self.assertRaisesRegex(RuntimeError, "指定"):
            android_probe.devices("old-adb", "TEST123")
        run.assert_not_called()
        shell.assert_not_called()
        self.assertFalse(any("devices-l" in c.args[1] for c in query.call_args_list))

    @patch("adb_service.query")
    @patch("android_probe._shell")
    def test_general_scan_deduplicates_without_probing_phones(self, shell, query):
        query.side_effect = ["0020", "A device model:PhoneA", "0029", "A device\nB device"]
        phones = android_probe.devices("")
        self.assertEqual([(p["id"], p["adb_port"]) for p in phones], [("A", 5037), ("B", 5038)])
        shell.assert_not_called()

    @patch("adb_service.socket.create_connection")
    def test_socket_route_and_no_binary_conversion(self, create):
        conn = create.return_value.__enter__.return_value
        png = b"\x89PNG\r\n\x1a\nabc\x00IEND\xaeB\x60\x82"
        conn.recv.side_effect = [b"O", b"KAY", b"OKAY", png[:5], png[5:], b""]
        self.assertEqual(android_probe.screenshot(5038, "TEST123"), png)
        self.assertEqual(create.call_args.args[0], ("127.0.0.1", 5038))
        self.assertEqual([c.args[0][4:] for c in conn.sendall.call_args_list],
                         [b"host:transport:TEST123", b"exec:screencap -p"])

    @patch("adb_service.socket.create_connection")
    def test_rejected_target_transport_never_runs_command(self, create):
        conn = create.return_value.__enter__.return_value
        conn.recv.side_effect = [b"FAIL", b"0007", b"offline"]
        with self.assertRaisesRegex(RuntimeError, "offline"):
            android_probe._shell(5038, "TEST123", "getprop ro.product.model")
        self.assertEqual(conn.sendall.call_count, 1)

    @patch("android_probe.apps")
    @patch("android_probe.devices")
    def test_bridge_pin_and_port_survive_separate_requests(self, devices, apps):
        devices.return_value = [dict(id="TEST123", name="Phone", version="17", adb_port=5038),
                                dict(id="other", name="Phone", version="15", adb_port=5037)]
        bridge = app.Bridge(Path("."), preference={"serial": "TEST123", "auto_connect": True})
        target = dict(platform="Android", serial="TEST123")
        self.assertEqual(len(bridge._request("devices", target)), 1)
        with self.assertRaises(ValueError):
            bridge._request("apps", dict(target, serial="other"))
        bridge._request("apps", target)
        apps.assert_called_once_with(5038, "TEST123")
        devices.side_effect = RuntimeError("offline")
        with self.assertRaises(RuntimeError):
            bridge._request("devices", target)
        with self.assertRaises(ValueError):
            bridge._request("apps", target)

    def test_invalid_pin_blocks_any_socket(self):
        with patch("adb_service.socket.create_connection") as create:
            with self.assertRaises(ValueError):
                adb_service.discover("bad;device")
            create.assert_not_called()
