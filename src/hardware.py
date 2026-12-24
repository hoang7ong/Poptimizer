# -*- coding: utf-8 -*-
"""
hardware.py — quét linh kiện một lần lúc mở app. Chỉ đọc, không cần quyền Admin, không cài driver.
Phần nào máy không cho đọc thì bỏ trống phần đó.
"""

import ctypes
import struct
from ctypes import byref, c_int, c_uint32, c_void_p, c_wchar_p

RAM_TYPES = {0x18: "DDR3", 0x1A: "DDR4", 0x1E: "LPDDR4", 0x22: "DDR5", 0x23: "LPDDR5"}


def parse_ram(raw):
    """Bảng SMBIOS → [{size, type, rated, speed}], mỗi thanh RAM một mục. Tốc độ tính bằng MT/s, 0 là không rõ."""
    out, at = [], 8
    end = min(len(raw), 8 + struct.unpack_from("<I", raw, 4)[0])
    while at + 4 <= end:
        kind, size = raw[at], raw[at + 1]
        if size < 4:
            break
        if kind == 17 and size >= 0x17:
            mb = struct.unpack_from("<H", raw, at + 0x0C)[0]
            if mb == 0x7FFF and size >= 0x20:
                mb = struct.unpack_from("<I", raw, at + 0x1C)[0] & 0x7FFFFFFF
            elif mb & 0x8000:
                mb = (mb & 0x7FFF) >> 10
            if mb and mb != 0xFFFF:
                rated = struct.unpack_from("<H", raw, at + 0x15)[0]
                speed = struct.unpack_from("<H", raw, at + 0x20)[0] if size >= 0x22 else 0
                out.append({"size": mb << 20, "type": RAM_TYPES.get(raw[at + 0x12], ""),
                            "rated": rated % 0xFFFF, "speed": speed % 0xFFFF or rated % 0xFFFF})
        nul = raw.find(b"\0\0", at + size)           # sau phần cố định là các chuỗi chữ, hết bằng hai số 0
        if nul < 0:
            break
        at = nul + 2
    return out


def parse_topology(raw):
    """GetLogicalProcessorInformationEx → (số nhân thật của từng loại [mạnh, ..., yếu], cỡ các vùng cache L3)"""
    kinds, l3, at = {}, [], 0
    while at + 16 <= len(raw):
        rel, size = struct.unpack_from("<II", raw, at)
        if size < 8:
            break
        if rel == 0:
            kinds[raw[at + 9]] = kinds.get(raw[at + 9], 0) + 1
        elif rel == 2 and raw[at + 8] == 3:
            l3.append(struct.unpack_from("<I", raw, at + 12)[0])
        at += size
    return [kinds[k] for k in sorted(kinds, reverse=True)], l3


def tips(hw):
    """Những chỗ phần cứng chưa chạy hết sức mà người dùng tự bật được."""
    out = []
    slow = [s for s in hw["ram"] if s["speed"] and s["rated"] - s["speed"] >= 100]
    if slow:
        out.append(["t_ram", slow[0]["speed"], slow[0]["rated"]])
    if len(hw["ram"]) == 1 and not hw["laptop"]:
        out.append(["t_stick"])
    for s in hw["screens"]:
        if s["max"] - s["hz"] >= 10:
            out.append(["t_hz", s["hz"], s["max"]])
            break
    return out


# ---------------------------------------------------------------- đọc từ Windows
class DISPLAY(ctypes.Structure):
    _fields_ = [("size", c_uint32), ("name", ctypes.c_wchar * 32), ("text", ctypes.c_wchar * 128),
                ("flags", c_uint32), ("id", ctypes.c_wchar * 128), ("key", ctypes.c_wchar * 128)]


class POWER(ctypes.Structure):
    _fields_ = [("ac", ctypes.c_ubyte), ("battery", ctypes.c_ubyte), ("percent", ctypes.c_ubyte),
                ("saver", ctypes.c_ubyte), ("left", c_uint32), ("full", c_uint32)]


def _reg(path, *names):
    import winreg
    out = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
        for n in names:
            try:
                out.append(winreg.QueryValueEx(k, n)[0])
            except OSError:
                out.append("")
    return out


def _cpu(k):
    name = _reg(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "ProcessorNameString")[0]
    raw = b""
    for rel in (0, 2):
        need = c_uint32()
        k.GetLogicalProcessorInformationEx(rel, None, byref(need))
        buf = ctypes.create_string_buffer(need.value)
        if k.GetLogicalProcessorInformationEx(rel, buf, byref(need)):
            raw += buf.raw[:need.value]
    kinds, l3 = parse_topology(raw)
    return {"name": " ".join(name.split()), "kinds": kinds, "threads": k.GetActiveProcessorCount(0xFFFF),
            # Ryzen X3D: High performance không nhanh hơn; loại hai cụm nhân (7950X3D...) còn xếp game sai cụm
            "split": "X3D" in name.upper() or len(l3) > 1 and max(l3) >= 2 * min(l3)}


