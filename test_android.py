"""Offline parser, state and subprocess tests. Never start a real ADB server."""

import subprocess
import unittest
from unittest.mock import patch

import android_probe as android


def _batch_output(**sections):
    return "".join(f"\n::PB:{k}::\n{v}\n" for k, v in sections.items()) + "\n::PB:end::\n"


def _stat(user, start=345):
    return f"123 (sample ) name) S 1 2 3 4 5 6 7 8 9 10 {user} 8 0 0 0 0 0 0 {start} 0"


def _sample(i):
    return _batch_output(
        pid="123", cpu=f"cpu  {10+40*i} 20 10 {500 + 60*i} 2 0 0 0 99 0",
        process=_stat(40 + i*20), memory=" App Summary\n TOTAL PSS: 204,800   TOTAL RSS: 871000",
        network=f"wlan0: {1024*i} 1 0 0 0 0 0 0 {2048*i} 1 0 0 0 0 0 0\n"
                f"  lo: {9000*i} 0 0 0 0 0 0 0 {5000*i} 0 0 0 0 0 0 0",
        battery="status: 3\n  level: 52\n  scale: 100\n  voltage: 4000\n  temperature: 361",
        current="-600000", gpu="360 900",
        sf0="16666667\n" + "".join(f"1\t{n * 20_000_000}\t3\n" for n in range(1, 7 + i*3)))


class DiscoveryTests(unittest.TestCase):
    @patch.object(android.adb_service, "query")
    @patch.object(android, "_run")
    @patch.object(android, "_shell")
    def test_devices(self, shell, run, query):
        query.side_effect = ["0020", "", "0029", "A123 device model:Pixel_5 transport_id:3\nABCD offline\n"]
        shell.return_value = "13\n\n\nPixel 5\n"
        self.assertEqual(android.devices("adb"), [{"id": "A123", "name": "Pixel 5", "version": "13", "adb_port":5038}])
        self.assertEqual(shell.call_args.args[:2], (5038, "A123"))
        run.assert_not_called()
        query.side_effect = ["0020", "ABCD unauthorized transport_id:1", ConnectionRefusedError()]
        with self.assertRaisesRegex(RuntimeError, "未授权"):
            android.devices("adb")

    @patch.object(android, "_shell")
    def test_packages(self, shell):
        shell.return_value = _batch_output(focus="mCurrentFocus=Window{123 u0 com.foo.top/.Main}",
                                           user="package:com.a\npackage:com.foo.top",
                                           all="package:com.foo.top\npackage:com.a\npackage:com.os")
        apps = android.apps("adb", "192.168.1.2:5555")
        self.assertEqual([r["id"] for r in apps], ["com.foo.top", "com.a", "com.os"])
        self.assertIn("前台", apps[0]["name"])
        self.assertIn("系统", apps[-1]["name"])
        shell.return_value = "::PB:all::\npackage:foo"
        with self.assertRaisesRegex(RuntimeError, "不完整"):
            android.apps("adb", "ABC")

    @patch.object(android.subprocess, "run")
    def test_invalid_inputs_do_not_execute(self, run):
        for pkg in ("x; echo foo", "-help", "com.$abc", "", "a b", "a/b", "test\nfoo"):
            with self.assertRaises(ValueError):
                android.Probe("adb", "ABC", pkg)
        for serial in ("; echo", "", "-h", None):
            with self.assertRaises(ValueError):
                android.screenshot("adb", serial)
        run.assert_not_called()

    @patch.object(android.subprocess, "run")
    def test_screen_and_subprocess_errors(self, run):
        png = b"\x89PNG\r\n\x1a\nbinary\x00IEND\xaeB\x60\x82"
        run.return_value = subprocess.CompletedProcess([], 0, png, b"")
        self.assertEqual(android.screenshot("adb", "ABC"), png)
        self.assertEqual(run.call_args.args[0], ["adb", "-s", "ABC", "exec-out", "screencap", "-p"])
        self.assertGreater(run.call_args.kwargs["timeout"], 0)
        run.return_value = subprocess.CompletedProcess([], 0, png[:-1], b"")
        with self.assertRaisesRegex(RuntimeError, "PNG"):
            android.screenshot("adb", "ABC")
        run.return_value = subprocess.CompletedProcess([], 1, b"", b"device offline")
        with self.assertRaisesRegex(RuntimeError, "offline"):
            android.screenshot("adb", "ABC")
        run.side_effect = subprocess.TimeoutExpired(["adb"], 8)
        with patch.object(android.adb_service, "query", side_effect=ConnectionRefusedError()), self.assertRaisesRegex(RuntimeError, "超时"):
            android.devices("adb")


