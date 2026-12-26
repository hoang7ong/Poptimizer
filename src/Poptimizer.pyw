# -*- coding: utf-8 -*-
"""
Poptimizer.pyw — cửa sổ app. Giao diện: ui.html · quyết định: engine.py · gọi Windows: winapi.py
"""

import json
import logging
import logging.handlers
import os
import re
import socket
import sys
import threading
import time

import cards
import cpu
import gpu
import hardware
import minitray
import overlay
import updater
from engine import GAMES, KINDS, MODES, Engine

NAME = "Poptimizer"
ON_CLOSE = ("ask", "hide", "exit")
HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
try:
    with open(os.path.join(HERE, "app-version.txt"), encoding="ascii") as _f:
        VERSION = _f.read().strip()              # tools/build.py ghi vào khi đóng gói
except OSError:
    VERSION = ""                                 # chạy từ mã nguồn: không cập nhật
HTML, ICON = os.path.join(HERE, "ui.html"), os.path.join(HERE, "poptimizer.ico")
DATA = os.path.join(os.environ.get("LOCALAPPDATA") or HERE, NAME) if getattr(sys, "frozen", False) \
    else HERE                                # chạy từ mã nguồn: để ngay cạnh, xoá thư mục là sạch
CONFIG = os.path.join(DATA, "config.json")
WIN_W, WIN_H = 1040, 720
LOCK_PORT = 50568                            # giữ chỗ để không mở trùng; bản mở sau gõ cửa vào đây
GPU_EVENTS = ("on", "keep", "kept", "undo", "beat", "leave")      # tín hiệu giữa app và tiến trình phụ, xem gpu.guard
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# rules: app → mức · cores: app → các nhân được dùng · awake, block: danh sách app
# power: cho chế độ Gaming, Idle đổi chế độ nguồn · profiles: cấu hình GPU người dùng đã lưu
# gpu_left: cấu hình GPU còn bật sau khi người dùng chọn Thoát và giữ tối ưu · overlay: xem overlay.DEFAULT · cpu: xem cpu.DEFAULT
# boot: mở cùng Windows thì có hiện cửa sổ không, không thì nằm ở khay
# on_close: bấm X thì hỏi (ask), thu nhỏ (hide) hay thoát mà giữ tối ưu (exit)
# gpu_on: cấu hình GPU đang bật. Mở app mà thấy còn chữ ở đây tức là lần trước máy treo hoặc tắt ngang
DEFAULTS = {"mode": "auto", "power": True, "autotrim": False, "rules": {}, "cores": {}, "awake": [], "block": [], "profiles": [], 
            "gpu_on": "", "gpu_left": {}, "overlay": dict(overlay.DEFAULT), "cpu": dict(cpu.DEFAULT), "on_close": "ask", "boot": False, "lang": "en", "tray_tip": False}
