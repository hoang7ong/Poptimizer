# -*- coding: utf-8 -*-
"""
winapi.py — mọi chỗ đụng tới Windows nằm ở đây.

snapshot() lấy CPU, RAM, độ ưu tiên của mọi tiến trình bằng MỘT lệnh hỏi hệ thống, không mở
tiến trình nào. Chỉ apply()/restore() mới mở tiến trình, với quyền tối thiểu (xem và đổi mức
ưu tiên), không có quyền đọc bộ nhớ. engine.py bảo đảm không gọi chúng cho game và anti-cheat.
"""

import ctypes
import struct
import threading
import uuid
from collections import namedtuple
from ctypes import POINTER, byref, c_int, c_long, c_uint32, c_size_t, c_uint64, c_ushort, c_void_p, c_wchar_p

import hardware

# cpu: đơn vị 100 ns · io: tổng byte đã đọc và ghi
Proc = namedtuple("Proc", "pid create cpu name session base ram threads io parent", defaults=(0, 0, 0))
ROW = struct.Struct("<IIq16xqqqH6xQi4xQQII128xQQ")

IDLE, BELOW, NORMAL, ABOVE, HIGH = 0x40, 0x4000, 0x20, 0x8000, 0x80
QUERY_SET = 0x1000 | 0x0200              # PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SET_INFORMATION
HIGH_PLAN = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
SAVER_PLAN = "a1841308-3541-4fab-bc81-f71556f20b4a"


def parse(buf, base, names=None):
    """Đọc danh sách SYSTEM_PROCESS_INFORMATION (Windows 64-bit). base: địa chỉ của buf.
    names: nhớ tên đã giải mã, vì tên của một tiến trình không bao giờ đổi."""
    out, at, names, keep = [], 0, {} if names is None else names, {}
    while True:
        nxt, threads, ram, create, user, kernel, size, ptr, prio, pid, parent, _, session, rd, wr = ROW.unpack_from(buf, at)
        name = names.get((pid, create))
        if name is None:
            name = bytes(buf[ptr - base:ptr - base + size]).decode("utf-16-le", "replace").lower() if ptr and size else ""
        keep[pid, create] = name
        out.append(Proc(pid, create, user + kernel, name, session, prio, ram, threads, rd + wr, parent))
        if not nxt:
            names.clear()
            names.update(keep)
            return out
        at += nxt


class GUID(ctypes.Structure):
    _fields_ = [("raw", ctypes.c_ubyte * 16)]

    @classmethod
    def of(cls, text):
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)

    def __str__(self):
        return str(uuid.UUID(bytes_le=bytes(self.raw)))


class RECT(ctypes.Structure):
    _fields_ = [("l", c_long), ("t", c_long), ("r", c_long), ("b", c_long)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("size", c_uint32), ("monitor", RECT), ("work", RECT), ("flags", c_uint32)]


class MEMORY(ctypes.Structure):
    _fields_ = [("size", c_uint32), ("load", c_uint32), ("total", c_uint64), ("avail", c_uint64),
                ("rest", c_uint64 * 5)]


class THROTTLE(ctypes.Structure):        # PROCESS_POWER_THROTTLING_STATE
    _fields_ = [("version", c_uint32), ("control", c_uint32), ("state", c_uint32)]


class NAME88(ctypes.Structure):          # SYSTEM_PROCESS_ID_INFORMATION
    _fields_ = [("pid", c_void_p), ("len", c_ushort), ("max", c_ushort), ("buf", c_void_p)]


class PDHVALUE(ctypes.Structure):
    _fields_ = [("status", c_uint32), ("value", ctypes.c_int64)]


class RUNAS(ctypes.Structure):           # SHELLEXECUTEINFOW
    _fields_ = [("size", c_uint32), ("mask", c_uint32), ("hwnd", c_void_p), ("verb", c_wchar_p), ("file", c_wchar_p),
                ("params", c_wchar_p), ("dir", c_wchar_p), ("show", c_int), ("inst", c_void_p), ("ids", c_void_p),
                ("cls", c_wchar_p), ("key", c_void_p), ("hot", c_uint32), ("icon", c_void_p), ("proc", c_void_p)]


