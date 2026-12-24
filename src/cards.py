# -*- coding: utf-8 -*-
"""
cards.py — nói chuyện với card đồ hoạ qua thư viện nằm sẵn trong driver của hãng, không cài driver riêng:
NVIDIA: NVML (nvml.dll) · AMD: ADL Overdrive 8 (atiadlxx.dll, RX 5000 trở lên) · Intel: IGCL (ControlLib.dll, Arc rời)

Mỗi hãng một lớp, cùng một bộ hàm: temp, hot, too_hot, live, limits, put, reopen.
limits() → {"core", "mem": [đang đặt, thấp nhất, cao nhất] MHz so với mặc định, "power": [đang đặt, thấp, cao, gốc],
"unit": "W" hoặc "%"}; mục nào là None thì card không cho chỉnh. Không đọc được nhiệt độ thì không cho chỉnh gì.
"""

import ctypes
import glob
import os
from ctypes import POINTER, byref, c_bool, c_double, c_int, c_uint, c_uint8, c_uint16, c_uint32, c_uint64, c_void_p

KEYS = ("core", "mem", "power")
SYSTEM32 = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")


class GpuError(Exception):
    """code: 3 không hỗ trợ · 4 thiếu quyền · 13 driver quá cũ · số khác: mã lỗi của thư viện"""

    def __init__(self, code):
        super().__init__("GPU %d" % code)
        self.code = code


def clamp(want, lim):
    return {k: max(lim[k][1], min(lim[k][2], int(want[k]))) for k in KEYS if lim[k] and want.get(k) is not None}


def _try(fn):
    try:
        return fn()
    except GpuError:
        return None


