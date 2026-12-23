# -*- coding: utf-8 -*-
"""
Poptimizer.pyw — cửa sổ app. Giao diện: ui.html · quyết định: engine.py · gọi Windows: winapi.py
"""

import json
import logging
import logging.handlers
import os
import socket
import sys
import threading
import time

import gpu
import hardware
from engine import GAMES, KINDS, MODES, Engine

NAME = "Poptimizer"
HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
HTML, ICON = os.path.join(HERE, "ui.html"), os.path.join(HERE, "poptimizer.ico")
DATA = os.path.join(os.environ.get("LOCALAPPDATA") or HERE, NAME) if getattr(sys, "frozen", False) \
    else HERE                                # chạy từ mã nguồn: để ngay cạnh, xoá thư mục là sạch
CONFIG = os.path.join(DATA, "config.json")
WIN_W, WIN_H = 1040, 720
LOCK_PORT = 50568                            # giữ chỗ để không mở trùng; bản mở sau gõ cửa vào đây
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# rules: app → mức · cores: app → các nhân được dùng · awake, block: danh sách app
# power: cho chế độ Gaming, Idle đổi chế độ nguồn · gpu: lần chỉnh card gần nhất đã bấm Giữ
DEFAULTS = {"mode": "auto", "power": True, "autotrim": False, "rules": {}, "cores": {}, "awake": [], "block": [], "gpu": {},
            "lang": "en", "tray_tip": False}
TRAY = {     # mở, thoát, câu báo lần đầu bấm X
    "en": ("Open Poptimizer", "Exit", "Poptimizer is still running here. Right-click the icon to exit."),
    "vi": ("Mở Poptimizer", "Thoát", "Poptimizer vẫn đang chạy ở đây. Chuột phải vào biểu tượng để thoát."),
}


def make_log():
    log = logging.getLogger(NAME)
    if not log.handlers:
        log.setLevel(logging.INFO)
        h = logging.handlers.RotatingFileHandler(os.path.join(DATA, "poptimizer.log"), maxBytes=500_000,
                                                 backupCount=1, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        log.addHandler(h)
    return log


def load_config():
    cfg = json.loads(json.dumps(DEFAULTS))
    try:
        with open(CONFIG, encoding="utf-8") as f:
            saved = json.load(f)
        for k, v in DEFAULTS.items():
            if type(saved.get(k)) is type(v):
                cfg[k] = saved[k]
        if saved.get("enabled") is False:            # cấu hình của bản cũ, hồi còn công tắc bật/tắt
            cfg["mode"] = "off"
    except (OSError, ValueError, AttributeError):
        pass
    if cfg["mode"] not in MODES:
        cfg["mode"] = "auto"
    cfg["gpu"] = {k: v for k, v in cfg["gpu"].items() if k in ("core", "mem", "power") and type(v) is int}
    cfg["rules"] = {str(n).lower(): k for n, k in cfg["rules"].items() if k in KINDS}
    cfg["cores"] = {str(n).lower(): [c for c in v if type(c) is int] for n, v in cfg["cores"].items() if type(v) is list}
    for k in ("awake", "block"):
        cfg[k] = [str(n).lower() for n in cfg[k]]
    return cfg


def _run_command():
    if getattr(sys, "frozen", False):
        return '"%s" --autostart' % sys.executable
    return '"%s" "%s" --autostart' % (sys.executable, os.path.abspath(__file__))


def is_autostart():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, NAME)
        return True
    except (ImportError, OSError):
        return False


def windows_accent():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent") as k:
            b = winreg.QueryValueEx(k, "AccentPalette")[0]
        return "#%02x%02x%02x" % tuple(b[4:7])
    except (ImportError, OSError, TypeError):
        return None