class MiniProgramTests(unittest.TestCase):
    @patch.object(android, "_shell")
    def test_appbrand_selection(self, shell):
        shell.return_value = _batch_output(
            focus="mCurrentFocus=Window{ab u0 com.tencent.mm/com.tencent.mm.plugin.appbrand.ui.AppBrandUI1}",
            user="package:com.tencent.mm", all="package:com.tencent.mm")
        apps = android.apps(5038, "TEST123")
        self.assertEqual(apps[0]["id"], "com.tencent.mm:appbrand1")
        self.assertIn("前台", apps[0]["name"])
        self.assertEqual(apps[1]["id"], "com.tencent.mm")

    def test_layer_state_and_process_isolation(self):
        name = "abc SurfaceView[com.tencent.mm/com.tencent.mm.plugin.appbrand.ui.AppBrandUI1](BLAST) 12-22 10:00:00.001#123"
        listing = "\n".join("RequestedLayerState{" + entry + " parentId=10 z=1}"
                            for entry in (name, name.replace("UI1", "UI12"), "Background for " + name))
        self.assertEqual(android._layers(listing, "com.tencent.mm:appbrand1"), [name])
        self.assertEqual(android._layers(listing, "com.tencent.mm:appbrand2"), [])
        with self.assertRaises(ValueError):
            android.Probe(5038, "TEST123", "com.tencent.mm:appbrand1;id")

    @patch.object(android, "_shell", return_value="")
    @patch.object(android, "_batch")
    def test_no_substitution_of_wechat_ui_frames(self, batch, shell):
        batch.return_value = dict(pid="123", cpu="", process="", network="", battery="", current="", gpu="", memory="")
        row = android.Probe(5038, "TEST123", "com.tencent.mm:appbrand1").sample()
        self.assertNotIn("fps", row)
        self.assertNotIn("gfx", batch.call_args.args[2])
        self.assertIn("pidof com.tencent.mm:appbrand1", batch.call_args.args[2]["pid"])


class FrameTests(unittest.TestCase):
    def test_surface_is_stable_with_ui_overlay_and_changes_on_stale_surface(self):
        game = ("SurfaceView#game", [960_000_000, 980_000_000])
        ui = ("UI#1", [1_000_000_000])
        self.assertEqual(android._active_surface([ui, game], "UI#1"), game)
        ui[1].append(1_500_000_000)
        self.assertEqual(android._active_surface([ui, game], game[0]), ui)
        self.assertEqual(android._active_surface([("UI", [])], None), ("", []))

    def test_surface_types_and_sentinels(self):
        lines = ("com.demo/.Main#2\nSurfaceView[com.demo/.Game](BLAST)#5\n"
                 "Background for SurfaceView[com.demo/.Game]#6\ncom.demo.pro/.Game\nxcom.demo/.Game")
        self.assertEqual(android._layers(lines, "com.demo"),
                         ["SurfaceView[com.demo/.Game](BLAST)#5", "com.demo/.Main#2"])
        self.assertEqual(android._surface_times("16666666\n0 0 0\n1 9223372036854775807 3\n"
                                               "1 3000 0\n4 2000 1\n7 3000 5\n"), [2000, 3000])

    def test_gfx_completion_header_and_one_window(self):
        text = ("Flags,IntendedVsync,FrameCompleted,\n0,2,111,\n0,5,222,\n"
                "---PROFILEDATA---\nFlags,FrameCompleted,Another\n1,900,0\n0,678,5\n"
                "0,9223372036854775807,0\n0,456,0\n")
        self.assertEqual(android._gfx_times(text), [456, 678])

    def test_prime_count_once_and_rollover(self):
        frames = android._Frames()
        notes = []
        ms = lambda *args: [n * 1_000_000 for n in args]
        self.assertEqual(frames.read("a", ms(1, 3, 5), notes), {})
        self.assertEqual(frames.read("a", ms(1, 3, 5), notes), {})
        normal = frames.read("a", ms(1, 3, 5, 25, 45, 65), notes)
        self.assertEqual(normal["fps"], 50)
        self.assertEqual(normal["frames_ms"], [20, 20, 20])
        slow = frames.read("a", ms(25, 45, 65, 205), notes)
        self.assertEqual((slow["jank"], slow["big_jank"]), (1, 1))
        self.assertEqual(frames.read("a", ms(25, 45, 65, 205), notes)["fps"], 0)
        rollover = frames.read("a", ms(700, 720, 740), notes)
        self.assertEqual(rollover["frames_ms"], [20, 20])
        self.assertIn("未完整", notes[-1])
        self.assertEqual(frames.read("b", ms(800, 820, 840), notes), {})

    def test_regular_low_fps_is_not_jank(self):
        frames = android._Frames()
        frames.read("a", [1], [])
        result = frames.read("a", [1 + 100_000_000*i for i in range(15)], [])
        self.assertEqual((result["fps"], result["jank"]), (10, 0))

    def test_idle_time_included_in_sampling_window(self):
        frames = android._Frames()
        frames.read("a", [1], [], 10)
        burst = frames.read("a", [1, 20_000_001, 40_000_001], [], 11)
        self.assertEqual((burst["fps"], burst["frame_ms"]), (2, 20))
        still = frames.read("a", [1, 20_000_001, 40_000_001], [], 12)
        self.assertEqual(still["fps"], 0)
        resumed = frames.read("a", [40_000_001, 2_040_000_001], [], 13)
        self.assertEqual((resumed["fps"], resumed["frame_ms"]), (1, 2000))


