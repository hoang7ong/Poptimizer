# -*- coding: utf-8 -*-
"""
gpu.py — xem và chỉnh card NVIDIA qua NVML, thư viện chính thức nằm sẵn trong driver NVIDIA.

Không cài driver riêng. Xem thì không cần Admin; chỉnh thì cần, nên việc chỉnh chạy ở một bản phụ (guard).
Bản phụ tự trả lại như cũ nếu sau TRY_S giây không có ai bấm Giữ: màn hình đơ hay đen cũng tự về được.
Khởi động lại máy là mọi chỉnh sửa mất hết.
"""

import ctypes
import os
from ctypes import byref, c_int, c_uint, c_void_p

CORE, MEM = 0, 2                         # loại xung theo NVML
CAP = {CORE: (-200, 200), MEM: (-500, 1500)}      # hẹp hơn mức driver cho phép, để khó lỡ tay
TRY_S = 20


class GpuError(Exception):
    """code: mã lỗi NVML. 3 không hỗ trợ · 4 thiếu quyền · 13 driver quá cũ"""

    def __init__(self, code):
        super().__init__("NVML %d" % code)
        self.code = code


class OFFSET(ctypes.Structure):          # nvmlClockOffset_v1_t
    _fields_ = [("version", c_uint), ("type", c_int), ("pstate", c_int), ("now", c_int), ("min", c_int), ("max", c_int)]


class LOAD(ctypes.Structure):
    _fields_ = [("gpu", c_uint), ("mem", c_uint)]


def _library():
    return ctypes.CDLL(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvml.dll"))


class Gpu:
    def __init__(self):
        self.d = _library()              # không có card NVIDIA: OSError
        self.dev = c_void_p()
        self._do("nvmlInit_v2")
        self._do("nvmlDeviceGetHandleByIndex_v2", c_uint(0), byref(self.dev))
        name = ctypes.create_string_buffer(96)
        self._do("nvmlDeviceGetName", self.dev, name, c_uint(96))
        self.name = name.value.decode("utf-8", "replace")

    def _do(self, name, *args):
        fn = getattr(self.d, name, None)
        code = 13 if fn is None else fn(*args)
        if code:
            raise GpuError(code)

    def _num(self, name, *args):
        v = c_uint()
        self._do(name, self.dev, *args, byref(v))
        return v.value

    def _offset(self, clock, value=None):
        o = OFFSET(ctypes.sizeof(OFFSET) | 1 << 24, clock, 0, value or 0)
        self._do("nvmlDeviceGetClockOffsets" if value is None else "nvmlDeviceSetClockOffsets", self.dev, byref(o))
        return o

    # ---------------------------------------------------------------- xem
    def live(self):
        def get(fn):
            try:
                return fn()
            except GpuError:
                return None
        load = LOAD()
        return {"temp": get(lambda: self._num("nvmlDeviceGetTemperature", c_int(0))),
                "core": get(lambda: self._num("nvmlDeviceGetClockInfo", c_int(CORE))),
                "mem": get(lambda: self._num("nvmlDeviceGetClockInfo", c_int(MEM))),
                "watt": get(lambda: round(self._num("nvmlDeviceGetPowerUsage") / 1000)),
                "fan": get(lambda: self._num("nvmlDeviceGetFanSpeed")),
                "load": get(lambda: (self._do("nvmlDeviceGetUtilizationRates", self.dev, byref(load)), load.gpu)[1])}

    def limits(self):
        """{"core"|"mem": [đang đặt, thấp nhất, cao nhất] MHz, "power": [đang đặt, thấp, cao, gốc] W}, None: card không cho chỉnh"""
        out = {}
        for key, clock in (("core", CORE), ("mem", MEM)):
            try:
                o = self._offset(clock)
                low, high = max(o.min, CAP[clock][0]), min(o.max, CAP[clock][1])
                out[key] = [o.now, low, high] if low < high else None
            except GpuError as e:
                out[key] = None
                out.setdefault("why", e.code)
        try:
            low, high = c_uint(), c_uint()
            self._do("nvmlDeviceGetPowerManagementLimitConstraints", self.dev, byref(low), byref(high))
            now, stock = self._num("nvmlDeviceGetPowerManagementLimit"), self._num("nvmlDeviceGetPowerManagementDefaultLimit")
            out["power"] = [round(x / 1000) for x in (now, low.value, high.value, stock)] if low.value < high.value else None
        except GpuError:
            out["power"] = None
        return out

    # ---------------------------------------------------------------- chỉnh (cần Admin)
    def put(self, want):
        """want: {"core", "mem", "power"}. Số nào ra ngoài giới hạn thì ép về giới hạn; None thì bỏ qua."""
        lim = self.limits()
        for key, clock in (("core", CORE), ("mem", MEM)):
            if lim[key] and want.get(key) is not None:
                self._offset(clock, max(lim[key][1], min(lim[key][2], want[key])))
        if lim["power"] and want.get("power") is not None:
            watt = max(lim["power"][1], min(lim["power"][2], want["power"]))
            self._do("nvmlDeviceSetPowerManagementLimit", self.dev, c_uint(watt * 1000))


def guard(gpu, want, tell, answer, tries=TRY_S * 5):
    """Chạy trong bản phụ quyền Admin: chỉnh, báo đã xong, chờ người dùng.
    answer(): đợi 0,2 giây rồi trả "keep", "undo" hoặc None. → 0 giữ · 2 card không nhận · 3 đã trả lại như cũ"""
    lim = gpu.limits()
    was = {k: lim[k][0] for k in ("core", "mem", "power") if lim[k]}
    try:
        gpu.put(want)
    except GpuError:
        gpu.put(was)
        return 2
    try:
        tell()
        for _ in range(tries):
            got = answer()
            if got == "keep":
                was = None
                return 0
            if got == "undo":
                break
        return 3
    finally:
        if was is not None:
            gpu.put(was)