class Tray:
    """Biểu tượng cạnh đồng hồ. Phải tạo trên luồng giao diện của Windows Forms."""

    def __init__(self, get_lang, on_open, on_exit):
        import clr
        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        from System.Drawing import Icon
        from System.Windows.Forms import ContextMenuStrip, MouseButtons, NotifyIcon, SystemInformation, ToolTipIcon

        def later(fn):
            threading.Thread(target=fn, daemon=True).start()

        def relabel(*_):
            self._open.Text, self._exit.Text = TRAY.get(get_lang(), TRAY["en"])[:2]

        def clicked(sender, e):
            if e.Button == MouseButtons.Left:
                later(on_open)

        self._menu = ContextMenuStrip()
        self._open = self._menu.Items.Add("Open")
        self._exit = self._menu.Items.Add("Exit")
        self._open.Click += lambda s, e: later(on_open)
        self._exit.Click += lambda s, e: later(on_exit)
        self._menu.Opening += relabel
        relabel()
        size = SystemInformation.SmallIconSize
        self._icon = NotifyIcon()
        self._icon.Icon = Icon(ICON, size.Width, size.Height)
        self._icon.Text = NAME
        self._icon.ContextMenuStrip = self._menu
        self._icon.MouseClick += clicked
        self._icon.Visible = True
        self._info = ToolTipIcon.Info

    def tell(self, text):
        self._icon.ShowBalloonTip(5000, NAME, text, self._info)

    def remove(self):
        self._icon.Visible = False
        self._icon.Dispose()