class Card:
    HOT = 87                             # nhiệt độ mà guard sẽ trả card về mặc định
    volatile = False                     # chắc chắn mất khi khởi động lại máy thì mới cho giữ sau khi app tắt
    MORE = 0                             # "perf" được tăng điện tới mấy lần mức gốc, 0 là không tăng
    BOOST = {"balanced": (45, 0), "perf": (90, 0)}       # cấu hình sẵn: (xung nhân, xung bộ nhớ)

    def _do(self, name, *args):
        fn = getattr(self.d, name, None)
        if fn is None:
            raise GpuError(13)
        fn.restype = c_int
        code = fn(*args)
        if code:
            raise GpuError(code)

    def hot(self):
        return self.HOT

    def too_hot(self):
        return self.temp() >= self.hot()

    def quiet(self, power):
        """Mức điện của cấu hình Yên tĩnh"""
        return max(power[1], int(power[3] * 0.75) // 5 * 5)

    def reopen(self):
        """Driver vừa khởi động lại thì kết nối cũ hỏng hẳn, phải mở lại. → có mở được không"""
        try:
            self._close()
        except GpuError:
            pass
        try:
            self._open()
            return True
        except GpuError:
            return False

    def _state(self, out, slow=False, capped=False):
        if slow or (out["temp"] or 0) >= self.hot():
            return "hot"
        if out["temp"] is None and out["load"] is None:
            return None                  # không đọc được gì thì đừng nói là bình thường
        if out["load"] is not None and out["load"] < 10:
            return "idle"
        return "power" if capped else "ok"


# ================================================================ NVIDIA
CORE, MEM = 0, 2


class OFFSET(ctypes.Structure):          # nvmlClockOffset_v1_t
    _fields_ = [("version", c_uint), ("type", c_int), ("pstate", c_int), ("now", c_int), ("min", c_int), ("max", c_int)]


class LOAD(ctypes.Structure):
    _fields_ = [("gpu", c_uint), ("mem", c_uint)]


class VRAM(ctypes.Structure):
    _fields_ = [("total", c_uint64), ("free", c_uint64), ("used", c_uint64)]


def _nvml():
    return ctypes.CDLL(os.path.join(SYSTEM32, "nvml.dll"))


class Nvidia(Card):
    vendor, volatile = "nvidia", True
    CAP = {CORE: (-150, 150), MEM: (-500, 1000)}      # hẹp hơn nhiều so với mức driver cho phép
    POWER = 0.60, 1.10                   # so với mức điện gốc
    MORE = 1.08
    BOOST = {"balanced": (45, 200), "perf": (90, 500)}

    def __init__(self):
        self.d = _nvml()
        self._open()
        name = ctypes.create_string_buffer(96)
        self._do("nvmlDeviceGetName", self.dev, name, c_uint(96))
        self.name = name.value.decode("utf-8", "replace")

    def _open(self):
        self.dev = c_void_p()
        self._do("nvmlInit_v2")
        self._do("nvmlDeviceGetHandleByIndex_v2", c_uint(0), byref(self.dev))

    def _close(self):
        self._do("nvmlShutdown")

    def _num(self, name, *args, kind=c_uint):
        v = kind()
        self._do(name, self.dev, *args, byref(v))
        return v.value

    def _offset(self, clock, value=None):
        o = OFFSET(ctypes.sizeof(OFFSET) | 1 << 24, clock, 0, value or 0)
        self._do("nvmlDeviceGetClockOffsets" if value is None else "nvmlDeviceSetClockOffsets", self.dev, byref(o))
        return o

    def temp(self):
        return self._num("nvmlDeviceGetTemperature", c_int(0))

    def hot(self):
        top = _try(lambda: self._num("nvmlDeviceGetTemperatureThreshold", c_int(3))) or 0      # từ đây card tự giảm xung
        return min(top - 3, self.HOT) if top >= 70 else self.HOT

    def live(self):
        load, ram = LOAD(), VRAM()
        slow = _try(lambda: self._num("nvmlDeviceGetCurrentClocksThrottleReasons", kind=c_uint64)) or 0
        out = {"temp": _try(self.temp),
               "core": _try(lambda: self._num("nvmlDeviceGetClockInfo", c_int(CORE))),
               "watt": _try(lambda: round(self._num("nvmlDeviceGetPowerUsage") / 1000)),
               "fan": _try(lambda: self._num("nvmlDeviceGetFanSpeed")),
               "load": _try(lambda: (self._do("nvmlDeviceGetUtilizationRates", self.dev, byref(load)), load.gpu)[1]),
               "vram": _try(lambda: (self._do("nvmlDeviceGetMemoryInfo", self.dev, byref(ram)), [ram.used, ram.total])[1])}
        out["state"] = self._state(out, slow & 0x60, slow & 0x4)
        return out

    def limits(self):
        out = {"unit": "W", "why": None}
        for key, clock in (("core", CORE), ("mem", MEM)):
            try:
                o = self._offset(clock)
                low, high = max(o.min, self.CAP[clock][0]), min(o.max, self.CAP[clock][1])
                out[key] = [o.now, low, high] if low < high else None
            except GpuError as e:
                out[key] = None
                out["why"] = out["why"] or e.code
        try:
            low, high = c_uint(), c_uint()
            self._do("nvmlDeviceGetPowerManagementLimitConstraints", self.dev, byref(low), byref(high))
            now, stock = (self._num("nvmlDeviceGetPowerManagement" + x) for x in ("Limit", "DefaultLimit"))
            low, high = max(low.value, int(stock * self.POWER[0])), min(high.value, int(stock * self.POWER[1]))
            out["power"] = [round(now / 1000), -(-low // 1000), high // 1000, round(stock / 1000)] if low < high else None
        except GpuError:
            out["power"] = None
        return out

    def put(self, want):
        """Cần Admin. Số nào ra ngoài giới hạn thì ép về giới hạn; None thì bỏ qua."""
        want = clamp(want, self.limits())
        for key, clock in (("core", CORE), ("mem", MEM)):
            if key in want:
                self._offset(clock, want[key])
        if "power" in want:
            self._do("nvmlDeviceSetPowerManagementLimit", self.dev, c_uint(want["power"] * 1000))


# ================================================================ AMD
class ADAPTER(ctypes.Structure):         # AdapterInfo
    _fields_ = [("size", c_int), ("index", c_int), ("udid", ctypes.c_char * 256), ("bus", c_int), ("dev", c_int), ("fn", c_int),
                ("vendor", c_int), ("name", ctypes.c_char * 256), ("display", ctypes.c_char * 256), ("present", c_int),
                ("exist", c_int), ("path", ctypes.c_char * 256), ("path2", ctypes.c_char * 256), ("pnp", ctypes.c_char * 256),
                ("os", c_int)]


class RANGE(ctypes.Structure):           # ADLOD8SingleInitSetting
    _fields_ = [("id", c_int), ("min", c_int), ("max", c_int), ("stock", c_int)]


class CHANGE(ctypes.Structure):          # ADLOD8SingleSetSetting
    _fields_ = [("value", c_int), ("requested", c_int), ("reset", c_int)]


ROOM = 128                               # driver chỉ dùng count mục đầu; bảng rộng hơn để driver mới không ghi tràn


class CHANGES(ctypes.Structure):         # ADLOD8SetSetting
    _fields_ = [("count", c_int), ("table", CHANGE * ROOM)]


class VALUES(ctypes.Structure):          # ADLOD8CurrentSetting
    _fields_ = [("count", c_int), ("table", c_int * ROOM)]


class SENSOR(ctypes.Structure):
    _fields_ = [("ok", c_int), ("value", c_int)]


class SENSORS(ctypes.Structure):         # ADLPMLogDataOutput
    _fields_ = [("size", c_int), ("s", SENSOR * 256)]


def _adl():
    return ctypes.CDLL(os.path.join(SYSTEM32, "atiadlxx.dll"))


def _crt():
    return ctypes.CDLL("msvcrt") if os.name == "nt" else ctypes.CDLL(None)


class Amd(Card):
    vendor = "amd"
    IDS = {"core": 0, "mem": 8, "power": 9}              # OD8_GFXCLK_FMAX, OD8_UCLK_FMAX, OD8_POWER_PERCENTAGE
    CAP = {"core": (-300, 150), "mem": (-100, 100), "power": (-40, 10)}      # so với mặc định; điện tính bằng %
    BOOST = {"balanced": (45, 20), "perf": (90, 50)}
    HOTSPOT = 105

    def __init__(self):
        self.d, self.crt = _adl(), _crt()
        self.crt.malloc.argtypes, self.crt.malloc.restype = [ctypes.c_size_t], c_void_p
        self.crt.free.argtypes = [c_void_p]
        self.alloc = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(c_void_p, c_int)(lambda n: self.crt.malloc(n))
        self._open()

    def _open(self):
        self.ctx = c_void_p()
        self._do("ADL2_Main_Control_Create", self.alloc, c_int(1), byref(self.ctx))
        n = c_int()
        self._do("ADL2_Adapter_NumberOfAdapters_Get", self.ctx, byref(n))
        found, self.all = [], []
        if 0 < n.value <= 250:
            table = (ADAPTER * n.value)()
            self._do("ADL2_Adapter_AdapterInfo_Get", self.ctx, table, c_int(ctypes.sizeof(table)))
            for a in table:
                if a.vendor in (1002, 0x1002) and a.present:
                    self.i = c_int(a.index)
                    self.all.append((a.index, a.name.decode("mbcs" if os.name == "nt" else "utf-8", "replace")))
                    found.append((_try(self._ranges) is not None, -len(found), a.index, a.name.decode("mbcs" if os.name == "nt" else "utf-8", "replace")))
        if not found:
            raise GpuError(3)
        _, _, index, self.name = max(found)              # ưu tiên card chỉnh được, ví dụ card rời thay vì card tích hợp
        self.i = c_int(index)

    def _close(self):
        self._do("ADL2_Main_Control_Destroy", self.ctx)

    def _ranges(self):
        """→ (số mục, {mã: RANGE})"""
        ok, on, ver = c_int(), c_int(), c_int()
        self._do("ADL2_Overdrive_Caps", self.ctx, self.i, byref(ok), byref(on), byref(ver))
        if not ok.value or ver.value != 8:
            raise GpuError(3)
        caps, n, ptr = c_int(), c_int(ROOM), POINTER(RANGE)()
        self._do("ADL2_Overdrive8_Init_SettingX2_Get", self.ctx, self.i, byref(caps), byref(n), byref(ptr))
        try:
            if not ptr or not 9 < n.value <= ROOM:
                raise GpuError(3)
            # mục nào card không hỗ trợ thì thấp nhất = cao nhất
            return n.value, {k: RANGE(ptr[k].id, ptr[k].min, ptr[k].max, ptr[k].stock) for k in self.IDS.values()}
        finally:
            self.crt.free(ctypes.cast(ptr, c_void_p))

    def _current(self):
        n, ptr = c_int(ROOM), POINTER(c_int)()
        self._do("ADL2_Overdrive8_Current_SettingX2_Get", self.ctx, self.i, byref(n), byref(ptr))
        try:
            if not ptr or not 9 < n.value <= ROOM:
                raise GpuError(3)
            return [ptr[k] for k in range(n.value)]
        finally:
            self.crt.free(ctypes.cast(ptr, c_void_p))

    def _sensors(self):
        s = SENSORS()
        s.size = ctypes.sizeof(s)
        self._do("ADL2_New_QueryPMLogData_Get", self.ctx, self.i, byref(s))
        return lambda *ids: next((s.s[k].value for k in ids if s.s[k].ok), None)

    def temp(self):
        t = self._sensors()(8, 27)                       # nhiệt độ chung, không có thì điểm nóng nhất
        if t is None or not 0 < t < 150:
            raise GpuError(3)
        return t

    def too_hot(self):
        return self.temp() >= self.hot() or (self._sensors()(27) or 0) >= self.HOTSPOT

    def live(self):
        get, used = _try(self._sensors) or (lambda *ids: None), c_int()
        out = {"temp": get(8, 27), "core": get(1), "watt": get(73, 23), "fan": get(15), "load": get(19),
               "vram": _try(lambda: (self._do("ADL2_Adapter_DedicatedVRAMUsage_Get", self.ctx, self.i, byref(used)), [used.value << 20, 0])[1])}
        out["state"] = self._state(out, (get(27) or 0) >= self.HOTSPOT)
        return out

    def limits(self):
        out = {"unit": "%", "why": None, "core": None, "mem": None, "power": None}
        try:
            self.temp()
            _, ranges = self._ranges()
            now = self._current()
        except GpuError as e:
            out["why"] = e.code
            return out
        for key, k in self.IDS.items():
            r = ranges[k]
            low, high = max(r.min - r.stock, self.CAP[key][0]), min(r.max - r.stock, self.CAP[key][1])
            if r.min < r.max and low <= 0 <= high and low < high:
                out[key] = [now[k] - r.stock, low, high] + ([0] if key == "power" else [])
        return out

    def quiet(self, power):
        return max(power[1], -25)

    def put(self, want):
        want, (n, ranges) = clamp(want, self.limits()), self._ranges()
        s, back = CHANGES(count=n), VALUES(count=n)
        for key, v in want.items():
            k = self.IDS[key]
            s.table[k] = CHANGE(ranges[k].stock + v, 1, 0)
        if want:
            self._do("ADL2_Overdrive8_Setting_Set", self.ctx, self.i, byref(s), byref(back))


class ADLTEMP(ctypes.Structure):         # ADLTemperature
    _fields_ = [("size", c_int), ("value", c_int)]


class CpuHeat(Amd):
    """Nhiệt độ CPU mà driver đồ hoạ AMD có sẵn trong máy tự báo. Không có đồ hoạ AMD thì lỗi OSError hoặc GpuError."""

    def __init__(self, cpu):
        super().__init__()
        name = cpu.upper()
        # Các chip này có CPU và GPU chung một miếng silicon; bản HX, AI Max và bản không ghi Radeon thì hai phần tách rời
        self.one_die = "RADEON" in name and "HX" not in name and "MAX" not in name

    def read(self):
        """→ [°C, "cpu" hoặc "gpu"], None nếu không có. "gpu": số đo của phần đồ hoạ trên cùng con chip"""
        def good(t):
            return t is not None and 5 < t < 115
        for index, name in self.all:
            self.i, name = c_int(index), name.strip()
            get = _try(self._sensors) or (lambda *ids: None)
            if good(get(32)):
                return [get(32), "cpu"]
            if self.one_die and (name.endswith("Graphics") or name.endswith("M") and "RX" not in name):      # RX ...M là card rời
                for t in (get(8), _try(self._odn), _try(self._od5)):
                    if good(t):
                        return [round(t), "gpu"]
        return None

    def _odn(self):                      # driver cũ
        v = c_int()
        self._do("ADL2_OverdriveN_Temperature_Get", self.ctx, self.i, c_int(1), byref(v))
        return v.value / 1000

    def _od5(self):
        t = ADLTEMP(ctypes.sizeof(ADLTEMP), 0)
        self._do("ADL2_Overdrive5_Temperature_Get", self.ctx, self.i, c_int(0), byref(t))
        return t.value / 1000


# ================================================================ Intel
class START(ctypes.Structure):           # ctl_init_args_t
    _fields_ = [("size", c_uint32), ("version", c_uint8), ("app", c_uint32), ("flags", c_uint32), ("supported", c_uint32),
                ("uid1", c_uint32), ("uid2", c_uint16), ("uid3", c_uint16), ("uid4", c_uint8 * 8)]


class DEVICE(ctypes.Structure):          # ctl_device_adapter_properties_t
    _fields_ = [("size", c_uint32), ("version", c_uint8), ("id", c_void_p), ("id_size", c_uint32), ("type", c_uint32),
                ("functions", c_uint32), ("driver", c_uint64), ("firmware", c_uint64 * 3), ("vendor", c_uint32), ("device", c_uint32),
                ("rev", c_uint32), ("eus", c_uint32), ("subslices", c_uint32), ("slices", c_uint32), ("name", ctypes.c_char * 100),
                ("flags", c_uint32), ("mhz", c_uint32), ("subsys", c_uint16), ("subvendor", c_uint16), ("bdf", c_uint8 * 3),
                ("cores", c_uint32), ("rest", ctypes.c_char * 108), ("spare", c_uint8 * 512)]


class KNOB(ctypes.Structure):            # ctl_oc_control_info_t
    _fields_ = [("ok", c_bool), ("relative", c_bool), ("has_ref", c_bool), ("units", c_int), ("min", c_double), ("max", c_double),
                ("step", c_double), ("stock", c_double), ("ref", c_double)]


class TUNING(ctypes.Structure):          # ctl_oc_properties_t, bản 0
    _fields_ = [("size", c_uint32), ("version", c_uint8), ("ok", c_bool), ("core", KNOB), ("volt", KNOB), ("mem", KNOB),
                ("memvolt", KNOB), ("power", KNOB), ("temp", KNOB), ("spare", c_uint8 * 512)]


class CLOCK(ctypes.Structure):           # ctl_freq_state_t
    _fields_ = [("size", c_uint32), ("version", c_uint8), ("volt", c_double), ("request", c_double), ("tdp", c_double),
                ("efficient", c_double), ("actual", c_double), ("slow", c_uint32), ("spare", c_uint8 * 64)]


def _new(cls):
    """Bảng trống, khai đúng kích thước trong igcl_api.h (tròn 8 byte); phần spare chỉ để driver mới không ghi tràn"""
    return cls(size=-(-cls.spare.offset // 8) * 8)


def _igcl():
    for path in [os.path.join(SYSTEM32, "ControlLib.dll")] + sorted(
            glob.glob(os.path.join(SYSTEM32, "DriverStore", "FileRepository", "*", "IntelControlLib.dll")), key=os.path.getmtime, reverse=True):
        try:
            return ctypes.CDLL(path)
        except OSError:
            pass
    raise OSError("IGCL")


class Intel(Card):
    vendor = "intel"
    CAP = -150, 150
    POWER = 0.60, 1.10
    MHZ, WATT, MILLIWATT, PERCENT = 0, 4, 10, 11         # ctl_units_t

    def __init__(self):
        self.d = _igcl()
        self._open()

    def _open(self):
        self.api = c_void_p()
        a = START(size=ctypes.sizeof(START), app=1 << 16 | 1)
        self._do("ctlInit", byref(a), byref(self.api))
        found = []
        for h in self._list("ctlEnumerateDevices", self.api):
            self.dev = h
            p = _new(DEVICE)
            luid = ctypes.create_string_buffer(8)
            p.id, p.id_size = ctypes.addressof(luid), 8
            name = "Intel GPU"
            if _try(lambda: (self._do("ctlGetDeviceProperties", h, byref(p)), 1)[1]):
                if p.vendor not in (0, 0x8086):
                    continue
                name = p.name.decode("utf-8", "replace") or name
            t = _try(self._tuning)
            found.append((bool(t and t.ok), -len(found), h.value, name))
        if not found:
            raise GpuError(3)
        _, _, h, self.name = max(found)
        self.dev = c_void_p(h)

    def _close(self):
        self._do("ctlClose", self.api)

    def _list(self, fn, of):
        n = c_uint32()
        self._do(fn, of, byref(n), None)
        if not 0 < n.value <= 64:
            return []
        got = (c_void_p * n.value)()
        self._do(fn, of, byref(n), got)
        return [c_void_p(x) for x in got[:n.value] if x]

    def _tuning(self):
        t = _new(TUNING)
        self._do("ctlOverclockGetProperties", self.dev, byref(t))
        return t

    def temp(self):
        for h in self._list("ctlEnumTemperatureSensors", self.dev):
            v = c_double()
            self._do("ctlTemperatureGetState", h, byref(v))
            if 0 < v.value < 150:
                return round(v.value)
        raise GpuError(3)

    def live(self):
        def clock():
            c = _new(CLOCK)
            self._do("ctlFrequencyGetState", self._list("ctlEnumFrequencyDomains", self.dev)[0], byref(c))
            return round(c.actual) if c.actual > 0 else None
        try:
            mhz = clock()
        except (GpuError, IndexError):
            mhz = None
        out = {"temp": _try(self.temp), "core": mhz, "watt": None, "fan": None, "load": None, "vram": None}
        out["state"] = self._state(out)
        return out

    def _names(self, base, units):
        """Card đời mới dùng hàm V2, và chỉ V2 mới hiểu mức điện tính bằng %"""
        return (base + "V2",) if units == self.PERCENT else (base, base + "V2")

    def _get(self, base, units):
        for i, name in enumerate(names := self._names(base + "Get", units)):
            v = c_double()
            try:
                self._do(name, self.dev, byref(v))
                return v.value
            except GpuError:
                if i == len(names) - 1:
                    raise

    def _set(self, base, units, value):
        for i, name in enumerate(names := self._names(base + "Set", units)):
            try:
                self._do(name, self.dev, c_double(value))
                return
            except GpuError:
                if i == len(names) - 1:
                    raise

    def _scale(self, units):
        return {self.WATT: 1, self.MILLIWATT: 1000, self.PERCENT: 1}.get(units)

    def limits(self):
        out = {"unit": "W", "why": None, "core": None, "mem": None, "power": None}
        try:
            self.temp()
            t = self._tuning()
            if not t.ok:
                raise GpuError(3)
        except GpuError as e:
            out["why"] = e.code
            return out
        if t.core.ok and t.core.units == self.MHZ:
            low, high = max(int(t.core.min), self.CAP[0]), min(int(t.core.max), self.CAP[1])
            now = _try(lambda: self._get("ctlOverclockGpuFrequencyOffset", t.core.units))
            if now is not None and low <= 0 <= high and low < high:
                out["core"] = [round(now), low, high]
        scale = self._scale(t.power.units)
        if t.power.ok and scale and t.power.stock > 0:
            stock = t.power.stock / scale
            low, high = max(t.power.min / scale, stock * self.POWER[0]), min(t.power.max / scale, stock * self.POWER[1])
            now = _try(lambda: self._get("ctlOverclockPowerLimit", t.power.units))
            if now is not None and low < high:
                out["power"] = [round(now / scale), int(-(-low // 1)), int(high), round(stock)]
                out["unit"] = "%" if t.power.units == self.PERCENT else "W"
        return out

    def put(self, want):
        want, t = clamp(want, self.limits()), self._tuning()
        if not want:
            return
        self._do("ctlOverclockWaiverSet", self.dev)      # Intel bắt buộc; giao diện đã nói rõ rủi ro trước nút Áp dụng
        if "core" in want:
            self._set("ctlOverclockGpuFrequencyOffset", t.core.units, want["core"])
        if "power" in want:
            self._set("ctlOverclockPowerLimit", t.power.units, want["power"] * self._scale(t.power.units))


# ================================================================
CARDS = {"nvidia": Nvidia, "amd": Amd, "intel": Intel}


def open_card(vendor=None):
    """→ card chỉnh được; không có thì card đầu tiên đọc được. Không có card nào: OSError"""
    first = None
    for cls in [CARDS[vendor]] if vendor else CARDS.values():
        try:
            card = cls()
            lim = card.limits()
        except (OSError, GpuError):
            continue
        if any(lim[k] for k in KEYS) or lim["why"] == 13:
            return card
        first = first or card
    if first is None:
        raise OSError("GPU")
    return first