class RamCounters:
    """Thành phần RAM lấy từ bộ đếm hiệu năng của Windows: không cần quyền Admin."""
    PATHS = {"modified": ("Modified Page List Bytes",), "free": ("Free & Zero Page List Bytes",),
             "standby": ("Standby Cache Core Bytes", "Standby Cache Normal Priority Bytes", "Standby Cache Reserve Bytes"),
             "paged": ("Pool Paged Bytes",), "nonpaged": ("Pool Nonpaged Bytes",),
             "commit": ("Committed Bytes",), "limit": ("Commit Limit",)}

    def __init__(self):
        d = self.d = ctypes.WinDLL("pdh")
        d.PdhOpenQueryW.argtypes = [c_wchar_p, c_size_t, POINTER(c_void_p)]
        d.PdhAddEnglishCounterW.argtypes = [c_void_p, c_wchar_p, c_size_t, POINTER(c_void_p)]
        d.PdhCollectQueryData.argtypes = [c_void_p]
        d.PdhGetFormattedCounterValue.argtypes = [c_void_p, c_uint32, c_void_p, POINTER(PDHVALUE)]
        self.q, self.c, self.lock = c_void_p(), {}, threading.Lock()
        if d.PdhOpenQueryW(None, 0, byref(self.q)):
            raise OSError("PdhOpenQuery")
        for key, names in self.PATHS.items():
            for n in names:
                c = c_void_p()
                if d.PdhAddEnglishCounterW(self.q, "\\Memory\\" + n, 0, byref(c)) == 0:
                    self.c.setdefault(key, []).append(c)

    def read(self):
        with self.lock:
            self.d.PdhCollectQueryData(self.q)
            out = {}
            for key in self.PATHS:
                out[key] = 0
                for c in self.c.get(key, ()):
                    v = PDHVALUE()
                    if self.d.PdhGetFormattedCounterValue(c, 0x400, None, byref(v)) == 0:
                        out[key] += v.value
            return out