class Api:
    """Các hàm giao diện gọi được. Thuộc tính bắt đầu bằng _ thì không lộ ra."""

    def __init__(self, win, log):
        self._log, self._cfg = log, load_config()
        self._engine = Engine(win, DATA, self._cfg, log, me=(os.path.basename(sys.executable), "poptimizer.exe"))
        self._window = self._tray = self._ask = None
        self._quitting = False
        self._hw, self._hw_ready = None, threading.Event()
        self._gpu = self._job = None
        threading.Thread(target=self._scan, daemon=True).start()

    def _scan(self):
        try:
            self._hw = hardware.scan(self._log)
            self._engine.split_cache = self._hw["cpu"]["split"]
        except Exception as e:                # noqa: BLE001
            self._log.warning("Không quét được phần cứng: %r", e)
        self._hw_ready.set()

    def _save(self):
        try:
            with open(CONFIG + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self._cfg, f, ensure_ascii=False, indent=1)
            os.replace(CONFIG + ".tmp", CONFIG)
        except OSError as e:
            self._log.warning("Không lưu được cấu hình: %s", e)

    # ---- giao diện gọi ----
    def get_config(self):
        return {"lang": self._cfg["lang"], "power": self._cfg["power"], "autotrim": self._cfg["autotrim"],
                "autostart": is_autostart(), "accent": windows_accent()}

    def get_status(self, since=0):
        return self._engine.status(int(since))

    def get_events(self):
        with self._engine.lock:
            return [list(x) for x in reversed(self._engine.events)]

    def get_hardware(self):
        self._hw_ready.wait(10)
        return self._hw and dict(self._hw, total=self._engine.win.memory()[1])

    def set_mode(self, mode):
        """→ danh sách việc app đã quyết định, xem Engine.decide"""
        if mode not in MODES:
            return None
        self._hw_ready.wait(5)
        done = self._engine.decide(mode)
        with self._engine.lock:
            self._save()
        return done

    # ---- card đồ hoạ ----
    def gpu_status(self):
        """{"why": "none"|"old"|"locked"} nếu không chỉnh được"""
        try:
            if self._gpu is None:
                self._gpu = gpu.Gpu()
            lim = self._gpu.limits()
        except (OSError, gpu.GpuError):
            self._gpu = None
            return {"why": "none"}
        out = {"name": self._gpu.name, "live": self._gpu.live(), "saved": self._cfg["gpu"], "limits": lim}
        if not any(lim[k] for k in ("core", "mem", "power")):
            out["why"] = "old" if lim.get("why") == 13 else "locked"
        return out

    def gpu_try(self, core, mem, power):
        """Chỉnh thử. → True: đang thử, còn gpu.TRY_S giây để gọi gpu_end(True) · False: không chỉnh được"""
        if self._job is not None:
            return False
        win, want = self._engine.win, [("x" if v is None else str(int(v))) for v in (core, mem, power)]
        tag = "Poptimizer-%d-%d" % (os.getpid(), time.time())
        ev = {k: win.event(tag + k, True) for k in ("on", "keep", "undo")}
        job = self._job = {"code": None, "ev": ev, "want": dict(zip(("core", "mem", "power"), (core, mem, power)))}
        script = "" if getattr(sys, "frozen", False) else '"%s" ' % os.path.abspath(__file__)

        def go():
            job["code"] = win.run_as_admin(sys.executable, script + "--gpu %s %s %s %s" % (*want, tag))
        job["thread"] = threading.Thread(target=go, daemon=True)
        job["thread"].start()
        while job["thread"].is_alive():
            if win.wait(ev["on"], 100):
                return True
        self._gpu_done()
        return False

    def gpu_end(self, keep):
        """→ True nếu đã giữ, False nếu card đã về như cũ"""
        job = self._job
        if job is None:
            return False
        self._engine.win.signal(job["ev"]["keep" if keep else "undo"])
        job["thread"].join(30)
        kept = job["code"] == 0
        self._gpu_done()
        if kept:
            with self._engine.lock:
                self._cfg["gpu"] = {k: int(v) for k, v in job["want"].items() if v is not None}
                self._save()
            self._engine.event("gpu")
        return kept

    def _gpu_done(self):
        job, self._job = self._job, None
        for h in job["ev"].values():
            self._engine.win.close(h)

    def get_memory(self):
        return self._engine.memory()

    def set_option(self, key, value):
        if key in ("power", "autotrim", "lang") and type(value) is type(DEFAULTS[key]):
            with self._engine.lock:
                self._cfg[key] = value
                self._save()

    def set_rule(self, name, kind):
        with self._engine.lock:
            if kind in KINDS and name not in GAMES and self._engine.kind(name) != "system":
                self._cfg["rules"].pop(name, None)
                if kind != self._engine.kind(name):       # trùng mặc định thì khỏi lưu
                    self._cfg["rules"][name] = kind
                self._save()

    def set_cores(self, name, cores):
        """cores: danh sách nhân được dùng; rỗng là không giới hạn"""
        with self._engine.lock:
            if self._engine.touchable(name):
                self._cfg["cores"].pop(name, None)
                if cores:
                    self._cfg["cores"][name] = sorted({int(c) for c in cores})
                self._save()

    def set_flag(self, name, flag, on):
        """awake: máy không ngủ khi app chạy (không mở app nên game cũng dùng được) · block: không cho chạy"""
        with self._engine.lock:
            if flag == "awake" and self._engine.kind(name) != "system" or flag == "block" and self._engine.touchable(name):
                names = self._cfg[flag]
                if name in names:
                    names.remove(name)
                if on:
                    names.append(name)
                self._save()

    def trim(self, name=None):
        """→ số byte RAM trống thêm"""
        before = self._engine.win.memory()[0]
        if not self._engine.trim(name):
            return 0
        self._engine.event("trimmed", name or "")
        time.sleep(0.5)
        return max(0, before - self._engine.win.memory()[0])

    def end_app(self, name):
        return self._engine.end(name)

    def locate(self, name):
        import subprocess
        path = self._engine.path(name)
        if path:
            subprocess.Popen('explorer /select,"%s"' % path)
        return bool(path)

    def clear_list(self, what):
        """Dọn RAM cả máy: Windows hỏi quyền Admin rồi chạy một bản phụ, làm xong tự tắt.
        → số byte đã dọn khỏi vùng đó, -1 nếu bị từ chối hoặc không được"""
        if what not in self._engine.win.CLEAR:
            return -1
        script = "" if getattr(sys, "frozen", False) else '"%s" ' % os.path.abspath(__file__)
        before = self._engine.win.ram()[what]
        if self._engine.win.run_as_admin(sys.executable, script + "--clear " + what) != 0:
            return -1
        self._engine.event("cleared_" + what)
        return max(0, before - self._engine.win.ram()[what])

    def set_autostart(self, on):
        try:
            import winreg
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                if on:
                    winreg.SetValueEx(k, NAME, 0, winreg.REG_SZ, _run_command())
                else:
                    winreg.DeleteValue(k, NAME)
        except (ImportError, OSError):
            pass
        return is_autostart()

    # ---- cửa sổ ----
    def fit(self, w, h):
        """Khung ẩn của Windows ăn bớt cửa sổ: đo phần thật sự thấy rồi bù cho đúng cỡ."""
        if w < 100 or h < 100:
            return False
        if abs(w - WIN_W) <= 2 and abs(h - WIN_H) <= 2:
            return True
        a = self._ask
        self._ask = (WIN_W, WIN_H) if a is None else (min(a[0] * WIN_W / w, 1400), min(a[1] * WIN_H / h, 1200))
        self._window.resize(round(self._ask[0]), round(self._ask[1]))
        return False

    def minimize(self):
        self._window.minimize()

    def close(self):
        """Nút X chỉ ẩn cửa sổ, app vẫn canh máy. Tắt hẳn bằng Exit cạnh đồng hồ."""
        if self._tray is None:
            self._window.minimize()
            return
        self._window.hide()
        self._sleep()
        if not self._cfg["tray_tip"]:
            self._cfg["tray_tip"] = True
            self._save()
            self._on_ui(lambda: self._tray.tell(TRAY.get(self._cfg["lang"], TRAY["en"])[2]))

    def _on_ui(self, fn):
        from System import Action
        self._window.native.Invoke(Action(fn))

    def _sleep(self):
        """Đang ẩn: cho phần giao diện ngủ để nhả CPU và RAM."""
        def go():
            view = self._window.native.browser.webview
            if not self._window.native.Visible and view.CoreWebView2 is not None:
                view.CoreWebView2.TrySuspendAsync()
        try:
            self._on_ui(go)
        except Exception as e:                # noqa: BLE001
            self._log.info("Giao diện không ngủ được: %s", e)

    def _show(self):
        self._window.show()
        self._window.restore()
        try:
            self._on_ui(lambda: self._window.native.Activate())
        except Exception as e:                # noqa: BLE001
            self._log.warning("Không đưa được cửa sổ lên trước: %s", e)

    def _exit(self):
        self._quitting = True
        if self._tray is not None:
            tray, self._tray = self._tray, None
            try:
                self._on_ui(tray.remove)
            except Exception:                 # noqa: BLE001
                pass
        self._window.destroy()

    def _closing(self):
        if self._quitting:
            return True
        threading.Thread(target=self.close, daemon=True).start()
        return False

    def _attach(self):
        form = self._window.native

        def build():
            try:
                from System.Windows.Forms import CloseReason

                def allow(sender, e):         # Windows tắt máy hay Task Manager thì không chặn
                    if e.CloseReason != CloseReason.UserClosing:
                        e.Cancel = False
                form.FormClosing += allow
                self._tray = Tray(lambda: self._cfg["lang"], self._show, self._exit)
            except Exception as e:            # noqa: BLE001
                self._log.warning("Không tạo được biểu tượng cạnh đồng hồ: %s", e)
        self._on_ui(build)

    def _listen(self, lock):
        while True:
            try:
                conn = lock.accept()[0]
                conn.settimeout(1)
                try:
                    word = conn.recv(1)
                except OSError:
                    word = b""
                conn.close()
                self._exit() if word == b"q" else self._show()
            except OSError:
                return
            except Exception as e:            # noqa: BLE001
                self._log.warning("Không hiện lại được cửa sổ: %s", e)


