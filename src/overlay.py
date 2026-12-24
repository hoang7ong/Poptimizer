# -*- coding: utf-8 -*-
"""
overlay.py — thông số hiện đè lên game.

Overlay là một cửa sổ riêng, trong suốt, chuột bấm xuyên qua. Không chèn gì vào game, không mở tiến trình game.
FPS đếm từ nhật ký ETW của Windows (mỗi lần game đưa một khung hình ra màn hình, Windows ghi một dòng).
Muốn đọc nhật ký này, tài khoản phải thuộc nhóm Performance Log Users, hoặc app chạy quyền Admin.

build() dựng danh sách nét vẽ, không đụng tới Windows. Cùng một danh sách được vẽ ở hai nơi:
Layer.draw() trên game và ô xem trước trong ui.html.
"""

import ctypes
import struct
import threading
import time
import uuid
from collections import deque
from ctypes import POINTER, byref, c_int, c_uint32, c_uint64, c_void_p, c_wchar_p

KEYS = ("fps", "ms", "cpu", "gpu", "ram", "vram")
SHOW = ("off", "text", "graph", "both")
CHOICES = {"theme": ("tactical", "classic", "bar", "mini"), "corner": ("tl", "tr", "bl", "br"),
           "size": ("s", "m", "l"), "when": ("game", "always")}
DEFAULT = {"on": False, "theme": "tactical", "corner": "tl", "size": "m", "when": "game", "strict": False,
           "fps": "both", "ms": "both", "cpu": "text", "gpu": "text", "ram": "text", "vram": "off"}
SCALE = {"s": 0.85, "m": 1.0, "l": 1.3}
# App hay phủ kín màn hình nhưng không phải game
NOT_GAMES = set("""chrome.exe msedge.exe firefox.exe brave.exe opera.exe coccoc.exe vlc.exe mpv.exe mpc-hc64.exe potplayermini64.exe
obs64.exe powerpnt.exe photos.exe video.ui.exe figma.exe""".split())
# Game esports có anti-cheat: chỉ hiện overlay khi người dùng đã bật và nhận rủi ro
ESPORTS = set("""cs2.exe csgo.exe valorant.exe valorant-win64-shipping.exe leagueclient.exe leagueclientux.exe riotclientservices.exe
dota2.exe r5apex.exe r5apex_dx12.exe fortniteclient-win64-shipping.exe tslgame.exe overwatch.exe rainbowsix.exe rainbowsix_vulkan.exe
rainbowsix_dx11.exe cod.exe rocketleague.exe marvel-win64-shipping.exe""".split()) | {"league of legends.exe"}


def clean(cfg):
    """Bỏ giá trị lạ, thiếu thì lấy mặc định"""
    out = dict(DEFAULT)
    for k, v in cfg.items() if type(cfg) is dict else ():
        if k in ("on", "strict") and type(v) is bool or v in CHOICES.get(k, SHOW if k in KEYS else ()):
            out[k] = v
    return out


# ---------------------------------------------------------------- dựng hình
LABEL = {"fps": "FPS", "ms": "Frame time", "cpu": "CPU", "gpu": "GPU", "ram": "RAM", "vram": "VRAM"}
SHORT = dict(LABEL, ms="TIME")
SLOTS = {"ms": 200}                      # số điểm trên biểu đồ; còn lại 60


def _gb(b):
    return "%.1f" % (b / (1 << 30))


def parts(key, st):
    """→ [(số, đơn vị), ...]; số nào máy không đo được thì bỏ"""
    rows = {"fps": (("fps", "%.0f", "FPS"), ("low", "%.0f", "low")), "ms": (("ms", "%.1f", "ms"),),
            "cpu": (("cpu", "%.0f", "%"), ("cpu_mhz", "%.0f", "MHz"), ("cpu_w", "%.0f", "W")),
            "gpu": (("gpu", "%.0f", "%"), ("gpu_t", "%.0f", "°C"), ("gpu_mhz", "%.0f", "MHz"), ("gpu_w", "%.0f", "W")),
            "ram": (("ram", _gb, "GB"),), "vram": (("vram", _gb, "GB"),)}[key]
    out = []
    for name, form, unit in rows:
        v = st.get(name)
        if v is not None:
            out.append((form(v) if callable(form) else form % v, unit))
    return out or [("--", rows[0][2])]


def _text(x, y, size, color, s, bold=False, align="l"):
    """y là đường chân chữ"""
    return ["text", x, y, size, color, bold, align, s]


