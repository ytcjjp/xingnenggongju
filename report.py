"""Write a self-contained performance report and Excel-friendly raw CSV files."""

import base64
import csv
import json
import math
import os
from pathlib import Path
import secrets
import tempfile
from contextlib import contextmanager


METRICS = {
    "fps": ("帧率", "FPS", "#07866e"),
    "frame_ms": ("平均帧间隔", "ms", "#176dc2"),
    "jank": ("卡顿", "次", "#ce7113"),
    "big_jank": ("严重卡顿", "次", "#d74159"),
    "cpu": ("应用 CPU", "%", "#4264cd"),
    "system_cpu": ("整机 CPU", "%", "#7747be"),
    "memory_mb": ("应用内存", "MiB", "#9652bc"),
    "gpu": ("整机 GPU", "%", "#d06b28"),
    "battery": ("剩余电量", "%", "#168054"),
    "temperature": ("电池温度", "°C", "#cf4b56"),
    "power_mw": ("放电功率", "mW", "#a2780d"),
    "rx_kbps": ("下载速率", "KiB/s", "#226dcc"),
    "tx_kbps": ("上传速率", "KiB/s", "#0d8697"),
}
_TIMES = ("jank", "big_jank")
_META = ("title", "device", "platform", "version", "app_id", "started", "reason", "tool_version")


def _number(value):
    if type(value) in (int, float) and math.isfinite(value):
        return value
    return None


def _cell(value):
    # Excel may interpret untrusted text (including an app name) as a formula.
    if isinstance(value, str) and (value.startswith(("\r", "\n", "\t")) or
                                   value.lstrip(" \r\n\t\ufeff\u200b").startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠"))):
        return "'" + value
    return value


@contextmanager
def _output(path, encoding="utf-8"):
    """Do not leave a partial file in place if a write fails."""
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False,
                                     newline="", encoding=encoding) as f:
        temp = Path(f.name)
        try:
            yield f
            f.close()
            os.replace(temp, path)
        finally:
            f.close()
            temp.unlink(missing_ok=True)


def _csv(path, headings, rows):
    with _output(path, "utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(headings)
        writer.writerows([_cell(v) for v in row] for row in rows)


def _screenshot(folder, name):
    # Imported or recovered sessions must not be able to embed arbitrary files.
    if not name.lower().endswith(".png") or any(c in name for c in "/\\:\0"):
        return None
    try:
        path = (folder / name).resolve(strict=True)
        if path.parent != folder or not path.is_file():
            return None
        raw = path.read_bytes()
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _summary(rows, target):
    result = {"samples": len(rows)}
    for key in METRICS:
        values = [r[key] for r in rows if key in r]
        result[key] = None
        if values:
            result[key] = sum(values) if key in _TIMES else round(math.fsum(values) / len(values), 2)
        if key == "fps":
            result["fps_samples"] = len(values)
            result["low_fps_pct"] = round(sum(x < target * 0.9 for x in values) * 100 / len(values), 2) if values else None
        elif key == "memory_mb":
            result["peak_memory_mb"] = max(values, default=None)
    frames = sorted(ms for r in rows for ms in r.get("frames_ms", ()))
    result["p95_frame_ms"] = round(frames[math.ceil(0.95 * len(frames)) - 1], 3) if frames else None
    result["frames"] = len(frames)
    return result


def write_report(folder: Path, meta: dict, rows: list[dict], events: list[dict]) -> dict:
    """Export a session; absent or invalid metrics stay missing, never zero."""
    folder = Path(folder).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    info = {key: str(meta.get(key) or "") for key in _META}
    target = _number(meta.get("target_fps")) or 60
    info.update(target_fps=target if target > 0 else 60, demo=bool(meta.get("demo")),
                interval=max(0.01, _number(meta.get("interval")) or 1))
    samples, timeline = [], []
    for row in rows:
        sample = {key: row[key] for key in METRICS if _number(row.get(key)) is not None}
        sample["t"] = max(0, _number(row.get("t")) or 0)
        for key in ("source", "note"):
            if row.get(key):
                sample[key] = str(row[key])
        frames = [ms for ms in row.get("frames_ms") or () if _number(ms) is not None and ms > 0]
        if frames:
            sample["frames_ms"] = frames
        samples.append(sample)
    for e in events:
        event = {k: str(e.get(k) or "") for k in ("type", "label", "file")}
        event["t"] = max(0, _number(e.get("t")) or 0)
        if event["type"] == "shot":
            event["image"] = _screenshot(folder, event["file"])
        timeline.append(event)
    samples.sort(key=lambda r: r["t"])
    timeline.sort(key=lambda e: e["t"])
    info["duration"] = max(_number(meta.get("duration")) or 0,
                           samples[-1]["t"] if samples else 0, timeline[-1]["t"] if timeline else 0)
    summary = _summary(samples, info["target_fps"])
    keys = ["t", *METRICS, "source", "note"]
    _csv(folder / "samples.csv", ["时间 (s)", *(f"{name} ({unit})" for name, unit, _ in METRICS.values()), "来源", "备注"],
         ([r.get(k) for k in keys] for r in samples))
    _csv(folder / "events.csv", ["时间 (s)", "类型", "说明", "截图文件"],
         ((e["t"], e["type"], e["label"], e["file"]) for e in timeline))
    if summary["frames"]:
        _csv(folder / "frames.csv", ["所在样本时间 (s)", "样本内序号", "帧间隔 (ms)"],
             ((r["t"], i, ms) for r in samples for i, ms in enumerate(r.get("frames_ms", ()), 1)))

    template = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    head, body = template.replace("{{NONCE}}", secrets.token_hex(16)).split("{{PERF_DATA}}")
    data = {"meta": info, "rows": samples, "events": timeline, "metrics": METRICS}
    # JSON lives in a non-executable script tag. Escaping '<' also covers
    # closing tags regardless of case and protects against HTML comments.
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")
    with _output(folder / "report.html") as f:
        f.write(head)
        f.write(payload)
        f.write(body)
    return summary
