import base64
import csv
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from report import write_report


class ReportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name) / "性能报告"
        self.folder.mkdir()

    def csv(self, name):
        with (self.folder / name).open(encoding="utf-8-sig", newline="") as f:
            return list(csv.reader(f))

    def payload(self):
        html = (self.folder / "report.html").read_text(encoding="utf-8")
        payload = re.search(r'<script id="data"[^>]*>(.*?)</script>', html, flags=re.S)
        self.assertIsNotNone(payload)
        self.assertNotIn("{{NONCE}}", html)
        self.assertNotIn("{{PERF_DATA}}", html)
        return json.loads(payload[1])

    def test_empty(self):
        summary = write_report(self.folder, {}, [], [])
        self.assertEqual(summary["samples"], 0)
        self.assertIsNone(summary["fps"])
        self.assertIsNone(summary["jank"])
        self.assertIsNone(summary["p95_frame_ms"])
        self.assertFalse((self.folder / "frames.csv").exists())
        self.assertEqual(len(self.csv("samples.csv")), 1)
        self.assertEqual(self.payload()["rows"], [])

    def test_order_zero_missing_and_percentiles(self):
        rows = [
            {"t": 3, "fps": 54, "cpu": 0, "jank": 2, "big_jank": 1, "memory_mb": 320},
            {"t": 2, "fps": None, "cpu": 24, "gpu": float("nan"), "frames_ms": [None, 0, -1, 20]},
            {"t": 1, "fps": 0, "jank": 0, "memory_mb": 200, "frames_ms": list(range(1, 20))},
        ]
        out = write_report(self.folder, {"target_fps": 60, "duration": 2}, rows, [{"t": 4, "type": "pause"}])
        self.assertEqual(out["fps_samples"], 2)
        self.assertEqual(out["fps"], 27)
        self.assertEqual(out["low_fps_pct"], 50)
        self.assertEqual(out["jank"], 2)
        self.assertEqual(out["big_jank"], 1)
        self.assertEqual(out["cpu"], 12)
        self.assertEqual(out["memory_mb"], 260)
        self.assertEqual(out["peak_memory_mb"], 320)
        self.assertIsNone(out["gpu"])
        self.assertEqual(out["frames"], 20)
        self.assertEqual(out["p95_frame_ms"], 19)
        payload = self.payload()
        self.assertEqual(payload["meta"]["duration"], 4)
        self.assertEqual([r["t"] for r in payload["rows"]], [1, 2, 3])
        self.assertNotIn("gpu", payload["rows"][1])
        self.assertEqual(self.csv("frames.csv")[-1], ["2", "1", "20"])
        self.assertEqual(self.csv("samples.csv")[1][:2], ["1", "0"])
        self.assertEqual(self.csv("samples.csv")[2][:2], ["2", ""])

    def test_untrusted_text_and_screenshot_paths(self):
        png = b"\x89PNG\r\n\x1a\nEXAMPLE"
        (self.folder / "ok.png").write_bytes(png)
        (self.folder.parent / "private.png").write_bytes(png)
        (self.folder / "bad.png").write_bytes(b"not PNG")
        malicious = "</ScRiPt><script>alert('not trusted')</script>"
        events = [{"t": 0, "type": "shot", "file": p, "label": "=SUM(A1:A2)"}
                  for p in ("ok.png", "../private.png", "..\\private.png", "bad.png", "missing.png")]
        write_report(self.folder, {"title": malicious, "serial": "private", "demo": True},
                     [{"t": 1, "note": "\t+abc\nfoo", "source": "  @formula", "temperature": -2}], events)
        payload = self.payload()
        self.assertEqual(payload["meta"]["title"], malicious)
        self.assertNotIn("serial", payload["meta"])
        self.assertTrue(payload["meta"]["demo"])
        self.assertNotIn(malicious, (self.folder / "report.html").read_text(encoding="utf-8"))
        self.assertEqual(payload["events"][0]["image"], "data:image/png;base64," + base64.b64encode(png).decode())
        self.assertTrue(all(e["image"] is None for e in payload["events"][1:]))
        self.assertEqual(self.csv("events.csv")[1][2], "'=SUM(A1:A2)")
        row = self.csv("samples.csv")[1]
        self.assertEqual(row[-2:], ["'  @formula", "'\t+abc\nfoo"])
        self.assertIn("-2", row)


if __name__ == "__main__":
    unittest.main()