def single_instance():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", LOCK_PORT))
        s.listen(1)
        return s
    except OSError:
        s.close()
        return None


def knock(word):
    """Đang chạy ẩn rồi: gọi cửa sổ cũ lên (w) hoặc bảo nó tắt (q)."""
    try:
        import ctypes
        ctypes.windll.user32.AllowSetForegroundWindow(-1)
        with socket.create_connection(("127.0.0.1", LOCK_PORT), 2) as s:
            s.sendall(word)
    except (ImportError, AttributeError, OSError):
        pass


def quit_running():
    """CHAY-THU.bat gọi trước khi mở bản mới. → 0 nếu không còn bản nào đang chạy"""
    for i in range(20):
        s = single_instance()
        if s is not None:
            s.close()
            return 0
        if i == 0:
            knock(b"q")
        time.sleep(0.5)
    return 1


def style_window(win):
    """Bo góc kiểu Windows 11 và gắn logo cho thanh tác vụ."""
    import ctypes
    h, v = ctypes.c_void_p(win.native.Handle.ToInt64()), ctypes.c_int(2)
    ctypes.windll.dwmapi.DwmSetWindowAttribute(h, 33, ctypes.byref(v), 4)
    u = ctypes.WinDLL("user32")
    u.LoadImageW.restype = ctypes.c_void_p
    u.LoadImageW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    u.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
    for which, cx, cy in ((0, 49, 50), (1, 11, 12)):
        icon = u.LoadImageW(None, ICON, 1, u.GetSystemMetrics(cx), u.GetSystemMetrics(cy), 0x10)
        if icon:
            u.SendMessageW(h, 0x80, which, icon)