def _chart(x, y, w, h, key, st, color, fill=0.18):
    vals, n = list(st["hist"].get(key, ()))[-SLOTS.get(key, 60):], SLOTS.get(key, 60)
    if len(vals) < 2:
        return []
    top = {"cpu": 100, "gpu": 100, "ram": st.get("ram_max"), "vram": st.get("vram_max")}.get(key) \
        or max({"fps": 60, "ms": 20}.get(key, 1), max(vals) * 1.15)
    pts = []
    for i, v in enumerate(vals):
        pts += [round(x + w - (len(vals) - 1 - i) * w / (n - 1), 1), round(y + h - min(1, v / top) * h, 1)]
    return [["fill", [pts[0], y + h] + pts + [pts[-2], y + h], color, fill], ["line", pts, color, 1.5]]


def _joined(key, st):
    return "  ".join(v + ("" if u in ("%", "°C") else " ") + u for v, u in parts(key, st))


def _tactical(text, graph, st):
    """Chữ trắng trần ở một góc, mỗi biểu đồ một ô ở góc đối diện"""
    out = []
    if text:
        ops = []
        for i, k in enumerate(text):
            ops += [_text(0, 15 + i * 20, 14, "#c9d1d6", LABEL[k]), _text(88, 15 + i * 20, 14, "#ffffff", _joined(k, st), True)]
        out.append({"side": 0, "w": 340, "h": 20 * len(text) + 2, "ops": ops})
    if graph:
        ops = []
        for i, k in enumerate(graph):
            y = i * 66
            ops += [["box", 0, y, 220, 62, "#0f1923", 0.66], _text(9, y + 17, 12, "#c9d1d6", LABEL[k]),
                    _text(211, y + 17, 12, "#ffffff", " ".join(parts(k, st)[0]), True, "r")]
            ops += _chart(9, y + 25, 202, 30, k, st, "#ff4655" if k == "ms" else "#3ddc97")
        out.append({"side": 1, "w": 220, "h": 66 * len(graph) - 4, "ops": ops})
    return out


def _classic(text, graph, st):
    """Bảng nhiều cột, tên có màu, số màu cam"""
    color = {"fps": "#ff6b9d", "ms": "#ff6b9d", "cpu": "#4cc2ff", "ram": "#4cc2ff", "gpu": "#5fd35f", "vram": "#5fd35f"}
    cols = max([len(parts(k, st)) for k in text] + [2])
    w, ops, y = 74 + cols * 88, [], 6
    for k in text:
        ops.append(_text(10, y + 20, 20, color[k], SHORT[k], True))
        for i, (v, u) in enumerate(parts(k, st)):
            ops += [_text(74 + i * 88 + 54, y + 20, 20, "#ff9a3c", v, True, "r"), _text(74 + i * 88 + 57, y + 20, 11, "#ff9a3c", u)]
        y += 26
    for k in graph:
        ops += [_text(10, y + 15, 11, color[k], SHORT[k], True), _text(w - 10, y + 15, 11, "#ff9a3c", " ".join(parts(k, st)[0]), True, "r")]
        ops += _chart(10, y + 20, w - 20, 28, k, st, color[k])
        y += 54
    return [{"side": 0, "w": w, "h": y + 6, "ops": [["box", 0, 0, w, y + 6, "#000000", 0.45]] + ops}]


def _bar(text, graph, st):
    """Một dải ngang mảnh"""
    ops, x = [], 12
    for k in KEYS:
        if k not in text and k not in graph:
            continue
        ops.append(_text(x, 19, 12, "#9fb0bb", SHORT[k]))
        x += len(SHORT[k]) * 8 + 8
        if k in text:
            for v, u in parts(k, st):
                room = {"MHz": 38, "ms": 34, "GB": 32}.get(u, 26)
                ops += [_text(x + room - 2, 19, 13, "#ffffff", v, True, "r"), _text(x + room + 1, 19, 10, "#9fb0bb", u)]
                x += room + len(u) * 6 + 9
        if k in graph:
            ops += _chart(x, 6, 64, 16, k, st, "#60cdff")
            x += 72
        x += 8
    return [{"side": 0, "w": x, "h": 28, "ops": [["box", 0, 0, x, 28, "#101418", 0.72]] + ops}]


