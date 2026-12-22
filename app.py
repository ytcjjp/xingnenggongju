"""Windows WebView2 shell. Only explicit user requests touch a device."""
import ctypes
import json
import os
from pathlib import Path
import re
import shutil
import sys
import threading
import time
import traceback
import webbrowser

import adb_service
import android_probe
from recorder import DemoProbe, Recording, folder_for, history, recover, save_json
from report import METRICS

TITLE = "喵黑白手作性能测试工具箱"
VERSION = "1.0.1"
ASSETS = Path(__file__).resolve().parent
HOME = Path(sys.executable).parent if getattr(sys, "frozen", False) else ASSETS
LINKS = {
    "adb": "https://developer.android.com/tools/releases/platform-tools?hl=zh-cn",
    "apple": "https://apps.microsoft.com/detail/9np83lwlpz9k",
    "git": "https://github.com/ytcjjp/xingnenggongju",
    "ios": "https://github.com/doronz88/pymobiledevice3/blob/master/docs/guides/ios17-tunnels.md",
}


def adb_path():
    choices = [os.environ.get("ADB_PATH"), HOME / "platform-tools" / "adb.exe",
               shutil.which("adb.exe"), Path(r"C:\Android\adb.exe")]
    for name in ("ANDROID_HOME", "ANDROID_SDK_ROOT", "LOCALAPPDATA"):
        if os.environ.get(name):
            base = Path(os.environ[name])
            if name == "LOCALAPPDATA":
                base = base / "Android" / "Sdk"
            choices.append(base / "platform-tools" / "adb.exe")
    return next((str(Path(p).resolve()) for p in choices if p and Path(p).is_file()), "")


def report_root():
    for base in (HOME, Path(os.environ.get("LOCALAPPDATA", Path.home())) / TITLE):
        root = base / "本地报告"
        try:
            root.mkdir(exist_ok=True, parents=True)
            import tempfile
            with tempfile.TemporaryFile(dir=root):
                return root.resolve()
        except OSError:
            pass
    raise OSError("没有可写的报告目录，请把工具移到有写入权限的文件夹。")


def android_preference():
    path = HOME / "android-device.local.json"
    try:
        opts = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(opts, dict) or not isinstance(opts.get("serial"), str) or not adb_service.SERIAL.fullmatch(opts["serial"]):
            raise ValueError
        return opts
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return {"error": "本地设备配置无效。请核对 EXE 旁的 android-device.local.json，已暂停 Android 扫描。"}