class Win:
    def __init__(self):
        k = self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        u = self.u = ctypes.WinDLL("user32")
        self.nt = ctypes.WinDLL("ntdll")
        self.pw = ctypes.WinDLL("powrprof")
        k.OpenProcess.restype = k.GetCurrentProcess.restype = c_void_p
        k.OpenProcess.argtypes = [c_uint32, c_int, c_uint32]
        k.CloseHandle.argtypes = k.GetPriorityClass.argtypes = [c_void_p]
        k.GetPriorityClass.restype = c_uint32
        k.SetPriorityClass.argtypes = [c_void_p, c_uint32]
        k.GetProcessTimes.argtypes = [c_void_p] + [POINTER(c_uint64)] * 4
        for f in (k.SetProcessInformation, k.GetProcessInformation):
            f.argtypes = [c_void_p, c_int, c_void_p, c_uint32]
        k.LocalFree.argtypes = [c_void_p]
        k.GetProcessAffinityMask.argtypes = [c_void_p, POINTER(c_size_t), POINTER(c_size_t)]
        k.SetProcessAffinityMask.argtypes = [c_void_p, c_size_t]
        k.SetProcessWorkingSetSize.argtypes = [c_void_p, c_size_t, c_size_t]
        k.TerminateProcess.argtypes = [c_void_p, c_uint32]
        k.GetCurrentThread.restype = c_void_p
        k.SetThreadPriority.argtypes = [c_void_p, c_int]
        k.WaitForSingleObject.argtypes = [c_void_p, c_uint32]
        k.GetExitCodeProcess.argtypes = [c_void_p, POINTER(c_uint32)]
        self.names, self.ram_counters = {}, None
        self.nt.NtQuerySystemInformation.argtypes = [c_int, c_void_p, c_uint32, POINTER(c_uint32)]
        self.nt.NtQuerySystemInformation.restype = c_uint32
        u.GetForegroundWindow.restype = u.FindWindowExW.restype = u.MonitorFromWindow.restype = c_void_p
        u.FindWindowExW.argtypes = [c_void_p, c_void_p, c_wchar_p, c_wchar_p]
        u.GetWindowThreadProcessId.argtypes = [c_void_p, POINTER(c_uint32)]
        u.GetWindowRect.argtypes = [c_void_p, POINTER(RECT)]
        u.MonitorFromWindow.argtypes = [c_void_p, c_uint32]
        u.GetMonitorInfoW.argtypes = [c_void_p, POINTER(MONITORINFO)]
        self.pw.PowerGetActiveScheme.argtypes = [c_void_p, POINTER(c_void_p)]
        self.pw.PowerSetActiveScheme.argtypes = [c_void_p, POINTER(GUID)]
        self.buf = ctypes.create_string_buffer(1 << 19)
        k.GetActiveProcessorCount.argtypes = [c_ushort]
        self.cores = k.GetActiveProcessorCount(0xFFFF) or 1
        self.pid = k.GetCurrentProcessId()

    # ---------------------------------------------------------------- xem
    def snapshot(self):
        need = c_uint32()
        while True:
            st = self.nt.NtQuerySystemInformation(5, self.buf, len(self.buf), byref(need))
            if st == 0:
                return parse(memoryview(self.buf).cast("B"), ctypes.addressof(self.buf), self.names)
            if st != 0xC0000004:         # khác "vùng nhớ chưa đủ lớn"
                raise OSError("NtQuerySystemInformation 0x%08X" % st)
            self.buf = ctypes.create_string_buffer(max(need.value, len(self.buf)) + (1 << 17))

    def core_times(self):
        """[(thời gian rảnh, tổng thời gian), ...] của từng nhân"""
        b, need = ctypes.create_string_buffer(48 * 64), c_uint32()
        if self.nt.NtQuerySystemInformation(8, b, len(b), byref(need)) != 0:
            return []
        return [(i, k + u) for i, k, u in (struct.unpack_from("<qqq", b, at) for at in range(0, need.value, 48))]

    def path(self, pid):
        """Đường dẫn file exe, hỏi hệ thống chứ không mở tiến trình."""
        b = ctypes.create_unicode_buffer(1024)
        q = NAME88(pid, 0, 2046, ctypes.addressof(b))
        if self.nt.NtQuerySystemInformation(88, byref(q), ctypes.sizeof(q), None) != 0:
            return ""
        full, dev = b.value, ctypes.create_unicode_buffer(512)
        for c in "CDEFGHIJKLMNOPQRSTUVWXYZAB":
            if self.k.QueryDosDeviceW(c + ":", dev, 512) and full.lower().startswith(dev.value.lower() + "\\"):
                return c + ":" + full[len(dev.value):]
        return ""

    def ram(self):
        if self.ram_counters is None:
            self.ram_counters = RamCounters()
        return self.ram_counters.read()

    def foreground(self):
        """(PID của cửa sổ đang dùng, có đang phủ kín màn hình không)"""
        h = self.u.GetForegroundWindow()
        if not h:
            return 0, False
        core = self.u.FindWindowExW(h, None, "Windows.UI.Core.CoreWindow", None)      # app từ Store
        pid = c_uint32()
        self.u.GetWindowThreadProcessId(core or h, byref(pid))
        r, m = RECT(), MONITORINFO(size=ctypes.sizeof(MONITORINFO))
        full = bool(self.u.GetWindowRect(h, byref(r)) and self.u.GetMonitorInfoW(self.u.MonitorFromWindow(h, 2), byref(m))
                    and r.l <= m.monitor.l and r.t <= m.monitor.t and r.r >= m.monitor.r and r.b >= m.monitor.b)
        return pid.value, full

    def memory(self):
        m = MEMORY(size=ctypes.sizeof(MEMORY))
        self.k.GlobalMemoryStatusEx(byref(m))
        return m.total - m.avail, m.total

    # ---------------------------------------------------------------- đổi mức ưu tiên
    def _open(self, pid, create, rights=QUERY_SET):
        h = self.k.OpenProcess(rights, 0, pid)
        if not h:
            return None
        t = [c_uint64() for _ in range(4)]
        if self.k.GetProcessTimes(h, *map(byref, t)) and t[0].value == create:
            return h
        self.k.CloseHandle(h)            # PID đã được cấp cho tiến trình khác
        return None

    def _eco(self, h, control, state):
        t = THROTTLE(1, control, state)
        return bool(self.k.SetProcessInformation(h, 4, byref(t), ctypes.sizeof(t)))

    def _mask(self, h):
        a, b = c_size_t(), c_size_t()
        return a.value if self.k.GetProcessAffinityMask(h, byref(a), byref(b)) else 0

    def apply(self, pid, create, cls, eco, mask=None):
        """cls, mask = None: để nguyên. Trả [mức cũ, eco cũ, eco cũ, nhân cũ] để sau trả lại, None nếu không được phép."""
        h = self._open(pid, create)
        if not h:
            return None
        try:
            old, t, cores = self.k.GetPriorityClass(h), THROTTLE(1, 0, 0), self._mask(h)
            self.k.GetProcessInformation(h, 4, byref(t), ctypes.sizeof(t))
            if not old or (cls and not self.k.SetPriorityClass(h, cls)):
                return None
            if mask and not (cores and self.k.SetProcessAffinityMask(h, mask)):
                if cls:
                    self.k.SetPriorityClass(h, old)
                return None
            if eco:
                self._eco(h, 1, 1)
            return [old, t.control, t.state, cores]
        finally:
            self.k.CloseHandle(h)

    def restore(self, pid, create, was, cls, eco, mask=None):
        """Trả lại như cũ. Chỗ nào người dùng đã tự đổi thì để yên."""
        h = self._open(pid, create)
        if not h:
            return
        try:
            if cls and self.k.GetPriorityClass(h) == cls:
                self.k.SetPriorityClass(h, was[0])
            if mask and self._mask(h) == mask:
                self.k.SetProcessAffinityMask(h, was[3])
            if eco:
                self._eco(h, was[1], was[2])
        finally:
            self.k.CloseHandle(h)

    def trim(self, pid, create):
        """Bảo Windows thu lại phần RAM app đang không dùng tới."""
        h = self._open(pid, create, 0x1000 | 0x0100)         # QUERY_LIMITED | SET_QUOTA
        if not h:
            return False
        try:
            return bool(self.k.SetProcessWorkingSetSize(h, c_size_t(-1).value, c_size_t(-1).value))
        finally:
            self.k.CloseHandle(h)

    def kill(self, pid, create):
        h = self._open(pid, create, 0x1000 | 0x0001)         # QUERY_LIMITED | TERMINATE
        if not h:
            return False
        try:
            return bool(self.k.TerminateProcess(h, 1))
        finally:
            self.k.CloseHandle(h)

    def awake(self, on):
        """Không cho máy và màn hình ngủ. Có tác dụng tới khi luồng gọi hàm này kết thúc."""
        self.k.SetThreadExecutionState(c_uint32(0x80000003 if on else 0x80000000))

    def thread_as_normal_app(self):
        """Luồng đo độ mượt phải xếp hàng như một app bình thường, dù app này được ưu tiên hơn."""
        self.k.SetThreadPriority(self.k.GetCurrentThread(), -2)

    # ---------------------------------------------------------------- dọn RAM cả máy (cần Admin)
    CLEAR = {"modified": 3, "standby": 4}

    def clear_list(self, what):
        """Chạy trong tiến trình quyền Admin. Không mở tiến trình nào."""
        old = ctypes.c_ubyte()
        self.nt.RtlAdjustPrivilege(13, 1, 0, byref(old))      # SeProfileSingleProcessPrivilege
        cmd = c_int(self.CLEAR[what])
        self.nt.NtSetSystemInformation.restype = c_uint32
        return self.nt.NtSetSystemInformation(80, byref(cmd), 4) == 0

    def run_as_admin(self, exe, params, ms=60000):
        """→ mã thoát, hoặc None nếu người dùng bấm No. ms: chờ tối đa, 0xFFFFFFFF là tới khi xong"""
        s = RUNAS(verb="runas", file=exe, params=params, show=0, mask=0x140)      # NOCLOSEPROCESS | NOASYNC
        s.size = ctypes.sizeof(s)
        sh = ctypes.WinDLL("shell32")
        sh.ShellExecuteExW.argtypes = [POINTER(RUNAS)]
        if not sh.ShellExecuteExW(byref(s)) or not s.proc:
            return None
        try:
            self.k.WaitForSingleObject(s.proc, ms)
            code = c_uint32()
            self.k.GetExitCodeProcess(s.proc, byref(code))
            return code.value
        finally:
            self.k.CloseHandle(s.proc)

    def raise_self(self):
        """Lúc máy đang nghẽn thì chính app này phải kịp chạy để gỡ."""
        self.k.SetPriorityClass(self.k.GetCurrentProcess(), ABOVE)

    # ---------------------------------------------------------------- nói chuyện với bản phụ quyền Admin
    def event(self, name, create):
        fn = self.k.CreateEventW if create else self.k.OpenEventW
        fn.restype = c_void_p
        fn.argtypes = [c_void_p, c_int, c_int, c_wchar_p] if create else [c_uint32, c_int, c_wchar_p]
        return fn(None, 1, 0, "Local\\" + name) if create else fn(0x100002, 0, "Local\\" + name)

    def signal(self, h):
        self.k.SetEvent.argtypes = [c_void_p]
        self.k.SetEvent(h)

    def wait(self, h, ms):
        return self.k.WaitForSingleObject(h, ms) == 0

    def clear(self, h):
        self.k.ResetEvent.argtypes = [c_void_p]
        self.k.ResetEvent(h)

    def process(self, pid):
        """Để biết một tiến trình còn chạy không: wait() trả True khi nó đã tắt"""
        return self.k.OpenProcess(0x100000, 0, pid)

    # ---------------------------------------------------------------- quyền đọc số khung hình (nhóm Performance Log Users)
    def _accounts(self):
        a, n = ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("netapi32")
        a.ConvertStringSidToSidW.argtypes = [c_wchar_p, POINTER(c_void_p)]
        a.ConvertSidToStringSidW.argtypes = [c_void_p, POINTER(c_void_p)]
        a.LookupAccountSidW.argtypes = [c_wchar_p, c_void_p, c_wchar_p, POINTER(c_uint32), c_wchar_p, POINTER(c_uint32), POINTER(c_int)]
        a.EqualSid.argtypes = [c_void_p, c_void_p]
        a.OpenProcessToken.argtypes = [c_void_p, c_uint32, POINTER(c_void_p)]
        a.GetTokenInformation.argtypes = [c_void_p, c_int, c_void_p, c_uint32, POINTER(c_uint32)]
        n.NetLocalGroupAddMembers.argtypes = [c_wchar_p, c_wchar_p, c_uint32, c_void_p, c_uint32]
        n.NetLocalGroupGetMembers.argtypes = [c_wchar_p, c_wchar_p, c_uint32, POINTER(c_void_p), c_uint32, POINTER(c_uint32),
                                              POINTER(c_uint32), c_void_p]
        n.NetApiBufferFree.argtypes = [c_void_p]
        return a, n

    def my_sid(self):
        a, _ = self._accounts()
        token, need, text = c_void_p(), c_uint32(), c_void_p()
        if not a.OpenProcessToken(self.k.GetCurrentProcess(), 8, byref(token)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            buf = ctypes.create_string_buffer(256)
            if not a.GetTokenInformation(token, 1, buf, 256, byref(need)) \
                    or not a.ConvertSidToStringSidW(c_void_p.from_buffer(buf), byref(text)):
                raise ctypes.WinError(ctypes.get_last_error())
            sid = ctypes.wstring_at(text.value)
            self.k.LocalFree(text)
            return sid
        finally:
            self.k.CloseHandle(token)

    def fps_group(self, sid, add=False):
        """→ 0 tài khoản đã ở trong nhóm · -1 chưa có · số khác: mã lỗi Windows. add: thêm vào, cần Admin"""
        a, n = self._accounts()
        group, user = c_void_p(), c_void_p()
        if not a.ConvertStringSidToSidW("S-1-5-32-559", byref(group)) or not a.ConvertStringSidToSidW(sid, byref(user)):
            return ctypes.get_last_error() or 1
        try:
            name, domain, use = ctypes.create_unicode_buffer(256), ctypes.create_unicode_buffer(256), c_int()
            if not a.LookupAccountSidW(None, group, name, byref(c_uint32(256)), domain, byref(c_uint32(256)), byref(use)):
                return ctypes.get_last_error() or 1      # tên nhóm khác nhau tuỳ ngôn ngữ Windows nên phải hỏi
            if add:
                code = n.NetLocalGroupAddMembers(None, name.value, 0, byref(user), 1)
                if code not in (0, 1378):                # 1378: đã ở trong nhóm từ trước
                    return code
            ptr, got, total = c_void_p(), c_uint32(), c_uint32()
            code = n.NetLocalGroupGetMembers(None, name.value, 0, byref(ptr), 0xFFFFFFFF, byref(got), byref(total), None)
            if code:
                return code
            try:
                members = ctypes.cast(ptr, POINTER(c_void_p))
                return 0 if any(a.EqualSid(members[i], user) for i in range(got.value)) else -1
            finally:
                n.NetApiBufferFree(ptr)
        finally:
            self.k.LocalFree(group)
            self.k.LocalFree(user)

    # ---------------------------------------------------------------- chế độ nguồn
    def on_battery(self):
        return hardware.on_battery()

    def get_plan(self):
        p = c_void_p()
        if self.pw.PowerGetActiveScheme(None, byref(p)) != 0 or not p.value:
            return None
        text = str(GUID.from_address(p.value))
        self.k.LocalFree(p)
        return text

    def set_plan(self, text):
        return self.pw.PowerSetActiveScheme(None, byref(GUID.of(text))) == 0