def _ram(k):
    k.GetSystemFirmwareTable.argtypes = [c_uint32, c_uint32, c_void_p, c_uint32]
    need = k.GetSystemFirmwareTable(0x52534D42, 0, None, 0)
    buf = ctypes.create_string_buffer(need)
    return parse_ram(buf.raw[:k.GetSystemFirmwareTable(0x52534D42, 0, buf, need)])


def _gpus_screens(u):
    u.EnumDisplayDevicesW.argtypes = [c_wchar_p, c_uint32, c_void_p, c_uint32]
    u.EnumDisplaySettingsW.argtypes = [c_wchar_p, c_uint32, c_void_p]
    gpus, screens, i = {}, [], 0
    while True:
        d = DISPLAY(size=ctypes.sizeof(DISPLAY))
        if not u.EnumDisplayDevicesW(None, i, byref(d), 0):
            break
        i += 1
        if d.text not in gpus:
            vram, driver = "", ""
            try:
                vram, driver = _reg(d.key.split("\\", 3)[3], "HardwareInformation.qwMemorySize", "DriverVersion")
            except (OSError, IndexError):
                pass
            gpus[d.text] = {"name": d.text, "vram": vram if type(vram) is int else 0, "driver": str(driver)}
        if d.flags & 1:
            mode = ctypes.create_string_buffer(220)

            def ask(n):
                struct.pack_into("<HH", mode, 68, 220, 0)
                return struct.unpack_from("<IIII", mode, 172) if u.EnumDisplaySettingsW(d.name, n, mode) else None
            now = ask(0xFFFFFFFF)
            if now:
                best, n = now[3], 0
                while True:
                    m = ask(n)
                    if m is None:
                        break
                    if m[:2] == now[:2]:
                        best = max(best, m[3])
                    n += 1
                screens.append({"w": now[0], "h": now[1], "hz": now[3], "max": best})
    real = [g for g in gpus.values() if g["vram"]]
    return sorted(real, key=lambda g: -g["vram"]) or list(gpus.values()), screens


def _disks(k):
    k.CreateFileW.restype = c_void_p
    k.CreateFileW.argtypes = [c_wchar_p, c_uint32, c_uint32, c_void_p, c_uint32, c_uint32, c_void_p]
    k.DeviceIoControl.argtypes = [c_void_p, c_uint32, c_void_p, c_uint32, c_void_p, c_uint32, c_void_p, c_void_p]
    k.CloseHandle.argtypes = [c_void_p]
    out = []
    for i in range(16):
        h = k.CreateFileW("\\\\.\\PhysicalDrive%d" % i, 0, 3, None, 3, 0, None)      # 0: không xin quyền đọc hay ghi
        if h in (None, c_void_p(-1).value):
            continue
        try:
            def ask(code, prop=None):
                q = struct.pack("<III", prop, 0, 0) if prop is not None else None
                b, got = ctypes.create_string_buffer(1024), c_uint32()
                ok = k.DeviceIoControl(h, code, q, len(q) if q else 0, b, 1024, byref(got), None)
                return b.raw if ok else None
            d, seek, geo = ask(0x2D1400, 0), ask(0x2D1400, 7), ask(0x700A0)
            if not d:
                continue
            bus, at = struct.unpack_from("<I", d, 28)[0], struct.unpack_from("<I", d, 16)[0]
            if bus == 7:                             # USB cắm ngoài
                continue
            name = d[at:d.index(b"\0", at)].decode("ascii", "replace").strip() if 0 < at < 1000 else ""
            kind = "NVMe SSD" if bus == 17 else "HDD" if seek and seek[8] else "SSD"
            out.append({"name": name, "kind": kind, "size": struct.unpack_from("<q", geo, 24)[0] if geo else 0})
        finally:
            k.CloseHandle(h)
    return out


def _system():
    board = _reg(r"HARDWARE\DESCRIPTION\System\BIOS", "BaseBoardManufacturer", "BaseBoardProduct", "BIOSVersion")
    ver, build = _reg(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "DisplayVersion", "CurrentBuild")
    return {"board": " ".join(x for x in board[:2] if x), "bios": board[2],
            "os": "Windows %s %s" % ("11" if int(build or 0) >= 22000 else "10", ver)}


def on_battery():
    p = POWER()
    ctypes.windll.kernel32.GetSystemPowerStatus(byref(p))
    return p.ac == 0


def scan(log):
    k, u = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("user32")
    hw = {"cpu": {"name": "", "kinds": [], "threads": 0, "split": False}, "ram": [], "gpus": [], "screens": [],
          "disks": [], "board": "", "bios": "", "os": "", "laptop": False}

    def part(fn):
        try:
            hw.update(fn())
        except Exception as e:                       # noqa: BLE001 — thiếu một phần thì vẫn hiện các phần khác
            log.warning("Không đọc được một phần phần cứng: %r", e)

    def power():
        p = POWER()
        k.GetSystemPowerStatus(byref(p))
        return {"laptop": p.battery not in (128, 255)}
    part(lambda: {"cpu": _cpu(k)})
    part(lambda: {"ram": _ram(k)})
    part(lambda: dict(zip(("gpus", "screens"), _gpus_screens(u))))
    part(lambda: {"disks": _disks(k)})
    part(_system)
    part(power)
    hw["tips"] = tips(hw)
    return hw
