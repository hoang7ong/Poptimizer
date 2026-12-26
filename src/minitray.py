# -*- coding: utf-8 -*-
"""
minitray.py — chạy ẩn ở khay khi mở cùng Windows, trước khi có cửa sổ nào.

Cửa sổ tạo ra lúc đang bị giấu thì WebView2 không vẽ gì, mở lên chỉ thấy một khung xám. Nên lúc chạy ẩn app không tạo
cửa sổ, chỉ có biểu tượng này; người dùng bấm mở thì mới tạo cửa sổ như bình thường. Cũng đỡ tốn RAM.
Gọi thẳng Win32 vì đụng tới Windows Forms ở đây sẽ làm bước khởi tạo của pywebview bị lỗi.
"""

import ctypes
import threading
from ctypes import POINTER, byref, c_int, c_ssize_t, c_uint, c_uint32, c_void_p, c_wchar, c_wchar_p

CLICK, DONE, TELL = 0x8001, 0x8002, 0x8003             # WM_APP + n
LEFT, RIGHT, BALLOON = 0x0202, 0x0205, 0x0405          # WM_LBUTTONUP, WM_RBUTTONUP, NIN_BALLOONUSERCLICK
PROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(c_ssize_t, c_void_p, c_uint, c_void_p, c_void_p)


class WNDCLASS(ctypes.Structure):
    _fields_ = [("size", c_uint), ("style", c_uint), ("proc", PROC), ("a", c_int), ("b", c_int), ("inst", c_void_p),
                ("icon", c_void_p), ("cursor", c_void_p), ("brush", c_void_p), ("menu", c_wchar_p), ("name", c_wchar_p),
                ("small", c_void_p)]


class ICONDATA(ctypes.Structure):                      # NOTIFYICONDATAW
    _fields_ = [("size", c_uint32), ("hwnd", c_void_p), ("id", c_uint), ("flags", c_uint), ("msg", c_uint), ("icon", c_void_p),
                ("tip", c_wchar * 128), ("state", c_uint32), ("mask", c_uint32), ("info", c_wchar * 256), ("version", c_uint),
                ("title", c_wchar * 64), ("kind", c_uint32), ("guid", ctypes.c_ubyte * 16), ("balloon", c_void_p)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", c_void_p), ("msg", c_uint), ("w", c_void_p), ("l", c_void_p), ("time", c_uint32), ("x", c_int), ("y", c_int),
                ("more", c_uint32)]


class POINT(ctypes.Structure):
    _fields_ = [("x", c_int), ("y", c_int)]


def _api():
    u, s, k = ctypes.WinDLL("user32"), ctypes.WinDLL("shell32"), ctypes.WinDLL("kernel32")
    k.GetModuleHandleW.restype, k.GetModuleHandleW.argtypes = c_void_p, [c_wchar_p]
    u.RegisterClassExW.argtypes = [POINTER(WNDCLASS)]
    u.CreateWindowExW.restype = c_void_p
    u.CreateWindowExW.argtypes = [c_uint32, c_wchar_p, c_wchar_p, c_uint32] + [c_int] * 4 + [c_void_p] * 4
    u.DefWindowProcW.restype, u.DefWindowProcW.argtypes = c_ssize_t, [c_void_p, c_uint, c_void_p, c_void_p]
    u.LoadImageW.restype, u.LoadImageW.argtypes = c_void_p, [c_void_p, c_wchar_p, c_uint, c_int, c_int, c_uint]
    u.PostMessageW.argtypes = [c_void_p, c_uint, c_void_p, c_void_p]
    u.GetMessageW.argtypes = [POINTER(MSG), c_void_p, c_uint, c_uint]
    u.TranslateMessage.argtypes = u.DispatchMessageW.argtypes = [POINTER(MSG)]
    u.SetTimer.argtypes, u.KillTimer.argtypes = [c_void_p, c_void_p, c_uint, c_void_p], [c_void_p, c_void_p]
    u.CreatePopupMenu.restype = c_void_p
    u.AppendMenuW.argtypes = [c_void_p, c_uint, c_void_p, c_wchar_p]
    u.TrackPopupMenu.argtypes = [c_void_p, c_uint, c_int, c_int, c_int, c_void_p, c_void_p]
    u.GetCursorPos.argtypes = [POINTER(POINT)]
    for f in (u.DestroyMenu, u.DestroyWindow, u.SetForegroundWindow, u.DestroyIcon):
        f.argtypes = [c_void_p]
    s.Shell_NotifyIconW.argtypes = [c_uint32, POINTER(ICONDATA)]
    return u, s, k