class ProbeTests(unittest.TestCase):
    @patch.object(android, "_shell")
    def test_full_batch(self, shell):
        shell.side_effect = ["SurfaceView[com.demo/.Game](BLAST)#5", _sample(0), _sample(1)]
        probe = android.Probe("adb", "phone", "com.demo")
        with patch.object(android.time, "monotonic", side_effect=[10, 10, 10.1, 11, 11.1]):
            first, second = probe.sample(), probe.sample()
        self.assertNotIn("cpu", first)
        self.assertNotIn("fps", first)
        self.assertNotIn("rx_kbps", first)
        self.assertEqual(second, {
            "source": "SurfaceFlinger", "fps": 3, "frame_ms": 20, "frames_ms": [20, 20, 20],
            "jank": 0, "big_jank": 0, "cpu": 20, "system_cpu": 40, "memory_mb": 200,
            "gpu": 40, "temperature": 36.1, "battery": 52, "power_mw": 2400,
            "rx_kbps": 1, "tx_kbps": 2, "note": "",
        })
        script = shell.call_args.args[2]
        self.assertIn("p=$(pidof com.demo); p=" + "$" + "{p%% *}", script)
        self.assertIn("--latency 'SurfaceView[com.demo/.Game](BLAST)#5'", script)
        probe.close()
        with self.assertRaisesRegex(RuntimeError, "结束"):
            probe.sample()

    @patch.object(android, "_shell")
    def test_absent_permissions_and_gfx_fallback(self, shell):
        data = dict(pid="123", cpu="", process="", memory="TOTAL: 1024", network="", gpu="91 %",
                    battery="level: 40\nscale: 50\nstatus: 2\nvoltage: 4000", current="900000",
                    gfx="Flags,FrameCompleted,\n0,400000000,\n")
        shell.side_effect = [
            "", _batch_output(**data),
            _batch_output(**dict(data, gfx=data["gfx"] + "0,420000000,\n"), cores="8",
                          fallback="  120% 123/com.demo: 80% user + 40% kernel\n42% TOTAL: 20% user"),
            _batch_output(**dict(data, pid=""), cores="8", fallback=""),
        ]
        probe = android.Probe("adb", "phone", "com.demo")
        first = probe.sample()
        self.assertEqual(first["source"], "gfxinfo")
        self.assertNotIn("power_mw", first)
        self.assertNotIn("system_cpu", first)
        self.assertNotIn("temperature", first)
        self.assertEqual((first["memory_mb"], first["gpu"], first["battery"]), (1, 91, 80))
        second = probe.sample()
        self.assertEqual((second["cpu"], second["system_cpu"], second["fps"]), (15, 42, 50))
        self.assertIn("回退", second["note"])
        self.assertIn("主进程", probe.sample()["note"])

    def test_counter_resets(self):
        result = {}
        old = android._network("eth0: 2000 0 0 0 0 0 0 0 2000", None, 1, result)
        android._network("eth0: 1100 0 0 0 0 0 0 0 1100", old, 2, result)
        self.assertEqual(result, {})
        data = {"cpu": "cpu 50 20 0 1000 0", "process": _stat(99), "pid": "123"}
        prior = android._cpu(data, None, result, [])
        data.update(cpu="cpu 80 20 0 1020 0", process=_stat(100, start=500))
        android._cpu(data, prior, result, [])
        self.assertNotIn("cpu", result)
        self.assertEqual(result["system_cpu"], 60)


if __name__ == "__main__":
    unittest.main()