def _mini(text, graph, st):
    """FPS cỡ lớn, còn lại nhỏ"""
    ops, y = [], 0
    for k in text:
        if k == "fps":
            ops += [_text(0, y + 32, 38, "#ffffff", parts(k, st)[0][0], True), _text(76, y + 32, 13, "#c9d1d6", "FPS")]
            y += 42
        else:
            ops += [_text(0, y + 13, 12, "#c9d1d6", LABEL[k]), _text(76, y + 13, 12, "#ffffff", _joined(k, st), True)]
            y += 18
    for k in graph:
        ops += _chart(0, y + 4, 170, 26, k, st, "#ffffff", 0.12)
        y += 34
    return [{"side": 0, "w": 270, "h": y + 2, "ops": ops}]


def build(cfg, st):
    """→ [{side: 0 góc đã chọn, 1 góc đối diện, w, h, ops}, ...] tính theo màn hình cao 1080"""
    text = [k for k in KEYS if cfg[k] in ("text", "both")]
    graph = [k for k in KEYS if cfg[k] in ("graph", "both")]
    if not text and not graph:
        return []
    return {"tactical": _tactical, "classic": _classic, "bar": _bar, "mini": _mini}[cfg["theme"]](text, graph, st)


def sample():
    """Số mẫu cho ô xem trước"""
    from math import sin
    g = 1 << 30
    return {"fps": 144, "low": 98, "ms": 6.9, "cpu": 44, "cpu_mhz": 4300, "cpu_w": 52, "gpu": 87, "gpu_t": 64, "gpu_mhz": 1830,
            "gpu_w": 212, "ram": 13.1 * g, "ram_max": 32 * g, "vram": 3.4 * g, "vram_max": 8 * g,
            "hist": {"fps": [140 + 12 * sin(i / 5) - (45 if i in (21, 22, 44) else 0) for i in range(60)],
                     "ms": [6.9 + 0.7 * sin(i * 1.7) + (9 if i in (70, 71, 148) else 0) for i in range(200)],
                     "cpu": [44 + 14 * sin(i / 4) for i in range(60)], "gpu": [86 + 8 * sin(i / 6) for i in range(60)],
                     "ram": [13.1 * g] * 60, "vram": [3.4 * g + 0.2 * g * sin(i / 9) for i in range(60)]}}


# ---------------------------------------------------------------- đếm khung hình
DXGI, D3D9, KERNEL = (uuid.UUID(x).bytes_le for x in ("ca11c036-0102-4a2d-a6ad-f03cfed5d3c9", "783aca0a-790e-4d7f-8451-aa850511c6b9",
                                                      "802ec45a-1e99-4b83-9920-87c98277ba9d"))
SESSION = "PoptimizerFps"
DENIED = 5


class FILTER(ctypes.Structure):          # EVENT_FILTER_DESCRIPTOR
    _fields_ = [("ptr", c_uint64), ("size", c_uint32), ("type", c_uint32)]


class ENABLE(ctypes.Structure):          # ENABLE_TRACE_PARAMETERS
    _fields_ = [("version", c_uint32), ("prop", c_uint32), ("flags", c_uint32), ("source", ctypes.c_ubyte * 16),
                ("filters", c_void_p), ("count", c_uint32)]


class LOGFILE(ctypes.Structure):         # EVENT_TRACE_LOGFILEW
    _fields_ = [("file", c_wchar_p), ("logger", c_wchar_p), ("time", c_uint64), ("read", c_uint32), ("mode", c_uint32),
                ("event", ctypes.c_ubyte * 88), ("header", c_uint64 * 35), ("on_buffer", c_void_p), ("size", c_uint32),
                ("filled", c_uint32), ("lost", c_uint32), ("on_event", c_void_p), ("kernel", c_uint32), ("context", c_void_p)]


def _props():
    """EVENT_TRACE_PROPERTIES: phiên thời gian thực, đồng hồ QPC, buffer 64 KB"""
    size = 120 + 2 * (len(SESSION) + 1)
    b = ctypes.create_string_buffer(size)
    struct.pack_into("<I", b, 0, size)
    struct.pack_into("<II", b, 40, 1, 0x20000)                       # ClientContext, WNODE_FLAG_TRACED_GUID
    struct.pack_into("<IIIIII", b, 48, 64, 4, 16, 0, 0x100, 1)       # ..., EVENT_TRACE_REAL_TIME_MODE, FlushTimer
    struct.pack_into("<I", b, 116, 120)                              # LoggerNameOffset
    return b


