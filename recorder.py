"""Recording, local journal and offline report lifecycle. No USB work at startup."""
from collections import deque
from datetime import datetime
import json
import math
import os
from pathlib import Path
import random
import re
import secrets
import threading
import tempfile
import time

from report import METRICS, write_report


RUN_ID = re.compile(r"\d{8}-\d{6}-[a-f0-9]{8}")


def save_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False, encoding="utf-8") as f:
        tmp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, allow_nan=False, indent=2)
            f.close()
            os.replace(tmp, path)
        finally:
            f.close()
            tmp.unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def folder_for(root, key):
    if not isinstance(key, str) or not RUN_ID.fullmatch(key):
        raise ValueError("无效的报告编号")
    folder = (root / key).resolve()
    if folder.parent != root.resolve() or not folder.is_dir():
        raise ValueError("未找到本地报告目录")
    return folder


def history(root, active=None):
    items = []
    for path in sorted(root.iterdir(), reverse=True):
        if not RUN_ID.fullmatch(path.name) or path.name == active:
            continue
        try:
            folder = folder_for(root, path.name)
            info = read_json(folder / "session.json")
            if not isinstance(info, dict):
                continue
            complete = "stats" in info and (folder / "report.html").is_file()
            items.append(dict(info, key=folder.name, complete=complete))
        except (ValueError, OSError):
            continue
    return items


def finish(folder, info, rows, events):
    stats = write_report(folder, info, rows, events)
    save_json(folder / "session.json", dict(info, stats=stats))
    return stats


def recover(folder):
    info = read_json(folder / "session.json")
    if "stats" in info and (folder / "report.html").is_file():
        raise ValueError("这份报告已经生成")
    rows, events = [], []
    with (folder / "capture.jsonl").open("rb") as raw:
        for line in raw:
            try:
                item = json.loads(line)
            except ValueError:
                continue  # an interrupted final write
            if isinstance(item, dict) and isinstance(item.get("t"), (int, float)):
                (events if "type" in item else rows).append(item)
    info.update(duration=max((x["t"] for x in rows + events), default=0), reason="从本地记录恢复")
    return finish(folder, info, rows, events)