def gpu_guard(core, mem, power, tag):
    """Bản phụ quyền Admin, xem Api.gpu_try. Chỉ nhận ba con số, và gpu.py ép chúng vào giới hạn của driver."""
    from winapi import Win
    win = Win()
    ev = {k: win.event(tag + k, False) for k in ("on", "keep", "undo")}
    if not all(ev.values()):
        return 1                              # không nói chuyện được với app thì không chỉnh gì

    def answer():
        return "keep" if win.wait(ev["keep"], 200) else "undo" if win.wait(ev["undo"], 0) else None
    want = {k: None if v == "x" else int(v) for k, v in (("core", core), ("mem", mem), ("power", power))}
    return gpu.guard(gpu.Gpu(), want, lambda: win.signal(ev["on"]), answer)


def selftest(path):
    """tools/build.py: trên Windows thật, cho vài tiến trình ăn hết CPU rồi xem app có hạ và trả lại không."""
    import subprocess
    import tempfile
    import traceback
    steps, burners = [], []
    try:
        from webview.guilib import initialize
        initialize()
        assert os.path.exists(HTML) and os.path.exists(ICON), "ui.html / poptimizer.ico"
        from winapi import Win
        win = Win()
        win.raise_self()                      # như app thật, để không bị chính bài thử làm nghẽn
        eng = Engine(win, tempfile.mkdtemp(), json.loads(json.dumps(DEFAULTS)), make_log(), me=("poptimizer.exe",))
        procs = win.snapshot()
        steps.append("doc=%s" % ("ok" if any(p.pid == win.pid for p in procs) and len(procs) > 20 else "SAI"))
        steps.append("nhan=%s" % ("ok" if len(win.core_times()) == win.cores else "SAI"))
        ram = win.ram()
        steps.append("ram=%s" % ("ok" if ram["standby"] > 0 and ram["free"] > 0 and ram["limit"] > 0 else "SAI %s" % ram))
        steps.append("duong-dan=%s" % ("ok" if os.path.exists(win.path(win.pid)) else "SAI"))
        hw = hardware.scan(make_log())
        steps.append("phan-cung=%s" % ("ok" if hw["cpu"]["name"] and hw["cpu"]["kinds"] and hw["os"] else "SAI %s" % hw))
        steps.append("ram-tung-thanh=%d card=%d o-dia=%d man-hinh=%d" % tuple(len(hw[x]) for x in ("ram", "gpus", "disks", "screens")))
        try:
            steps.append("nvidia=" + json.dumps(gpu.Gpu().limits()).replace(" ", ""))
        except (OSError, gpu.GpuError) as e:
            steps.append("nvidia=khong(%s)" % type(e).__name__)
        ev = win.event("PoptimizerTest", True)
        other = win.event("PoptimizerTest", False)
        quiet = other and not win.wait(other, 0)
        win.signal(ev)
        steps.append("ban-phu=%s" % ("ok" if quiet and win.wait(other, 0) else "SAI"))
        steps.append("nguon=%s" % ("ok" if win.get_plan() else "khong"))
        burners = [subprocess.Popen(["powershell", "-NoProfile", "-Command", "$t=(Get-Date).AddSeconds(60); while((Get-Date) -lt $t){}"],
                                    creationflags=0x08000020) for _ in range(win.cores)]      # ẩn cửa sổ, mức ưu tiên thường
        pids = {b.pid for b in burners}

        def base():
            return sorted(p.base for p in win.snapshot() if p.pid in pids)

        def wait(test, secs):
            end = time.time() + secs
            while time.time() < end and not test():
                eng.tick(time.monotonic())
                time.sleep(1)
            return test()
        start = base()                        # GitHub chạy mọi thứ ở mức thấp: phải chắc là bắt đầu từ mức thường
        steps.append("bat-dau=%s" % ("ok" if start == [8] * len(pids) else "SAI %s" % start))
        steps.append("ha=%s" % ("ok" if wait(lambda: any(b == 6 for b in base()), 30) else "SAI %s" % base()))
        t = time.process_time()
        for _ in range(20):
            eng.tick(time.monotonic())
        steps.append("moi-lan-do=%.1fms" % ((time.process_time() - t) * 50))
        eng.release_all()
        one = next(x for x in win.snapshot() if x.pid in pids)
        everything = (1 << min(win.cores, 64)) - 1
        was = win.apply(one.pid, one.create, None, False, 1)
        now = win.apply(one.pid, one.create, None, False, None)
        win.restore(one.pid, one.create, was, None, False, 1)
        back = win.apply(one.pid, one.create, None, False, None)
        good = was and now and back and now[3] == 1 and back[3] == was[3]
        steps.append("chon-nhan=%s" % ("ok" if good or everything == 1 else "SAI %s %s %s" % (was, now, back)))
        steps.append("don-ram=%s" % ("ok" if win.trim(one.pid, one.create) else "SAI"))
        steps.append("tra-lai=%s" % ("ok" if base() == [8] * len(pids) else "SAI %s" % base()))
    except BaseException:                     # noqa: BLE001
        steps.append("SAI\n" + traceback.format_exc())
    try:
        first = next((x for x in win.snapshot() if burners and x.pid == burners[0].pid), None)
        if first:
            steps.append("dong-app=%s" % ("ok" if win.kill(first.pid, first.create) else "SAI"))
    except BaseException:                     # noqa: BLE001
        steps.append("SAI\n" + traceback.format_exc())
    for b in burners:
        b.kill()
    with open(path, "w", encoding="utf-8") as f:
        f.write(" ".join(steps))