class Frames:
    def __init__(self):
        self.seen, self.handle, self.code = {}, None, None           # (PID, swapchain) → thời điểm, đơn vị 100 ns
        self.thread, self.calls = None, []

    def on_event(self, addr):
        try:
            head = ctypes.string_at(addr, 104)
            pid, when = struct.unpack_from("<Iq", head, 12)          # EVENT_RECORD: xem evntcons.h
            who, what = head[24:40], struct.unpack_from("<H", head, 40)[0]
            chain = "kernel"
            if who != KERNEL:
                data = struct.unpack_from("<Q", head, 96)[0]
                if struct.unpack_from("<H", head, 86)[0] < 12 or not data:
                    return
                chain, flags = struct.unpack("<QI", ctypes.string_at(data, 12))
                if who == DXGI and flags & 1:                        # DXGI_PRESENT_TEST: không vẽ gì
                    return
            elif what != 184:
                return
            d = self.seen.get((pid, chain))
            if d is None:
                if len(self.seen) > 200:
                    self.seen.clear()
                d = self.seen[pid, chain] = deque(maxlen=6000)
            d.append(when)
        except Exception:                                            # noqa: BLE001 — lỗi ở đây không được lọt về Windows
            pass

    def open(self):
        """→ 0 được · 5 chưa có quyền · số khác: mã lỗi Windows"""
        a = self.a = ctypes.WinDLL("advapi32")
        a.StartTraceW.argtypes = [POINTER(c_uint64), c_wchar_p, c_void_p]
        a.ControlTraceW.argtypes = [c_uint64, c_wchar_p, c_void_p, c_uint32]
        a.EnableTraceEx2.argtypes = [c_uint64, c_void_p, c_uint32, ctypes.c_ubyte, c_uint64, c_uint64, c_uint32, c_void_p]
        a.OpenTraceW.argtypes, a.OpenTraceW.restype = [c_void_p], c_uint64
        a.ProcessTrace.argtypes = [POINTER(c_uint64), c_uint32, c_void_p, c_void_p]
        a.CloseTrace.argtypes = [c_uint64]
        a.ControlTraceW(0, SESSION, _props(), 1)                     # phiên bỏ quên của lần chạy bị tắt ngang
        h = c_uint64()
        self.code = a.StartTraceW(byref(h), SESSION, _props())
        if self.code:
            return self.code
        self.handle, self.seen = h.value, {}
        for who, ids, words in ((DXGI, (42, 55), 0), (D3D9, (1,), 0), (KERNEL, (184,), 0x8000001)):
            ev = struct.pack("<BBH%dH" % len(ids), 1, 0, len(ids), *ids)
            box = ctypes.create_string_buffer(ev, len(ev))
            f = FILTER(ctypes.addressof(box), len(ev), 0x80000200)   # EVENT_FILTER_TYPE_EVENT_ID
            p = ENABLE(version=2, filters=ctypes.addressof(f), count=1)
            code = a.EnableTraceEx2(self.handle, who, 1, 4, words, 0, 0, byref(p))
            if code and who == DXGI:
                self.code = code
                self.close()
                return code
        call = ctypes.WINFUNCTYPE(None, c_void_p)(self.on_event)
        self.calls = self.calls[-3:] + [call]                        # Windows còn gọi tới thì chưa được xoá
        log = LOGFILE(logger=SESSION, mode=0x10000100, on_event=ctypes.cast(call, c_void_p).value)
        reader = c_uint64(a.OpenTraceW(byref(log)))
        if reader.value == 0xFFFFFFFFFFFFFFFF:
            self.code = ctypes.windll.kernel32.GetLastError() or 1
            self.close()
            return self.code

        def read():
            a.ProcessTrace(byref(reader), 1, None, None)             # chạy tới khi phiên bị đóng
            a.CloseTrace(reader.value)
        self.thread = threading.Thread(target=read, daemon=True)
        self.thread.start()
        return 0

    def flush(self):
        if self.handle is not None:
            self.a.ControlTraceW(self.handle, None, _props(), 3)

    def close(self):
        if self.handle is not None:
            self.a.ControlTraceW(self.handle, None, _props(), 1)
            self.handle = None
            if self.thread is not None:
                self.thread.join(3)
                self.thread = None

    def of(self, pid, now=None):
        """→ (FPS, FPS của 1% khung hình chậm nhất trong 10 giây, [mili giây của từng khung hình gần nhất])"""
        now = int((time.time() + 11644473600) * 1e7) if now is None else now
        runs = {chain: [t for t in list(d) if t > now - 100_000_000] for (p, chain), d in list(self.seen.items()) if p == pid}
        spare = runs.pop("kernel", [])                               # game Vulkan, OpenGL chỉ có dòng này
        best = max(runs.values(), key=len, default=[]) or spare
        last = [t for t in best if t > now - 15_000_000]
        last = [t for t in last if t > last[-1] - 10_000_000] if last else []
        if len(last) < 2:
            return None, None, []
        gaps = [(b - a) / 10000 for a, b in zip(best, best[1:]) if b > a]
        slow = sorted(gaps)[-max(1, len(gaps) // 100):]
        return ((len(last) - 1) * 1e7 / max(1, last[-1] - last[0]),
                1000 * len(slow) / sum(slow) if len(gaps) >= 200 else None, gaps[-200:])


# ---------------------------------------------------------------- các số khác
class ITEM(ctypes.Structure):            # PDH_FMT_COUNTERVALUE_ITEM_W
    _fields_ = [("name", c_wchar_p), ("status", c_uint32), ("value", ctypes.c_double)]


class Counters:
    """Bộ đếm hiệu năng của Windows. Đường dẫn có thể chứa dấu *"""

    def __init__(self, paths):
        d = self.d = ctypes.WinDLL("pdh")
        d.PdhOpenQueryW.argtypes = [c_wchar_p, c_void_p, POINTER(c_void_p)]
        d.PdhAddEnglishCounterW.argtypes = [c_void_p, c_wchar_p, c_void_p, POINTER(c_void_p)]
        d.PdhCollectQueryData.argtypes = d.PdhCloseQuery.argtypes = [c_void_p]
        d.PdhGetFormattedCounterArrayW.argtypes = [c_void_p, c_uint32, POINTER(c_uint32), POINTER(c_uint32), c_void_p]
        self.q, self.c = c_void_p(), {}
        d.PdhOpenQueryW(None, None, byref(self.q))
        for key, path in paths.items():
            c = c_void_p()
            if d.PdhAddEnglishCounterW(self.q, path, None, byref(c)) & 0xFFFFFFFF == 0:
                self.c[key] = c
        d.PdhCollectQueryData(self.q)

    def read(self):
        """→ {tên: {phần đo: số}}"""
        self.d.PdhCollectQueryData(self.q)
        out = {}
        for key, c in self.c.items():
            size, n = c_uint32(0), c_uint32(0)
            self.d.PdhGetFormattedCounterArrayW(c, 0x8200, byref(size), byref(n), None)      # DOUBLE | NOCAP100
            if not size.value:
                continue
            buf = ctypes.create_string_buffer(size.value)
            if self.d.PdhGetFormattedCounterArrayW(c, 0x8200, byref(size), byref(n), buf) == 0:
                items = ctypes.cast(buf, POINTER(ITEM))
                out[key] = {}
                for i in range(n.value):
                    if items[i].status in (0, 1):
                        out[key][items[i].name] = out[key].get(items[i].name, 0) + items[i].value
        return out

    def close(self):
        self.d.PdhCloseQuery(self.q)


def busiest(engines):
    """GPU Engine: mỗi tiến trình một dòng cho mỗi khối của card → phần trăm của khối bận nhất"""
    total = {}
    for name, v in engines.items():
        unit = name[name.find("luid_"):]
        total[unit] = total.get(unit, 0) + v
    return min(100, max(total.values(), default=0))


class Sensors:
    def __init__(self, engine, card):
        self.engine, self.card, self.worked = engine, card, False    # card: xem cards.py, hoặc None; worked: đã từng đọc được
        paths = {"perf": r"\Processor Information(_Total)\% Processor Performance", "energy": r"\Energy Meter(*)\Power"}
        if card is None or card.vendor != "nvidia":                  # hãng khác không báo đủ thì hỏi Windows
            paths.update(gpu=r"\GPU Engine(*engtype_3D)\Utilization Percentage", vram=r"\GPU Adapter Memory(*)\Dedicated Usage")
        self.pdh, self.base = Counters(paths), 0
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                self.base = winreg.QueryValueEx(k, "~MHz")[0]
        except OSError:
            pass

    def read(self):
        c, out = self.pdh.read(), {"cpu": self.engine.total * 100}
        out["ram"], out["ram_max"] = self.engine.win.memory()
        perf = c.get("perf", {}).get("_Total")
        if perf and self.base:
            out["cpu_mhz"] = self.base * perf / 100
        watt = sum(v for n, v in c.get("energy", {}).items() if n.upper().endswith("_PKG")) / 1000
        if watt > 0:
            out["cpu_w"] = watt
        if self.card is not None:
            g = self.card.live()
            if g["temp"] is not None or g["core"] is not None:
                self.worked = True
            elif self.worked:                                        # driver vừa khởi động lại
                self.card.reopen()
            out.update(gpu=g["load"], gpu_t=g["temp"], gpu_mhz=g["core"], gpu_w=g["watt"])
            if g["vram"]:
                out["vram"], out["vram_max"] = g["vram"]
        if out.get("gpu") is None and c.get("gpu"):
            out["gpu"] = busiest(c["gpu"])
        if out.get("vram") is None and c.get("vram"):
            out["vram"] = max(c["vram"].values())
        return out


# ---------------------------------------------------------------- cửa sổ trong suốt
class POINT(ctypes.Structure):
    _fields_ = [("x", c_int), ("y", c_int)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", c_void_p), ("message", c_uint32), ("w", c_uint64), ("l", c_uint64), ("time", c_uint32), ("pt", POINT),
                ("private", c_uint32)]


class Layer:
    """Một mảnh overlay. Phải tạo và vẽ trên cùng một luồng."""
    FONT = "Bahnschrift"                 # có sẵn từ Windows 10

    def __init__(self):
        import clr
        clr.AddReference("System.Drawing")
        import System
        import System.Drawing as D
        from System.Drawing.Drawing2D import SmoothingMode
        from System.Drawing.Imaging import PixelFormat
        from System.Drawing.Text import TextRenderingHint
        self.S, self.D, self.fonts = System, D, {}
        self.setup = SmoothingMode.AntiAlias, TextRenderingHint.AntiAlias, PixelFormat.Format32bppPArgb
        u, g = self.u, self.g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
        u.CreateWindowExW.restype = u.GetDC.restype = g.CreateCompatibleDC.restype = g.SelectObject.restype = c_void_p
        u.CreateWindowExW.argtypes = [c_uint32, c_wchar_p, c_wchar_p, c_uint32, c_int, c_int, c_int, c_int] + [c_void_p] * 4
        u.UpdateLayeredWindow.argtypes = [c_void_p, c_void_p, c_void_p, c_void_p, c_void_p, c_void_p, c_uint32, c_void_p, c_uint32]
        u.ShowWindow.argtypes, u.DestroyWindow.argtypes = [c_void_p, c_int], [c_void_p]
        u.SetWindowPos.argtypes = [c_void_p, c_void_p, c_int, c_int, c_int, c_int, c_uint32]
        u.GetDC.argtypes, u.ReleaseDC.argtypes = [c_void_p], [c_void_p, c_void_p]
        g.CreateCompatibleDC.argtypes = g.DeleteDC.argtypes = g.DeleteObject.argtypes = [c_void_p]
        g.SelectObject.argtypes = [c_void_p, c_void_p]
        # TOPMOST, TRANSPARENT (chuột xuyên qua), TOOLWINDOW (không hiện ở Alt+Tab), LAYERED, NOACTIVATE
        self.h = u.CreateWindowExW(0x080800A8, "Static", "Poptimizer overlay", 0x80000000, 0, 0, 1, 1, None, None, None, None)
        if not self.h:
            raise OSError("CreateWindowEx")
        self.shown = False

    def _font(self, size, bold):
        f = self.fonts.get((size, bold))
        if f is None:
            D = self.D
            style = D.FontStyle.Bold if bold else D.FontStyle.Regular
            font = D.Font(self.FONT, self.S.Single(size), style, D.GraphicsUnit.Pixel)
            fam = font.FontFamily
            f = self.fonts[size, bold] = font, size * fam.GetCellAscent(style) / fam.GetEmHeight(style)
        return f

    def _color(self, text, alpha=1.0):
        return self.D.Color.FromArgb(round(alpha * 255), int(text[1:3], 16), int(text[3:5], 16), int(text[5:7], 16))

    def paint(self, panel, k):
        """→ Bitmap"""
        D, F = self.D, self.S.Single
        smooth, hint, form = self.setup
        bmp = D.Bitmap(max(1, round(panel["w"] * k) + 2), max(1, round(panel["h"] * k) + 2), form)
        g = D.Graphics.FromImage(bmp)
        g.SmoothingMode, g.TextRenderingHint = smooth, hint

        def points(flat):
            return self.S.Array[D.PointF]([D.PointF(F(a * k), F(b * k)) for a, b in zip(flat[::2], flat[1::2])])
        try:
            for op in panel["ops"]:
                if op[0] == "box":
                    brush = D.SolidBrush(self._color(op[5], op[6]))
                    g.FillRectangle(brush, *(F(v * k) for v in op[1:5]))
                    brush.Dispose()
                elif op[0] == "fill":
                    brush = D.SolidBrush(self._color(op[2], op[3]))
                    g.FillPolygon(brush, points(op[1]))
                    brush.Dispose()
                elif op[0] == "line":
                    pen = D.Pen(self._color(op[2]), F(op[3] * k))
                    g.DrawLines(pen, points(op[1]))
                    pen.Dispose()
                else:
                    _, x, y, size, color, bold, align, s = op
                    font, ascent = self._font(round(size * k, 1), bold)
                    sf = D.StringFormat(D.StringFormat.GenericTypographic)
                    sf.Alignment = D.StringAlignment.Far if align == "r" else D.StringAlignment.Near
                    for off, col in ((1, "#000000"), (0, color)):    # bóng đổ để đọc được trên nền sáng
                        brush = D.SolidBrush(self._color(col, 0.75 if off else 1))
                        g.DrawString(s, font, brush, F(x * k + off), F(y * k - ascent + off), sf)
                        brush.Dispose()
                    sf.Dispose()
        finally:
            g.Dispose()
        return bmp

    def draw(self, panel, k, rect, corner):
        """rect: (trái, trên, phải, dưới) của màn hình đang có game"""
        bmp = self.paint(panel, k)
        w, h, gap = bmp.Width, bmp.Height, round(14 * k)
        right = (corner[1] == "r") != bool(panel["side"])
        at = POINT(rect[2] - w - gap if right else rect[0] + gap, rect[1] + gap if corner[0] == "t" else rect[3] - h - gap)
        size, zero, blend = POINT(w, h), POINT(0, 0), (ctypes.c_ubyte * 4)(0, 0, 255, 1)       # AC_SRC_OVER, AC_SRC_ALPHA
        screen = self.u.GetDC(None)
        dc = self.g.CreateCompatibleDC(screen)
        hb = bmp.GetHbitmap(self.D.Color.FromArgb(0)).ToInt64()
        old = self.g.SelectObject(dc, hb)
        ok = self.u.UpdateLayeredWindow(self.h, screen, byref(at), byref(size), dc, byref(zero), 0, byref(blend), 2)
        self.g.SelectObject(dc, old)
        self.g.DeleteObject(hb)
        self.g.DeleteDC(dc)
        self.u.ReleaseDC(None, screen)
        bmp.Dispose()
        if not self.shown:
            self.u.ShowWindow(self.h, 4)                             # SW_SHOWNOACTIVATE
            self.shown = True
        self.u.SetWindowPos(self.h, -1, 0, 0, 0, 0, 0x13)            # luôn trên cùng, không giành bàn phím
        return bool(ok)

    def hide(self):
        if self.shown:
            self.u.ShowWindow(self.h, 0)
            self.shown = False

    def close(self):
        self.u.DestroyWindow(self.h)


# ---------------------------------------------------------------- luồng chạy overlay
class Overlay(threading.Thread):
    EVERY = 0.2

    def __init__(self, engine, cfg, log, card):
        super().__init__(daemon=True)
        self.engine, self.cfg, self.log = engine, cfg, log           # cfg: hàm trả về cấu hình hiện tại
        self.card = card                                             # hàm mở card, hoặc trả None
        self.stop_flag, self.frames = threading.Event(), Frames()
        self.off = False                                             # người dùng đã ẩn bằng phím tắt
        self.error, self.retry = "", 0.0
        self.hist = {k: deque(maxlen=60) for k in KEYS}

    def target(self):
        """→ PID của app cần hiện thông số, hoặc None"""
        cfg, e = self.cfg(), self.engine
        pid, full = e.win.foreground()
        name = e.pids.get(pid, "")
        if self.off or not name:
            return None
        if name in ESPORTS and not cfg["strict"]:
            return None
        if cfg["when"] == "always":
            return pid
        kind = e.kind(name)
        return pid if e.is_game(name) or full and kind not in ("system", "game") and name not in NOT_GAMES else None

    def state(self):
        """Đo FPS: "ok", "denied" chưa có quyền, "error", "" chưa chạy lần nào"""
        c = self.frames.code
        return "" if c is None else "ok" if c == 0 else "denied" if c == DENIED else "error"

    def _screen(self, u):
        from winapi import MONITORINFO
        m = MONITORINFO(size=ctypes.sizeof(MONITORINFO))
        u.GetMonitorInfoW(u.MonitorFromWindow(u.GetForegroundWindow(), 2), byref(m))
        return m.monitor.l, m.monitor.t, m.monitor.r, m.monitor.b

    def sample(self, pid, sensors, st, n):
        """n: đã chạy bao nhiêu nhịp. Khung hình đọc mỗi nhịp, các số khác mỗi giây."""
        self.frames.flush()
        fps, low, gaps = self.frames.of(pid)
        if n % 5 == 0:
            st.update(dict.fromkeys(("cpu_w", "gpu", "gpu_t", "gpu_mhz", "gpu_w", "vram")), **sensors.read())
            for k in ("cpu", "gpu", "ram", "vram"):
                if st.get(k) is not None:
                    self.hist[k].append(st[k])
        if n % 2 == 0:                                               # số đổi chậm hơn biểu đồ cho dễ đọc
            st.update(fps=fps, low=low, ms=1000 / fps if fps else None)
            if fps:
                self.hist["fps"].append(fps)
        st["hist"] = dict(self.hist, ms=gaps)
        return st

    def run(self):
        u = ctypes.WinDLL("user32")
        u.GetForegroundWindow.restype = u.MonitorFromWindow.restype = c_void_p
        u.MonitorFromWindow.argtypes, u.GetMonitorInfoW.argtypes = [c_void_p, c_uint32], [c_void_p, c_void_p]
        u.PeekMessageW.argtypes = [c_void_p, c_void_p, c_uint32, c_uint32, c_uint32]
        u.DispatchMessageW.argtypes = [c_void_p]
        layers, sensors, st, n, msg, pid0 = [], None, {}, 0, MSG(), None
        u.RegisterHotKey(None, 1, 0x4003, 0x4F)                      # Ctrl + Alt + O
        try:
            if self.frames.open():                                   # thử trước, để trang Overlay báo ngay nếu thiếu quyền
                self.log.warning("Không đếm được khung hình, mã lỗi %s", self.frames.code)
            self.frames.close()
            while not self.stop_flag.wait(self.EVERY):
                while u.PeekMessageW(byref(msg), None, 0, 0, 1):
                    if msg.message == 0x312:                         # WM_HOTKEY
                        self.off = not self.off
                    u.DispatchMessageW(byref(msg))
                try:
                    pid = self.target()
                    if pid is None:
                        for x in layers:
                            x.hide()
                        self.frames.close()
                        continue
                    if pid != pid0:
                        pid0 = pid
                        self.hist["fps"].clear()
                    if self.frames.handle is None and time.monotonic() >= self.retry:
                        if self.frames.open():
                            self.retry = time.monotonic() + 30
                    if sensors is None:
                        layers = layers or [Layer(), Layer()]
                        sensors = Sensors(self.engine, self.card())
                    self.sample(pid, sensors, st, n)
                    n += 1
                    cfg, rect = self.cfg(), self._screen(u)
                    panels = build(cfg, st)
                    k = (rect[3] - rect[1]) / 1080 * SCALE[cfg["size"]]
                    for i, x in enumerate(layers):
                        x.draw(panels[i], k, rect, cfg["corner"]) if i < len(panels) else x.hide()
                    self.error = ""
                except Exception as e:                               # noqa: BLE001 — hỏng một nhịp thì nhịp sau thử lại
                    if repr(e) != self.error:
                        self.error = repr(e)
                        self.log.exception("Overlay lỗi: %r", e)
                    self.stop_flag.wait(2)
        finally:
            u.UnregisterHotKey(None, 1)
            self.frames.close()
            for x in layers:
                x.close()
            if sensors is not None:
                sensors.pdh.close()

    def close(self):
        self.stop_flag.set()
        if self.is_alive():
            self.join(5)


def trial(engine, card, png):
    """Cho bước tự kiểm tra: vẽ thử, lưu ảnh lại, đo thử FPS và các bộ đếm trên Windows thật. → chuỗi kết quả"""
    x = Layer()
    try:
        ok, cfg = True, dict(DEFAULT, vram="both", cpu="both", gpu="both")
        for theme in CHOICES["theme"]:
            for i, p in enumerate(build(dict(cfg, theme=theme), sample())):
                x.paint(p, 1.5).Save(png % (theme, i))
                ok = x.draw(p, 1.0, (0, 0, 800, 600), "tl") and ok
    finally:
        x.close()
    s = Sensors(engine, card)
    time.sleep(1)
    got = s.read()
    s.pdh.close()
    f = Frames()
    code = f.open()
    if not code:
        time.sleep(2)
        f.flush()
        time.sleep(0.5)
    frames = sum(map(len, f.seen.values()))
    f.close()
    return "ve=%s do=%s etw=%s khung-hinh=%d" % ("ok" if ok else "LOI", "+".join(sorted(k for k, v in got.items() if v is not None)),
                                                 "ok" if not code else "chua-co-quyen" if code == DENIED else "LOI(%d)" % code, frames)