TRAY = {     # mở, thoát, thoát mà giữ, câu báo lần đầu bấm X
    "en": ("Open Poptimizer", "Exit and restore settings", "Exit and keep optimizations", "Poptimizer is still running here. Right-click the icon to exit."),
    "vi": ("Mở Poptimizer", "Thoát và khôi phục thiết lập", "Thoát và giữ tối ưu", "Poptimizer vẫn đang chạy ở đây. Chuột phải vào biểu tượng để thoát."),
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
    if cfg["on_close"] not in ON_CLOSE:
        cfg["on_close"] = "ask"
    if cfg["mode"] not in MODES:
        cfg["mode"] = "auto"
    cfg["overlay"], cfg["cpu"] = overlay.clean(cfg["overlay"]), cpu.clean(cfg["cpu"])
    left = cfg["gpu_left"]
    if type(left.get("id")) is not str or type(left.get("want")) is not dict or any(type(v) is not int for v in left["want"].values()):
        cfg["gpu_left"] = {}
    cfg["profiles"] = [{"name": x["name"], "card": x.get("card", ""), "bad": x.get("bad") is True,
                        **{k: x[k] for k in ("core", "mem", "power") if type(x.get(k)) is int}}
                       for x in cfg["profiles"] if type(x) is dict and type(x.get("name")) is str]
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

    def __init__(self, get_lang, on_open, on_leave, on_exit):
        import clr
        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        from System.Drawing import Icon
        from System.Windows.Forms import ContextMenuStrip, MouseButtons, NotifyIcon, SystemInformation, ToolTipIcon

        def later(fn):
            threading.Thread(target=fn, daemon=True).start()

        def relabel(*_):
            self._open.Text, self._exit.Text, self._leave.Text = TRAY.get(get_lang(), TRAY["en"])[:3]

        def clicked(sender, e):
            if e.Button == MouseButtons.Left:
                later(on_open)

        self._menu = ContextMenuStrip()
        self._open = self._menu.Items.Add("Open")
        self._leave = self._menu.Items.Add("Leave")
        self._exit = self._menu.Items.Add("Exit")
        self._open.Click += lambda s, e: later(on_open)
        self._leave.Click += lambda s, e: later(on_leave)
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
        self._mini = None                     # biểu tượng lúc chạy ẩn, khi chưa có cửa sổ
        self._drawn = threading.Event()
        self._quitting = self._leaving = False
        self._overlay = None
        self._up = updater.Updater(VERSION, DATA, log)
        self._limiter = cpu.Limiter(win, DATA, log, self._engine.lock)
        self._heat, self._heat_lock = None, threading.Lock()
        self._hw, self._hw_ready = None, threading.Event()
        self._gpu = self._job = None
        self._gpu_busy, self._gpu_next = threading.Lock(), 0.0
        self._notice = None                   # điều cần báo ở trang GPU: [mã, tên cấu hình]
        if self._cfg["gpu_on"]:
            self._notice = ["crash", self._cfg["gpu_on"]]
            self._mark_bad(self._cfg["gpu_on"])
            self._gpu_mark("")
        threading.Thread(target=self._scan, daemon=True).start()

    def _scan(self):
        try:
            self._hw = hardware.scan(self._log)
            self._engine.split_cache, self._limiter.laptop = self._hw["cpu"]["split"], self._hw["laptop"]
            self._limiter.split, self._limiter.hungry = self._hw["cpu"]["split"], cpu.hungry(self._hw["cpu"]["name"])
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
                "on_close": self._cfg["on_close"], "boot": self._cfg["boot"],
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

    # ---- CPU ----
    def cpu_status(self):
        try:
            return dict(self._limiter.status(self._engine.total), heat=self._cpu_heat())
        except Exception as e:                # noqa: BLE001
            self._log.warning("Không đọc được CPU: %r", e)
            return None

    def _cpu_heat(self):
        """→ [°C, nguồn], hoặc None. Chỉ hỏi khi trang CPU đang mở."""
        with self._heat_lock:
            if self._heat is None and self._hw:
                try:
                    self._heat = cards.CpuHeat(self._hw["cpu"]["name"])
                except (OSError, gpu.GpuError):
                    self._heat = False        # máy không có đồ hoạ AMD
            try:
                return self._heat.read() if self._heat else None
            except gpu.GpuError:
                return None

    def cpu_set(self, which, values=None):
        """which: xem cpu.IDS; values: các mức của "custom", xem cpu.RANGE"""
        old = self._cfg["cpu"]
        new = cpu.clean(dict(old, id=which, **{k: v for k, v in (values or {}).items() if k in cpu.RANGE}))
        with self._engine.lock:
            self._cfg["cpu"] = new
            self._save()
        if new["id"] != old["id"]:
            self._engine.event("cpu", new["id"])
        self._limiter.set(new)
        return self.cpu_status()

    # ---- card đồ hoạ ----
    # Tên cấu hình: "stock", "quiet", "balanced", "perf", "custom", hoặc "u:" + tên người dùng đặt
    def gpu_status(self):
        """{"why": "none"|"old"|"locked"} nếu không chỉnh được"""
        try:
            if self._gpu is None:
                if time.monotonic() < self._gpu_next:        # máy không có card phù hợp: đừng dò lại mỗi giây
                    return {"why": "none"}
                self._gpu_next = time.monotonic() + 30
                self._gpu = gpu.open_card()
            lim = self._gpu.limits()
            if lim.get("why") not in (None, 3, 13) and self._gpu.reopen():
                lim = self._gpu.limits()
        except (OSError, gpu.GpuError):
            self._gpu = None
            return {"why": "none"}
        out = {"name": self._gpu.name, "vendor": self._gpu.vendor, "live": self._gpu.live(), "hot": self._gpu.hot(), "limits": lim}
        if not any(lim[k] for k in ("core", "mem", "power")):
            out["why"] = "old" if lim.get("why") == 13 else "locked"
            return out
        job, items, left = self._job, gpu.presets(lim, self._gpu), self._cfg["gpu_left"]
        if job:
            left = {}
        elif left and any(not lim.get(k) or abs(lim[k][0] - v) > 1 for k, v in left["want"].items()):
            left = {}                         # máy đã khởi động lại, hoặc phần mềm khác đã đổi
            self._gpu_leave_note({})
        with self._engine.lock:
            for x in self._cfg["profiles"]:
                if x["card"] == self._gpu.name:
                    items.append({"id": "u:" + x["name"], "bad": x["bad"], **gpu.stock_of(lim), **gpu.clamp(x, lim)})
        for x in items:
            x["test"] = gpu.raises(x, lim)
        out.update(items=items, stock=gpu.stock_of(lim), notice=self._notice, trial=bool(job and not job["kept"]),
                   active=job["id"] if job else left.get("id", "stock"),
                   values=job["want"] if job else left.get("want"), left=bool(left),
                   foreign=job is None and not left and gpu.touched(lim))
        return out

    def gpu_apply(self, which, values=None):
        """→ "ok" đã bật · "test" đang thử, giao diện kiểm tra rồi gọi gpu_keep hoặc gpu_undo · "no" không đổi gì"""
        if not self._gpu_busy.acquire(blocking=False):
            return "no"
        try:
            now = self.gpu_status()
            if now.get("why"):
                return "no"
            self._notice = None
            if which == "stock":
                self._gpu_stop()
                if (now["foreign"] or now["left"]) and self._helper(self._gpu.vendor + " reset") != 0:
                    return "no"
                return "ok"
            if now["foreign"]:                # hai phần mềm cùng chỉnh một card là dễ lỗi nhất
                return "no"
            lim = now["limits"]
            want = values if which == "custom" else next((x for x in now["items"] if x["id"] == which), None)
            if type(want) is not dict:
                return "no"
            want = gpu.clamp(want, lim)
            self._gpu_stop()
            if not self._gpu_start(which, want):
                return "no"
            self._gpu_leave_note({})
            if gpu.raises(want, lim):
                return "test"
            return "ok" if self.gpu_keep() else "no"
        except (TypeError, ValueError):
            return "no"
        finally:
            self._gpu_busy.release()

    def _helper(self, args, ms=60000):
        script = "" if getattr(sys, "frozen", False) else '"%s" ' % os.path.abspath(__file__)
        return self._engine.win.run_as_admin(sys.executable, script + "--gpu " + args, ms)

    def _gpu_start(self, which, want):
        win = self._engine.win
        tag = "Poptimizer-%d-%d" % (os.getpid(), time.time() * 1000)
        ev = {k: win.event(tag + k, True) for k in GPU_EVENTS}
        job = {"id": which, "want": want, "ev": ev, "kept": False, "asked": False}
        args = "%s %d %s %s" % (self._gpu.vendor, os.getpid(), tag, " ".join(str(want.get(k, "x")) for k in ("core", "mem", "power")))

        def go():
            code = job["code"] = self._helper(args, 0xFFFFFFFF)
            if self._job is job:
                self._gpu_over(job, code)
        job["thread"] = threading.Thread(target=go, daemon=True)
        self._job = job
        self._gpu_mark(which)
        job["thread"].start()
        while job["thread"].is_alive():
            if win.wait(ev["on"], 100):
                return True
        return False

    def _gpu_over(self, job, code):
        """Tiến trình phụ đã thoát, card đã về như cũ"""
        self._job = None
        self._gpu_mark("")
        why = {gpu.HOT: "hot", gpu.LOST: "lost"}.get(code) or ("silent" if code == gpu.UNDONE and not job["asked"] else None)
        if why:
            self._notice = [why, job["id"]]
            self._engine.event("gpu_" + why, job["id"])
            if why == "lost" and not job["kept"]:      # đang dùng thì có thể chỉ là máy vừa ngủ dậy
                self._mark_bad(job["id"])
        elif job["kept"] and code != gpu.LEFT:
            self._engine.event("gpu_off")

    def gpu_beat(self):
        """Giao diện còn vẽ được thì gọi mỗi giây lúc đang thử. Im 10 giây là card tự về như cũ."""
        job = self._job
        if job:
            self._engine.win.signal(job["ev"]["beat"])

    def gpu_keep(self):
        job, win = self._job, self._engine.win
        if job is None:
            return False
        win.signal(job["ev"]["keep"])
        if not win.wait(job["ev"]["kept"], 5000):
            return False
        job["kept"] = True
        self._engine.event("gpu_on", job["id"])
        return True

    def gpu_undo(self, failed=False):
        job = self._job
        if job and failed is True:
            self._mark_bad(job["id"])
            self._engine.event("gpu_fail", job["id"])
        self._gpu_stop()

    def _gpu_stop(self):
        job = self._job
        if job:
            job["asked"] = True
            self._engine.win.signal(job["ev"]["undo"])
            job["thread"].join(20)

    def _gpu_leave_note(self, note):
        with self._engine.lock:
            self._cfg["gpu_left"] = note
            self._save()

    def _gpu_leave(self):
        """Tiến trình phụ tắt mà không trả card về. Đang thử dở thì vẫn trả."""
        job = self._job
        if not job or not job["kept"] or not self._gpu.volatile:
            self._gpu_stop()
            return
        job["asked"] = True
        self._engine.win.signal(job["ev"]["leave"])
        job["thread"].join(20)
        if job.get("code") == gpu.LEFT:
            self._gpu_leave_note({"id": job["id"], "want": job["want"]})

    def _gpu_mark(self, which):
        with self._engine.lock:
            self._cfg["gpu_on"] = which
            self._save()

    def _mark_bad(self, which):
        with self._engine.lock:
            for x in self._cfg["profiles"]:
                if "u:" + x["name"] == which:
                    x["bad"] = True
            self._save()

    def gpu_save(self, name):
        """Lưu cấu hình đang bật. Chỉ lưu được mức đã qua kiểm tra và đã giữ. → tên cấu hình, hoặc None"""
        job, name = self._job, " ".join(str(name).split())[:24]
        if not name or job is None or not job["kept"] or self._gpu is None:
            return None
        with self._engine.lock:
            old = self._cfg["profiles"]
            old[:] = [x for x in old if (x["name"], x["card"]) != (name, self._gpu.name)]
            if len(old) >= 20:
                return None
            old.append({"name": name, "card": self._gpu.name, "bad": False, **job["want"]})
            job["id"] = "u:" + name
            self._gpu_mark(job["id"])
        return job["id"]

    def gpu_delete(self, which):
        with self._engine.lock:
            old = self._cfg["profiles"]
            old[:] = [x for x in old if "u:" + x["name"] != which or self._gpu is None or x["card"] != self._gpu.name]
            for x in (self._job, self._cfg["gpu_left"]):
                if x and x["id"] == which:
                    x["id"] = "custom"
            self._save()

    # ---- overlay ----
    def _overlay_sync(self):
        """Tắt overlay thì không còn luồng nào chạy cho nó"""
        want = self._cfg["overlay"]["on"] and not self._leaving
        if want and self._overlay is None:
            self._overlay = overlay.Overlay(self._engine, lambda: self._cfg["overlay"], self._log, self._card)
            self._overlay.start()
        elif not want and self._overlay is not None:
            old, self._overlay = self._overlay, None
            old.close()

    def _card(self):
        try:
            return gpu.open_card()
        except (OSError, gpu.GpuError):
            return None

    def get_overlay(self):
        cfg = self._cfg["overlay"]
        return {"cfg": cfg, "panels": overlay.build(cfg, overlay.sample()), "scale": overlay.SCALE[cfg["size"]],
                "fps": self._fps_state()}

    def _fps_state(self):
        """Như Overlay.state(), thêm "relogin": đã có quyền, chờ đăng nhập lại Windows"""
        state = self._overlay.state() if self._overlay else ""
        if state == "denied":
            try:
                if self._engine.win.fps_group(self._engine.win.my_sid()) == 0:
                    return "relogin"
            except OSError:
                pass
        return state

    def set_overlay(self, key, value):
        with self._engine.lock:
            self._cfg["overlay"] = overlay.clean(dict(self._cfg["overlay"], **{str(key): value}))
            self._save()
        self._overlay_sync()
        return self.get_overlay()

    def allow_fps(self):
        """Thêm tài khoản này vào nhóm Performance Log Users, nhóm được đọc số khung hình. Có hiệu lực từ lần đăng nhập sau.
        → 0 được · -1 người dùng từ chối · số khác: mã lỗi Windows"""
        win = self._engine.win
        script = "" if getattr(sys, "frozen", False) else '"%s" ' % os.path.abspath(__file__)
        try:
            code = win.run_as_admin(sys.executable, script + "--allow-fps " + win.my_sid())
        except OSError as e:
            self._log.warning("Không đọc được tài khoản: %r", e)
            return 1
        if code:
            self._log.warning("Không thêm được vào nhóm Performance Log Users, mã lỗi %s", code)
        return -1 if code is None else code

    # ---- cập nhật ----
    def check_update(self, force=False):
        """Chỉ hỏi GitHub lúc cửa sổ đang mở trước mắt người dùng"""
        form = self._window.native if self._window is not None else None
        if form is not None and form.Visible and "Minimized" not in str(form.WindowState):
            return self._up.check(force is True)
        return self._up.state()

    def get_update(self):
        return self._up.state()

    def start_update(self):
        job = self._job
        return self._up.state() if job and not job["kept"] else self._up.start()      # đang thử ép xung thì chưa cài

    def cancel_update(self):
        self._up.cancel()

    # ---- thoát hẳn mà giữ tối ưu ----
    def leave(self):
        self._soon(self._leave)

    def leave_info(self):
        """→ cấu hình GPU sẽ ở lại mà không còn ai canh nếu thoát bây giờ, hoặc None"""
        job = self._job
        return job["id"] if job and job["kept"] and self._gpu and self._gpu.volatile else None

    def _leave(self):
        if self._leaving:
            return
        self._leaving = True
        self._overlay_sync()
        self._engine.leave()
        self._limiter.leave()
        self._gpu_leave()
        self._exit()

    def get_memory(self):
        return self._engine.memory()

    def set_option(self, key, value):
        if key == "on_close" and value not in ON_CLOSE:
            return
        if key in ("power", "autotrim", "lang", "on_close", "boot") and type(value) is type(DEFAULTS[key]):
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

    def _soon(self, fn):
        """Để giao diện nhận xong câu trả lời rồi cửa sổ mới đóng"""
        t = threading.Timer(0.3, fn)
        t.daemon = True
        t.start()

    def close(self):
        """Ẩn cửa sổ, app vẫn canh máy ở cạnh đồng hồ"""
        if self._tray is None:
            self._window.minimize()
            return
        self._window.hide()
        self._sleep()
        if not self._cfg["tray_tip"]:
            self._cfg["tray_tip"] = True
            self._save()
            self._on_ui(lambda: self._tray.tell(TRAY.get(self._cfg["lang"], TRAY["en"])[3]))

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
        if self._window is None:              # đang chạy ẩn, chưa có cửa sổ: main() sẽ tạo
            if self._mini is not None:
                self._mini.finish("open")
            return
        form = self._window.native
        asleep = form is not None and (not form.Visible or "Minimized" in str(form.WindowState))
        if asleep:
            self._drawn.clear()
        self._window.show()
        self._window.restore()
        try:
            self._on_ui(lambda: self._window.native.Activate())
        except Exception as e:                # noqa: BLE001
            self._log.warning("Không đưa được cửa sổ lên trước: %s", e)
        if asleep:
            threading.Thread(target=self._redraw, daemon=True).start()

    def painted(self):
        """Giao diện báo là vừa vẽ xong thật sự"""
        self._drawn.set()

    def _redraw(self, first=2):
        """Hiện lại mà WebView2 vẫn chưa vẽ (cửa sổ xám) thì tắt bật phần giao diện cho nó vẽ lại"""
        def again():
            view = self._window.native.browser.webview
            view.Visible = False
            view.Visible = True
        for n in range(3):
            if self._drawn.wait(first if n == 0 else 2) or self._quitting or not self._window.native.Visible:
                return
            self._log.warning("Cửa sổ hiện mà chưa vẽ, vẽ lại")
            try:
                self._on_ui(again)
            except Exception as e:            # noqa: BLE001
                self._log.warning("Không vẽ lại được: %s", e)

    def _exit(self):
        self._quitting = True
        if self._window is None:
            if self._mini is not None:
                self._mini.finish("exit")
            return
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
        self._soon(self._ask_close)           # Alt+F4 hoặc đóng từ thanh tác vụ
        return False

    def _ask_close(self):
        if self._cfg["on_close"] == "hide":
            self.close()
        else:
            self._show()
            self._window.evaluate_js("askClose()")

    def _attach(self):
        form = self._window.native

        def build():
            try:
                from System.Windows.Forms import CloseReason

                def allow(sender, e):         # Windows tắt máy hay Task Manager thì không chặn
                    if e.CloseReason != CloseReason.UserClosing:
                        e.Cancel = False
                        self._gpu_mark("")    # tắt máy bình thường, không phải treo
                form.FormClosing += allow
                self._tray = Tray(lambda: self._cfg["lang"], self._show, self._leave, self._exit)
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


def _look(form, save):
    """→ số màu khác nhau thấy trên màn hình ở chỗ cửa sổ (cửa sổ xám trống chỉ có một, hai màu), -1 nếu không chụp được"""
    try:
        import clr
        clr.AddReference("System.Drawing")
        from System.Drawing import Bitmap, Graphics
        b = form.Bounds
        shot = Bitmap(b.Width, b.Height)
        Graphics.FromImage(shot).CopyFromScreen(b.X, b.Y, 0, 0, shot.Size)
        shot.Save(save)
        return len({shot.GetPixel(x, y).ToArgb() for x in range(4, b.Width - 4, 4) for y in range(4, b.Height - 4, 4)})
    except Exception:                         # noqa: BLE001
        return -1


def _probe_quiet(api, path):
    """tools/build.py: chạy ẩn như lúc mở cùng Windows, mở cửa sổ lên rồi nhìn xem bên trong có gì không."""
    guard = threading.Timer(90, lambda: os._exit(3))
    guard.daemon = True
    guard.start()
    steps = []

    def drawn(name):
        form = api._window.native
        ok = api._drawn.wait(15)
        time.sleep(1.5)
        n = _look(form, os.path.join(os.path.dirname(os.path.abspath(path)), "window-%s.png" % name))
        steps.append("%s=%s(%d mau)" % (name, "ok" if ok and form.Visible and (n >= 8 or n < 0) else "SAI", n))
    try:
        for _ in range(60):
            if api._mini is not None and api._mini.added:
                break
            time.sleep(0.25)
        steps.append("khay=%s" % ("ok" if api._mini is not None and api._mini.added and api._window is None else "SAI"))
        time.sleep(2)
        api._show()
        for _ in range(80):
            if api._window is not None and api._window.native is not None and api._tray is not None:
                break
            time.sleep(0.25)
        drawn("mo-tu-khay")
        api.close()
        time.sleep(4)
        api._show()
        drawn("mo-lai")
    except BaseException:                     # noqa: BLE001
        import traceback
        steps.append("SAI\n" + traceback.format_exc())
    with open(path, "w", encoding="utf-8") as f:
        f.write(" ".join(steps))
    api._exit()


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


class Link:
    """Đầu dây của tiến trình phụ, xem gpu.guard"""

    def __init__(self, win, pid, tag):
        self.win, self.app = win, win.process(pid)
        self.ev = {k: win.event(tag + k, False) for k in GPU_EVENTS}
        self.ok = bool(self.app) and all(self.ev.values())

    def tell(self, name):
        self.win.signal(self.ev[name])

    def asked(self, name, ms):
        return self.win.wait(self.ev[name], ms)

    def beat(self):
        came = self.win.wait(self.ev["beat"], 0)
        if came:
            self.win.clear(self.ev["beat"])
        return came

    def alive(self):
        return not self.win.wait(self.app, 0)


def gpu_guard(vendor, *args):
    """Tiến trình phụ quyền Admin. Chỉ nhận mấy con số, và gpu.py ép chúng vào giới hạn an toàn."""
    if vendor not in gpu.CARDS:
        return 1
    card = gpu.open_card(vendor)
    if args == ("reset",):
        return 0 if gpu.settle(card, gpu.stock_of(card.limits())) else 1
    from winapi import Win
    link = Link(Win(), int(args[0]), args[1])
    if not link.ok:
        return 1                              # không nói chuyện được với app thì không chỉnh gì
    return gpu.guard(card, {k: None if v == "x" else int(v) for k, v in zip(gpu.KEYS, args[2:5])}, link)


def allow_fps(sid):
    """Bản phụ quyền Admin, xem Api.allow_fps. → 0 nếu tài khoản đã ở trong nhóm, không thì mã lỗi Windows"""
    if not re.fullmatch(r"S-1-[0-9-]{3,180}", sid):
        return 1
    from winapi import Win
    code = Win().fps_group(sid, add=True)
    return 1 if code < 0 else code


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
            card = gpu.open_card()
            steps.append("gpu=%s:%s" % (card.vendor, json.dumps([card.limits(), card.live()]).replace(" ", "")))
        except Exception as e:                # noqa: BLE001 — máy không có card phù hợp cũng là bình thường
            steps.append("gpu=khong(%r)" % e)
        try:
            steps.append("cpu-do=%s" % cards.CpuHeat(hw["cpu"]["name"]).read())
        except Exception as e:                # noqa: BLE001 — chỉ máy có đồ hoạ AMD mới đọc được
            steps.append("cpu-do=khong(%r)" % e)
        try:
            with updater.open_url("https://github.com/robots.txt") as r:
                steps.append("mang=%s" % ("ok" if r.status == 200 else r.status))
        except OSError as e:
            steps.append("mang=khong(%s)" % e)
        steps.append("nhom-fps=%d" % win.fps_group(win.my_sid()))
        ev = win.event("PoptimizerTest", True)
        other = win.event("PoptimizerTest", False)
        me = win.process(win.pid)
        quiet = other and me and not win.wait(other, 0) and not win.wait(me, 0)
        win.signal(ev)
        heard = win.wait(other, 0)
        win.clear(other)
        steps.append("ban-phu=%s" % ("ok" if quiet and heard and not win.wait(ev, 0) else "SAI"))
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
        steps.append(cpu.trial(win, tempfile.mkdtemp(), make_log()))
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
    try:
        steps.append(overlay.trial(eng, None, os.path.join(os.path.dirname(os.path.abspath(path)), "overlay-%s-%d.png")))
    except BaseException:                     # noqa: BLE001
        steps.append("SAI\n" + traceback.format_exc())
    with open(path, "w", encoding="utf-8") as f:
        f.write(" ".join(steps))


def open_window(api, html):
    """Tạo cửa sổ rồi chạy tới khi nó đóng hẳn"""
    import webview
    win = api._window = webview.create_window(
        NAME, html=html, js_api=api, width=WIN_W, height=WIN_H, resizable=False,
        background_color="#202020", frameless=True, easy_drag=False)

    def on_shown():
        for step in (lambda: style_window(win), api._attach):
            try:
                step()
            except Exception as e:            # noqa: BLE001
                api._log.warning("Cửa sổ thiếu một phần: %s", e)
        threading.Thread(target=api._redraw, args=(15,), daemon=True).start()
        if "--selftest-update" in sys.argv:   # tools/build.py: thử cài đè rồi tự mở lại
            probe = threading.Timer(5, lambda: api._up.install(sys.argv[-1]))
            probe.daemon = True
            probe.start()

    win.events.shown += on_shown
    win.events.closing += api._closing
    webview.start()


def main():
    for out in (sys.stdout, sys.stderr):
        if out is not None:
            out.reconfigure(errors="replace")
    if "--clear" in sys.argv:                 # bản phụ quyền Admin, xem Api.clear_list
        from winapi import Win
        sys.exit(0 if Win().clear_list(sys.argv[-1]) else 1)
    if "--gpu" in sys.argv:
        sys.exit(gpu_guard(*sys.argv[sys.argv.index("--gpu") + 1:]))
    if "--allow-fps" in sys.argv:
        sys.exit(allow_fps(sys.argv[-1]))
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
        cpu.Limiter(Win(), DATA, log).recover()
        return
    auto = "--autostart" in sys.argv
    lock = single_instance()
    if lock is None:
        if not auto:
            knock(b"w")
        return
    import ctypes
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Long." + NAME)
    win32 = Win()
    win32.raise_self()
    api = Api(win32, log)
    with open(HTML, encoding="utf-8") as f:
        html = f.read()
    api._limiter.recover()                    # trước khi Engine đổi chế độ nguồn
    api._engine.start()
    api._limiter.set(api._cfg["cpu"])
    api._overlay_sync()
    check = sys.argv[-1] if "--selftest-quiet" in sys.argv else None
    if check or auto and not api._cfg["boot"]:
        api._mini = minitray.MiniTray(NAME, ICON, lambda: list(zip(TRAY.get(api._cfg["lang"], TRAY["en"]),
                                                                   (api._show, api._exit, api._leave))))
    threading.Thread(target=api._listen, args=(lock,), daemon=True).start()
    if check:
        threading.Thread(target=_probe_quiet, args=(api, check), daemon=True).start()
    try:
        answer = "open"
        if api._mini is not None:
            answer = api._mini.run()
            api._mini = None
        if answer != "exit":
            open_window(api, html)
    finally:
        if not api._leaving:
            api._leaving = True
            api._overlay_sync()
            api._gpu_stop()                   # trả card, CPU và mọi app về như cũ
            api._limiter.stop()
            api._engine.close()


if __name__ == "__main__":
    main()