class Bridge:
    def __init__(self, root, offline=False, preference=None):
        self._pin = {} if offline else (preference or {})
        self._root = root
        self._guard = threading.Lock()
        self._rec = None
        self._devices = {}
        self._offline = offline
        self._preparing = False

    def _busy(self):
        return self._rec and not self._rec.done.is_set()

    def _device(self, platform, serial):
        item = self._devices.get((platform, serial))
        if not item:
            raise ValueError("请先扫描并选择手机")
        return item

    def _start(self, data):
        demo = data.get("demo") is True
        platform = "演示" if demo else data["platform"]
        serial, app_id = data.get("serial"), str(data.get("app_id", "")).strip()
        target, interval, limit = (int(data[k]) for k in ("target_fps", "interval", "limit"))
        if target not in (24, 30, 45, 60, 90, 120, 144, 165) or interval not in (1, 2, 5) or not 0 <= limit <= 86400:
            raise ValueError("请检查帧率、采样间隔与时长设置")
        with self._guard:
            if self._busy() or self._preparing:
                raise ValueError("请等待当前任务结束")
            if demo:
                model, version, app_id = "虚拟手机", "", "demo.local"
                generator = DemoProbe(target)
                factory, shot = lambda: generator, None
            else:
                if self._offline:
                    raise RuntimeError("离线验证模式禁止真机访问")
                device = self._device(platform, serial)
                model, version = device["name"], device.get("version", "")
                if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,254}", app_id) and not (
                        platform == "Android" and re.fullmatch(r"com\.tencent\.mm:appbrand[0-9]{1,3}", app_id)):
                    raise ValueError("请选择应用或输入正确的包名 / Bundle ID")
                if platform == "Android":
                    adb = device.get("adb_port") or adb_path()
                    factory = lambda: android_probe.Probe(adb, serial, app_id)
                    shot = lambda: android_probe.screenshot(adb, serial)
                else:
                    import ios_probe
                    factory = lambda: ios_probe.Probe(serial, app_id)
                    shot = lambda: ios_probe.screenshot(serial)
            title = str(data.get("title", "")).strip()[:64] or ("演示测试" if demo else app_id)
            meta = dict(title=title, device=model, platform=platform, version=version, app_id=app_id,
                        interval=interval, target_fps=target, limit=limit, demo=demo, tool_version=VERSION)
            run = Recording(self._root, meta, factory, shot)
            run.start()
            self._rec = run
            return run.view()

    def _request(self, action, data):
        run = self._rec
        if action == "info":
            return dict(root=str(self._root), version=VERSION, adb=adb_path(), metrics=METRICS,
                        pinned=self._pin.get("name", "指定手机") if self._pin.get("serial") else "",
                        auto_connect=bool(self._pin.get("serial") and self._pin.get("auto_connect") is True))
        if action == "status":
            return run.view() if run else {"state": "idle"}
        if action == "start":
            return self._start(data)
        if action in ("devices", "apps", "mount"):
            if self._offline:
                raise RuntimeError("离线验证模式禁止真机访问")
            platform, serial = data["platform"], data.get("serial")
            if platform not in ("Android", "iOS"):
                raise ValueError("未选择手机系统")
            with self._guard:
                if self._busy() or self._preparing:
                    raise ValueError("已有任务正在执行")
                self._preparing = True
            try:
                if platform == "iOS":
                    import ios_probe
                if action == "devices":
                    self._devices = {}
                    if platform == "Android":
                        if self._pin.get("error"):
                            raise ValueError(self._pin["error"])
                        pin = self._pin.get("serial", "")
                        items = android_probe.devices(adb_path(), pin)
                        if pin:
                            items = [d for d in items if d["id"] == pin]
                    else:
                        items = ios_probe.devices()
                    self._devices = {(platform, d["id"]): d for d in items}
                    return items
                device = self._device(platform, serial)
                if action == "mount":
                    if platform != "iOS" or data.get("confirmed") is not True:
                        raise ValueError("请确认准备 iOS 开发者镜像")
                    return ios_probe.mount(serial)
                if platform == "Android":
                    if not device.get("version") and device.get("adb_port"):
                        android_probe.describe(device)
                    return android_probe.apps(device.get("adb_port") or adb_path(), serial)
                return ios_probe.apps(serial)
            finally:
                self._preparing = False
        if action in ("pause", "resume", "mark", "stop", "shot"):
            if not run or run.folder.name != data.get("key"):
                raise ValueError("测试已变更，请重试")
            if action == "shot":
                run.capture()
            else:
                run.control(action, data.get("label", ""))
            return run.view()
        if action == "history":
            return history(self._root, run.folder.name if self._busy() else None)
        if action == "recover":
            with self._guard:
                if self._busy():
                    raise ValueError("请先结束当前测试")
                return recover(folder_for(self._root, data["key"]))
        if action in ("folder", "report"):
            path = folder_for(self._root, data.get("key")) if action == "report" or data.get("key") else self._root
            if action == "report":
                file = (path / "report.html").resolve()
                if not file.is_file() or file.parent != path or file.name != "report.html":
                    raise ValueError("请先生成报告")
                path = file
            if not self._offline:
                os.startfile(path)
            return True
        if action == "link" and not self._offline:
            return webbrowser.open(LINKS[data["name"]])
        raise ValueError("不支持的操作")

    def request(self, action, data):
        try:
            return {"ok": True, "value": self._request(action, data)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:650] or type(exc).__name__}

    def _on_close(self):
        if self._busy():
            self._rec.stop("关闭窗口")
            if not self._rec.done.wait(timeout=2):
                return False
        return True