class DemoProbe:
    """Deterministic sample data, never a fallback on hardware failure."""
    def __init__(self, target=60):
        self.target = target
        self.i = 0
        self.rand = random.Random(481)

    def sample(self):
        i, rand = self.i, self.rand.uniform
        self.i += 1
        target = self.target
        stall = 160 if i % 29 == 11 else 95 if i % 13 == 5 else 0
        dt = (1000 / target) * (1.02 + 0.035 * math.sin(i / 2) + rand(0, .055))
        frames = [round(dt * rand(.9, 1.1), 2) for _ in range(round((1000-stall) / dt))]
        if stall:
            frames.insert(5, stall)
        ms = sum(frames) / len(frames)
        return dict(fps=round(1000/ms, 1), frame_ms=round(ms, 2), frames_ms=frames,
                    cpu=round(23+math.sin(i/3)*5+rand(-3, 4)+stall/9, 1),
                    system_cpu=round(53+rand(-4, 7)+stall/8, 1), memory_mb=round(872 + 37*math.sin(i/6)+rand(-7, 9), 1),
                    gpu=round(48+rand(-8, 9)+stall/7, 1), battery=max(1, 87 - i//120),
                    temperature=round(min(41, 33.7+i*.012)+rand(-.2, .2), 1), power_mw=round(rand(2600, 3670)),
                    rx_kbps=round(rand(41, 532), 1), tx_kbps=round(rand(6, 46), 1),
                    jank=int(bool(stall)), big_jank=int(stall>125), source="演示数据 · 未连接设备")

    def close(self):
        pass


class Recording:
    def __init__(self, root, meta, make_probe, screenshot=None):
        self.meta = dict(meta, started=datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        self.folder = root / (datetime.now().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(4))
        self.make_probe, self.screenshot = make_probe, screenshot
        self.lock = threading.RLock()
        self.wake = threading.Event()
        self.cancel = threading.Event()
        self.done = threading.Event()
        self.state = "ready"
        self.tail = deque(maxlen=610)
        self.events = []
        self.rows = []
        self.stats = {}
        self.sums = {}
        self.counts = {}
        self.error = ""
        self.reason = "手动结束"
        self.paused = 0
        self.still = None
        self.generation = 0
        self.probe = None
        self.shot_busy = False
        self.duration = 0

    def start(self):
        self.folder.mkdir(parents=True)
        save_json(self.folder / "session.json", self.meta)
        self.log = (self.folder / "capture.jsonl").open("x", encoding="utf-8", buffering=1)
        self.started = time.monotonic()
        self.state = "recording"
        threading.Thread(target=self._run, name="perf-sampling", daemon=True).start()

    def _time(self):
        if self.state not in ("recording", "paused"):
            return self.duration
        return round((self.still or time.monotonic()) - self.started - self.paused, 3)

    def _store(self, item):
        self.log.write(json.dumps(item, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
        if "type" in item:
            self.events.append(item)
        else:
            self.rows.append(item)
            self.tail.append({k: v for k, v in item.items() if k != "frames_ms"})
            for k in METRICS:
                v = item.get(k)
                if type(v) in (int, float) and math.isfinite(v):
                    self.sums[k] = self.sums.get(k, 0) + v
                    self.counts[k] = self.counts.get(k, 0) + 1

    def control(self, action, label=""):
        with self.lock:
            if self.state not in ("recording", "paused"):
                raise ValueError("当前没有正在进行的测试")
            if action == "stop":
                self.stop()
                return
            if action == "mark":
                self._store(dict(t=self._time(), type="mark", label=str(label).strip()[:120] or "场景标记"))
                return
            if action == "pause" and self.still is None:
                self.still = time.monotonic()
                self.state = "paused"
            elif action == "resume" and self.still is not None:
                self.paused += time.monotonic() - self.still
                self.still = None
                self.state = "recording"
            else:
                raise ValueError("当前状态无法执行此操作")
            self.generation += 1
            if action == 'pause':
                self._cancel_probe()
            self.wake.set()
            self._store(dict(t=self._time(), type=action, label="暂停采集" if self.still else "继续采集"))

    def capture(self):
        with self.lock:
            if not self.screenshot or self.state != "recording" or self.shot_busy:
                raise ValueError("请在真机采集中截图，并等待上一张保存完成")
            self.shot_busy = True
            t, gen = self._time(), self.generation
        try:
            data = self.screenshot()
            if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("未收到有效的 PNG 截图")
            with self.lock:
                if self.state != "recording" or self.generation != gen:
                    raise ValueError("测试已暂停或结束，已略过截图")
                name = f"shot_{int(t*1000):08d}_{len(self.events)}.png"
                (self.folder / name).write_bytes(data)
                self._store(dict(t=t, type="shot", label="手机截图", file=name))
        finally:
            with self.lock:
                self.shot_busy = False

    def _cancel_probe(self):
        cancel = getattr(self.probe, 'cancel', None)
        if cancel:
            cancel()

    def stop(self, reason="手动结束"):
        with self.lock:
            if self.state in ("recording", "paused"):
                self.duration = self._time()
                self.state = "saving"
                self.reason = reason
                self.cancel.set()
                self._cancel_probe()
                self.wake.set()

    def view(self):
        with self.lock:
            mean = {k: round(v / self.counts[k], 2) for k, v in self.sums.items()}
            return dict(state=self.state, key=self.folder.name, meta=self.meta, duration=self._time(),
                        count=len(self.rows), rows=list(self.tail), events=self.events[-80:],
                        sums=dict(self.sums), mean=mean, error=self.error, reason=self.reason, stats=self.stats)

    def _run(self):
        probe, gen = None, -1
        limit = self.meta.get("limit", 0)
        try:
            while not self.cancel.is_set():
                with self.lock:
                    self.wake.clear()
                    paused, current = self.still is not None, self.generation
                    if limit and self._time() >= limit:
                        self.stop("已到设定时长")
                        break
                if probe is not None and current != gen:
                    probe.close()
                    probe = None  # reset deltas, never count frames recorded during a pause
                if paused:
                    self.wake.wait()
                    continue
                start = time.monotonic()
                try:
                    if probe is None:
                        gen = current
                        probe = self.make_probe()
                    with self.lock:
                        self.probe = probe
                        if self.cancel.is_set() or self.generation != current:
                            continue
                    row = probe.sample()
                except Exception:
                    if self.cancel.is_set() or self.generation != current:
                        continue
                    raise
                with self.lock:
                    if current != self.generation or self.cancel.is_set():
                        continue
                    self._store(dict(row, t=self._time()))
                    delay = self.meta["interval"] - (time.monotonic()-start)
                    if limit:
                        delay = min(delay, limit-self._time())
                self.wake.wait(max(0, delay))
        except Exception as exc:
            with self.lock:
                self.error = str(exc)[:500] or type(exc).__name__
                self.stop("采集中断")
                try:
                    self._store(dict(t=self.duration, type="error", label=self.error))
                except OSError:
                    pass
        finally:
            try:
                if probe is not None:
                    probe.close()
            except Exception as exc:
                self.error = self.error or str(exc)[:300]
            try:
                self.log.close()
                info = dict(self.meta, reason=self.reason, duration=self.duration)
                stats = finish(self.folder, info, self.rows, self.events)
                with self.lock:
                    self.stats = stats
                    self.state = "done"
            except Exception as exc:
                self.error = f"未能写完报告，请检查存储空间，在本地报告中恢复。{exc}"
                self.state = "failed"
            finally:
                self.done.set()