def main():
    for out in (sys.stdout, sys.stderr):
        if out is not None:
            out.reconfigure(errors="replace")
    if "--clear" in sys.argv:                 # bản phụ quyền Admin, xem Api.clear_list
        from winapi import Win
        sys.exit(0 if Win().clear_list(sys.argv[-1]) else 1)
    if "--gpu" in sys.argv:
        sys.exit(gpu_guard(*sys.argv[sys.argv.index("--gpu") + 1:][:4]))
    if "--quit" in sys.argv:
        sys.exit(quit_running())
    os.makedirs(DATA, exist_ok=True)
    log = make_log()
    if "--selftest" in sys.argv:
        selftest(sys.argv[-1])
        return
    from winapi import Win
    if "--restore" in sys.argv:               # bộ gỡ cài đặt gọi: trả lại mọi thứ còn dang dở
        Engine(Win(), DATA, load_config(), log).recover()
        return
    auto = "--autostart" in sys.argv
    lock = single_instance()
    if lock is None:
        if not auto:
            knock(b"w")
        return
    import ctypes
    import webview
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Long." + NAME)
    win32 = Win()
    win32.raise_self()
    api = Api(win32, log)
    with open(HTML, encoding="utf-8") as f:
        html = f.read()
    win = api._window = webview.create_window(
        NAME, html=html, js_api=api, width=WIN_W, height=WIN_H, resizable=False,
        background_color="#202020", frameless=True, easy_drag=False, minimized=auto)

    def on_shown():
        for step in (lambda: style_window(win), api._attach):
            try:
                step()
            except Exception as e:            # noqa: BLE001
                log.warning("Cửa sổ thiếu một phần: %s", e)
        threading.Thread(target=api._listen, args=(lock,), daemon=True).start()
        if auto and api._tray is not None:
            win.hide()
            nap = threading.Timer(20, api._sleep)
            nap.daemon = True
            nap.start()

    win.events.shown += on_shown
    win.events.closing += api._closing
    api._engine.start()
    try:
        webview.start()
    finally:
        api._engine.close()                   # trả mọi app về như cũ


if __name__ == "__main__":
    main()