def ui_test(window, api, result_path):
    """Exercise the packaged WebView bridge and renderer with simulated inputs only."""
    def wait_for(js, seconds=15):
        deadline = time.monotonic()+seconds
        while time.monotonic() < deadline:
            if window.evaluate_js(js):
                return
            time.sleep(.15)
        raise RuntimeError("UI 等待超时 " + js)
    try:
        wait_for("document.body.dataset.ready === '1'")
        window.evaluate_js("document.getElementById('demo').click()")
        wait_for("document.body.dataset.state === 'recording' && document.body.dataset.count >= 2")
        window.evaluate_js("document.getElementById('mark').click()")
        wait_for("document.getElementById('modal').open")
        window.evaluate_js("document.getElementById('markText').value='离线界面标记';document.getElementById('confirm').click()")
        wait_for("document.getElementById('events').textContent.includes('离线界面标记')")
        window.evaluate_js("document.getElementById('pause').click()")
        wait_for("document.body.dataset.state === 'paused'")
        window.evaluate_js("document.getElementById('pause').click()")
        wait_for("document.body.dataset.state === 'recording'")
        window.evaluate_js("document.getElementById('stop').click()")
        wait_for("document.body.dataset.state === 'done'")
        window.evaluate_js("document.querySelector('[data-tab=history]').click()")
        wait_for("!!document.querySelector('[data-open]')")
        reports = history(api._root)
        assert reports[0]["complete"] and reports[0]["demo"]
        assert reports[0]["key"] == api._rec.folder.name
        assert [e["type"] for e in api._rec.events] == ["mark", "pause", "resume"]
        if len(reports) >= 2 and reports[1]["complete"]:
            window.evaluate_js("document.querySelectorAll('[data-pick]')[0].click();document.querySelectorAll('[data-pick]')[1].click()")
            wait_for("document.querySelectorAll('#compare tr').length > 5")
        save_json(result_path, {"success": True, "report": reports[0], "version": VERSION})
    except Exception:
        save_json(result_path, {"success": False, "error": traceback.format_exc()})
    finally:
        window.destroy()


def main():
    test = "--self-test" in sys.argv
    smoke = "--ui-test" in sys.argv
    test_dir = HOME / ".build" / "checks"
    if test or smoke:
        test_dir.mkdir(exist_ok=True, parents=True)
        api = Bridge(test_dir, offline=True)
    else:
        api = Bridge(report_root(), preference=android_preference())
    if test:
        import ios_probe
        assert ios_probe.check_dependencies()
        import webview.platforms.winforms
        run = api._start(dict(demo=True, interval=1, target_fps=60, limit=2))
        api._rec.control("mark", "离线验证")
        assert api._rec.done.wait(10)
        summary = api._rec.view()
        assert summary["state"] == "done" and summary["stats"]["fps"] > 0, summary["error"]
        folder = folder_for(test_dir, run["key"])
        for name in ("samples.csv", "events.csv", "frames.csv", "report.html", "session.json"):
            assert (folder / name).stat().st_size > 10, name
        save_json(test_dir / "self-test.json", {"success": True, "version": VERSION,
                  "ios": "dependency check only", "adb": adb_path(), "run": run["key"], "stats": summary["stats"]})
        return
    import webview
    html = (ASSETS/"index.html").read_text(encoding="utf-8")
    for key in ("style.css", "main.js"):
        html = html.replace("{{"+key+"}}", (ASSETS/key).read_text(encoding="utf-8"))
    window = webview.create_window(TITLE, html=html, js_api=api, width=1320, height=874,
                                   min_size=(970, 650), hidden=smoke, background_color="#F3F6F8",
                                   text_select=True)
    window.events.closing += api._on_close
    if smoke:
        webview.start(ui_test, (window, api, test_dir / "ui-test.json"), gui="edgechromium")
    else:
        webview.start(gui="edgechromium")


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    try:
        main()
    except Exception:
        msg = traceback.format_exc()
        if set(sys.argv) & {"--self-test", "--ui-test"}:
            save_json(HOME / ".build" / "checks" / ("ui-test.json" if "--ui-test" in sys.argv else "self-test.json"),
                      {"success": False, "error": msg})
        else:
            ctypes.windll.user32.MessageBoxW(0, "请检查 WebView2 运行时及目录写入权限。\n" + msg[-900:], TITLE, 16)
        sys.exit(1)
