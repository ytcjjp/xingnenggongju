"""Offline integration tests for the WebView API, sampler thread and local journal."""

import base64
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock, patch

import app
import recorder


PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8"
                       "/x8AAwMCAO+jRZkAAAAASUVORK5CYII=")
OPTIONS = dict(target_fps=60, interval=5, limit=0, platform="Android", serial="FAKE_SERIAL",
               app_id="com.example.test", title="  测试用例 / 首场  ")


class RecorderTests(unittest.TestCase):
    def setUp(self):
        build = Path(__file__).resolve().parent / ".build"
        build.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(TemporaryDirectory(dir=build))) / "本地报告"
        self.root.mkdir()
        self.api = app.Bridge(self.root)
        self.shell_open = self.enterContext(patch.object(app.os, "startfile", create=True))
        self.android = self.enterContext(patch.object(app, "android_probe"))
        self.ios = Mock()
        self.enterContext(patch.dict(sys.modules, {"ios_probe": self.ios}))
        self.enterContext(patch.object(app, "adb_path", return_value="fake-adb"))
        self.android.devices.return_value = [dict(id=OPTIONS["serial"], name="离线手机", version="12")]
        self.android.apps.return_value = [dict(id=OPTIONS["app_id"], name="演示应用")]
        self.android.Probe.return_value.sample.return_value = dict(
            fps=50, cpu=0, frames_ms=[20, 20], source="模拟探针")
        self.android.screenshot.return_value = PNG
        self.addCleanup(self.stop_current)

    def stop_current(self):
        run = self.api._rec
        if run and not run.done.is_set():
            run.stop()
            self.assertTrue(run.done.wait(5), "sampling thread did not stop")

    def call(self, action, **data):
        result = self.api.request(action, data)
        self.assertTrue(result["ok"], result)
        return result["value"]

    def rejected(self, action, **data):
        result = self.api.request(action, data)
        self.assertFalse(result["ok"], (action, data, result))
        self.assertTrue(result["error"])
        return result["error"]

    def wait_rows(self, count):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            current = self.call("status")
            if current["count"] >= count:
                return current
            if current["state"] in ("failed", "done"):
                break
            time.sleep(0.01)
        self.fail(f"Did not receive {count} rows: {self.call('status')}")

    def start_android(self):
        self.call("devices", platform="Android")
        return self.call("start", **OPTIONS)["key"]

    def finish(self, key):
        self.call("stop", key=key)
        self.assertTrue(self.api._rec.done.wait(5))
        return self.call("status")

    def test_offline_demo_and_device_guard(self):
        self.api = app.Bridge(self.root, offline=True)
        self.assertEqual(self.call("status"), {"state": "idle"})
        for platform in ("Android", "iOS"):
            for action in ("devices", "apps", "mount", "start"):
                self.assertIn("离线", self.rejected(action, **dict(OPTIONS, platform=platform)))
        key = self.call("start", **OPTIONS, demo=True)["key"]
        self.wait_rows(1)
        self.rejected("shot", key=key)
        result = self.finish(key)
        self.assertTrue(result["meta"]["demo"])
        self.assertEqual(result["meta"]["app_id"], "demo.local")
        self.assertIn("演示", result["rows"][0]["source"])
        self.assertEqual(self.android.mock_calls, [])
        self.assertEqual(self.ios.mock_calls, [])
        self.call("report", key=key)
        self.shell_open.assert_not_called()

    def test_scan_validate_start_and_history(self):
        self.rejected("start", **OPTIONS)
        self.rejected("apps", **OPTIONS)
        self.assertEqual(self.call("devices", **OPTIONS), self.android.devices.return_value)
        self.assertEqual(self.call("apps", **OPTIONS), self.android.apps.return_value)
        for bad in (dict(target_fps=0), dict(interval=3), dict(limit=-1), dict(limit=86401),
                    dict(app_id="a; b"), dict(serial="not-scanned")):
            self.rejected("start", **dict(OPTIONS, **bad))
        self.android.Probe.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])
        key = self.call("start", **OPTIONS)["key"]
        view = self.wait_rows(1)
        self.assertEqual(view["meta"]["title"], OPTIONS["title"].strip())
        self.assertEqual(view["rows"][0]["cpu"], 0)
        self.assertNotIn("frames_ms", view["rows"][0])
        self.assertEqual(self.call("history"), [])
        self.rejected("devices", **OPTIONS)
        self.rejected("start", **OPTIONS)
        self.rejected("recover", key=key)
        self.rejected("stop", key="stale")
        self.assertEqual(self.call("status")["state"], "recording")
        self.call("mark", key=key, label="  第一关  ")
        result = self.finish(key)
        self.assertEqual((result["state"], result["error"]), ("done", ""))
        self.assertEqual(result["events"][0]["label"], "第一关")
        self.assertEqual(result["stats"]["frames"], 2)
        self.assertIsNone(result["stats"]["gpu"])
        self.assertEqual(result["stats"]["cpu"], 0)
        self.android.Probe.return_value.close.assert_called_once()
        self.rejected("pause", key=key)
        info, = self.call("history")
        self.assertTrue(info["complete"])
        self.assertFalse(info["demo"])
        self.assertNotIn(OPTIONS["serial"], json.dumps(info))
        folder = self.root / key
        for name in ["capture.jsonl", "samples.csv", "events.csv", "frames.csv", "session.json", "report.html"]:
            self.assertGreater((folder / name).stat().st_size, 10)
        self.call("report", key=key)
        self.shell_open.assert_called_once_with(folder / "report.html")
        self.call("folder", key=key)
        self.shell_open.assert_called_with(folder)
        self.call("folder")
        self.shell_open.assert_called_with(self.root)

    def test_pause_discards_inflight_sample_and_resets_probe(self):
        entered, release, closed = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def slow_sample():
            entered.set()
            if not release.wait(4):
                raise RuntimeError("test timeout")
            return dict(fps=999, source="已暂停的旧样本")

        first, second = Mock(), Mock()
        first.sample.side_effect = slow_sample
        first.close.side_effect = closed.set
        second.sample.return_value = dict(fps=30, memory_mb=100)
        self.android.Probe.side_effect = [first, second]
        key = self.start_android()
        self.assertTrue(entered.wait(3))
        paused = self.call("pause", key=key)
        self.assertEqual(paused["state"], "paused")
        release.set()
        self.assertTrue(closed.wait(3))
        self.rejected("pause", key=key)
        self.rejected("shot", key=key)
        self.call("mark", label="", key=key)
        self.assertEqual(self.call("status")["duration"], paused["duration"])
        self.assertEqual(self.call("status")["count"], 0)
        self.call("resume", key=key)
        self.rejected("resume", key=key)
        self.assertEqual(self.wait_rows(1)["mean"], {"fps": 30, "memory_mb": 100})
        result = self.finish(key)
        self.assertEqual([e["type"] for e in result["events"]], ["pause", "mark", "resume"])
        self.assertEqual(result["stats"]["fps"], 30)
        second.close.assert_called_once()
        self.assertNotIn("已暂停的旧样本", (self.root / key / "capture.jsonl").read_text(encoding="utf-8"))

    def test_screenshot_failure_unlock_and_success(self):
        key = self.start_android()
        self.wait_rows(1)
        self.android.screenshot.side_effect = [b"incomplete", PNG]
        self.assertIn("PNG", self.rejected("shot", key=key))
        self.assertEqual(list((self.root / key).glob("*.png")), [])
        view = self.call("shot", key=key)
        event, = view["events"]
        self.assertEqual(event["type"], "shot")
        self.assertEqual((self.root / key / event["file"]).read_bytes(), PNG)
        self.finish(key)
        html = (self.root / key / "report.html").read_text(encoding="utf-8")
        self.assertIn(base64.b64encode(PNG).decode(), html)

    def test_pause_during_capture_discards_image(self):
        key = self.start_android()
        self.wait_rows(1)

        def capture(adb, serial):
            self.assertEqual((adb, serial), ("fake-adb", OPTIONS["serial"]))
            self.rejected("shot", key=key)
            self.call("pause", key=key)
            return PNG

        self.android.screenshot.side_effect = capture
        self.assertIn("略过", self.rejected("shot", key=key))
        self.assertEqual(list((self.root / key).glob("*.png")), [])
        self.assertEqual(self.finish(key)["state"], "done")

    def test_ios_requires_confirmation_and_uses_selected_device(self):
        options = dict(OPTIONS, platform="iOS", app_id="net.sample.X-1")
        self.ios.devices.return_value = [dict(id=options["serial"], name="模拟 iPhone", version="17.0")]
        self.ios.Probe.return_value.sample.return_value = dict(memory_mb=240, fps=None)
        self.ios.mount.return_value = "ready"
        self.call("devices", **options)
        self.rejected("mount", **options)
        self.ios.mount.assert_not_called()
        self.assertEqual(self.call("mount", confirmed=True, **options), "ready")
        self.ios.mount.assert_called_once_with(options["serial"])
        self.call("start", **options)
        self.wait_rows(1)
        self.assertTrue(self.api._on_close())
        self.ios.Probe.assert_called_once_with(options["serial"], options["app_id"])
        self.assertEqual(self.call("status")["reason"], "关闭窗口")
        self.assertIsNone(self.call("status")["stats"]["fps"])
        self.assertEqual(self.android.mock_calls, [])

    def test_interruption_keeps_valid_rows_and_error_event(self):
        self.android.Probe.return_value.sample.side_effect = [
            {"fps": 42, "frames_ms": [21, 25]}, RuntimeError("测试断连")]
        self.call("devices", **OPTIONS)
        self.call("start", **dict(OPTIONS, interval=1))
        self.assertTrue(self.api._rec.done.wait(5))
        view = self.call("status")
        self.assertEqual((view["state"], view["reason"]), ("done", "采集中断"))
        self.assertEqual((view["count"], view["stats"]["fps"]), (1, 42))
        self.assertIn("测试断连", view["error"])
        self.assertEqual(view["events"][-1]["type"], "error")
        self.assertTrue(self.call("history")[0]["complete"])
        self.android.Probe.return_value.close.assert_called_once()

    def test_report_failure_recover_partial_journal(self):
        with patch.object(recorder, "write_report", side_effect=OSError("模拟磁盘空间不足")):
            key = self.start_android()
            self.wait_rows(1)
            self.call("mark", key=key, label="保留场景")
            failed = self.finish(key)
        self.assertEqual(failed["state"], "failed")
        self.assertIn("恢复", failed["error"])
        self.assertFalse(self.call("history")[0]["complete"])
        self.rejected("report", key=key)
        journal = self.root / key / "capture.jsonl"
        with journal.open("ab") as stream:
            stream.write(b'{"t":2,"fps":')
        data = journal.read_bytes()
        stats = self.call("recover", key=key)
        self.assertEqual(stats["fps"], 50)
        self.assertEqual(stats["samples"], 1)
        self.assertEqual(journal.read_bytes(), data)
        self.assertIn("保留场景", (journal.parent / "events.csv").read_text(encoding="utf-8-sig"))
        self.assertTrue(self.call("history")[0]["complete"])
        self.rejected("recover", key=key)

    def test_local_paths_reject_traversal_and_unrelated_directories(self):
        outside = self.root.parent / "20261202-123456-abcdef01"
        outside.mkdir()
        (outside / "report.html").write_text("private", encoding="utf-8")
        (self.root / "report.html").write_text("not a session", encoding="utf-8")
        for key in ("..", "../" + outside.name, "..\\" + outside.name, str(outside),
                    "20261202-123456-abcdef01/.", outside.name, "other", "20261202-123456-abcdef01:stream"):
            for action in ("folder", "report", "recover"):
                self.rejected(action, key=key)
        self.rejected("report")
        self.rejected("recover")
        self.shell_open.assert_not_called()
        invalid = self.root / "20261205-010000-aaaaaaaa"
        invalid.mkdir()
        (invalid / "session.json").write_text('{"incomplete":', encoding="utf-8")
        self.assertEqual(self.call("history"), [])
        self.assertEqual((outside / "report.html").read_text(encoding="utf-8"), "private")

    def test_atomic_session_save_preserves_unrelated_file_and_previous_contents(self):
        metadata = self.root / "session.json"
        unrelated = self.root / "session.tmp"
        unrelated.write_text("keep", encoding="utf-8")
        recorder.save_json(metadata, {"state": "完整"})
        with self.assertRaises(ValueError):
            recorder.save_json(metadata, {"state": float("nan")})
        self.assertEqual(recorder.read_json(metadata), {"state": "完整"})
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "keep")
        self.assertEqual(set(self.root.iterdir()), {metadata, unrelated})

    def test_duration_limit_stops_before_next_long_interval(self):
        self.call("devices", **OPTIONS)
        self.call("start", **dict(OPTIONS, limit=1))
        self.assertTrue(self.api._rec.done.wait(4))
        view = self.call("status")
        self.assertEqual(view["reason"], "已到设定时长")
        self.assertEqual((view["state"], view["count"]), ("done", 1))
        self.assertGreaterEqual(view["duration"], 1)


if __name__ == "__main__":
    unittest.main()