class MiniTray:
    """run() đứng chờ ở luồng gọi nó tới khi finish(); trả lời đưa cho finish. Các hàm khác gọi từ luồng nào cũng được."""

    def __init__(self, name, icon, items):
        self.name, self.icon, self.items = name, icon, items      # items() → [(chữ, việc cần làm), ...]; mục đầu là mở cửa sổ
        self.hwnd = self.answer = self.said = None
        self.added = False
        self.lock = threading.Lock()

    def finish(self, answer):
        with self.lock:
            if self.answer is None:
                self.answer = answer
            if self.hwnd:
                self.u.PostMessageW(self.hwnd, DONE, None, None)

    def tell(self, text):
        self.said = text
        if self.hwnd:
            self.u.PostMessageW(self.hwnd, TELL, None, None)

    def show(self, on):
        if self.hwnd:
            self._icon(0 if on else 2)
            self.added = on

    def _icon(self, what, flags=7):
        """what: 0 thêm, 1 sửa, 2 bỏ"""
        d = ICONDATA(hwnd=self.hwnd, id=1, flags=flags, msg=CLICK, icon=self.image, tip=self.name)
        d.size = ctypes.sizeof(d)
        if flags & 16:
            d.info, d.title, d.kind = self.said[:255], self.name[:63], 1
        return bool(self.s.Shell_NotifyIconW(what, byref(d)))

    def _add(self):
        """Lúc mới đăng nhập, thanh tác vụ có thể chưa sẵn sàng: chưa thêm được thì 2 giây sau thử lại"""
        self.added = self._icon(0) or self._icon(1)
        if self.added:
            self.u.KillTimer(self.hwnd, 1)
        else:
            self.u.SetTimer(self.hwnd, 1, 2000, None)

    def _later(self, fn):
        threading.Thread(target=fn, daemon=True).start()

    def _menu(self):
        items, at, m = self.items(), POINT(), self.u.CreatePopupMenu()
        for i, (text, _) in enumerate(items):
            self.u.AppendMenuW(m, 0, i + 1, text)
        self.u.GetCursorPos(byref(at))
        self.u.SetForegroundWindow(self.hwnd)          # không thì bấm ra ngoài menu không tự đóng
        got = self.u.TrackPopupMenu(m, 0x0102, at.x, at.y, 0, self.hwnd, None)
        self.u.PostMessageW(self.hwnd, 0, None, None)
        self.u.DestroyMenu(m)
        if got:
            self._later(items[got - 1][1])

    def _on(self, hwnd, msg, w, l):                    # noqa: E741
        try:
            if msg == CLICK:
                what = (l or 0) & 0xFFFF
                if what in (LEFT, BALLOON):
                    self._later(self.items()[0][1])
                elif what == RIGHT:
                    self._menu()
                return 0
            if msg == DONE:                            # answer đã có, vòng lặp trong run() sẽ dừng; menu đang mở thì đóng lại
                self.u.EndMenu()
                return 0
            if msg == TELL:
                self._icon(1, 16)
                return 0
            if msg == self.restarted or msg == 0x0113:  # thanh tác vụ vừa mở lại, hoặc tới giờ thử lại (WM_TIMER)
                self._add()
                return 0
        except Exception:                              # noqa: BLE001 — lỗi trong này mà lọt ra thì Windows đóng cả app
            return 0
        return self.u.DefWindowProcW(hwnd, msg, w, l)

    def run(self):
        try:
            return self._run()
        except Exception:                              # noqa: BLE001 — khay hỏng thì mở cửa sổ, đừng để app biến mất
            return self.answer or "open"

    def _run(self):
        self.u, self.s, k = _api()
        u = self.u
        u.SetProcessDPIAware()                         # như pywebview; phải gọi trước khi có cửa sổ đầu tiên
        me = k.GetModuleHandleW(None)
        self.restarted = u.RegisterWindowMessageW("TaskbarCreated")
        self.proc = PROC(self._on)
        c = WNDCLASS(proc=self.proc, inst=me, name=self.name + "Tray")
        c.size = ctypes.sizeof(c)
        u.RegisterClassExW(byref(c))
        self.image = u.LoadImageW(None, self.icon, 1, u.GetSystemMetrics(49), u.GetSystemMetrics(50), 0x10)
        hwnd = u.CreateWindowExW(0, c.name, self.name, 0, 0, 0, 0, 0, None, None, me, None)
        if not hwnd:
            return self.answer or "open"               # không ẩn được thì thà hiện cửa sổ còn hơn mất tăm
        try:
            with self.lock:
                self.hwnd = hwnd
            self._add()
            m = MSG()
            while self.answer is None and u.GetMessageW(byref(m), None, 0, 0) > 0:
                u.TranslateMessage(byref(m))
                u.DispatchMessageW(byref(m))
        finally:
            self._icon(2)
            with self.lock:
                self.hwnd = None
            u.DestroyWindow(hwnd)
            if self.image:
                u.DestroyIcon(self.image)
        return self.answer or "open"
