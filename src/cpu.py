# -*- coding: utf-8 -*-
"""
cpu.py — giữ CPU ở mức điện hoặc mức xung người dùng chọn.

Chỉ dùng thiết lập nguồn của Windows, không driver, nên không nâng được quá giới hạn của máy.
"perf" bảo Windows tăng xung sớm và không cho nhân nào nghỉ. Các mức còn lại thì hạ: Windows tự đo số watt của CPU (Energy Meter), app hạ trần xung trong chế độ nguồn đang dùng cho tới khi
số watt về đúng mức. Vì phải đo rồi mới chỉnh, công suất có thể vượt trong vài giây đầu.
Giá trị cũ của chế độ nguồn ghi ở nguon-cu.json, nên app bị tắt ngang thì lần mở sau vẫn trả lại được.
"""

import ctypes
import json
import os
import re
import threading
import time
from ctypes import POINTER, byref, c_uint32, c_void_p

from winapi import GUID, SAVER_PLAN

IDS = ("stock", "cool", "eco", "perf", "custom")
# watt, mhz: mức của "custom", 0 là không giới hạn
DEFAULT = {"id": "stock", "watt": 45, "mhz": 0}
RANGE = {"watt": (5, 250), "mhz": (400, 9000)}
WATTS = 10, 125                                                      # thanh kéo; kéo hết là không giới hạn
GROUP = "54533251-82be-4824-96c1-47b60b740d00"
# Số 1 ở cuối tên: nhóm nhân mạnh của CPU có hai loại nhân. Windows cũ không có thì bỏ qua.
SETTINGS = {"freq": "75b0ae3f-bce0-45a7-8c89-c9611c25e100", "freq1": "75b0ae3f-bce0-45a7-8c89-c9611c25e101",
            "state": "bc5038f7-23e0-4960-96da-33abaf5935ec", "state1": "bc5038f7-23e0-4960-96da-33abaf5935ed",
            "boost": "be337238-0d82-4146-a960-4f3749d470c7",
            "lean": "36687f9e-e3a5-4dbf-b1dc-15eb381c6863", "lean1": "36687f9e-e3a5-4dbf-b1dc-15eb381c6864",
            "park": "0cc5b647-c1df-4637-891a-dec35c318583", "park1": "0cc5b647-c1df-4637-891a-dec35c318584"}
# "perf": boost mạnh · ưu tiên tốc độ hơn tiết kiệm (0 đến 100, 0 là nhanh nhất) · % số nhân luôn thức
FAST = {"boost": 2, "lean": 0, "lean1": 0, "park": 100, "park1": 100}


def hungry(name):
    return bool(re.search(r"\d{3,5}(K|KF|KS|X|XT|X3D|WX)\b", name))


def clean(cfg):
    out = dict(DEFAULT)
    if type(cfg) is dict:
        if cfg.get("id") in IDS:
            out["id"] = cfg["id"]
        for k, (lo, hi) in RANGE.items():
            if type(cfg.get(k)) is int and (cfg[k] == 0 or lo <= cfg[k] <= hi):
                out[k] = cfg[k]
    return out


class Plans:
    """Các con số trong một chế độ nguồn của Windows"""

    def __init__(self):
        p = self.p = ctypes.WinDLL("powrprof")
        for n in ("AC", "DC"):
            getattr(p, "PowerRead%sValueIndex" % n).argtypes = [c_void_p] + [POINTER(GUID)] * 3 + [POINTER(c_uint32)]
            getattr(p, "PowerWrite%sValueIndex" % n).argtypes = [c_void_p] + [POINTER(GUID)] * 3 + [c_uint32]

    def _call(self, verb, side, plan, key, value):
        return getattr(self.p, "Power%s%sValueIndex" % (verb, side))(None, byref(GUID.of(plan)), byref(GUID.of(GROUP)),
                                                                    byref(GUID.of(SETTINGS[key])), value)

    def read(self, plan, side, key):
        v = c_uint32()
        return None if self._call("Read", side, plan, key, byref(v)) else v.value

    def write(self, plan, side, key, value):
        """→ mã lỗi Windows, 0 là được"""
        return self._call("Write", side, plan, key, value)


class Meter:
    """Xung và công suất, đọc từ bộ đếm của Windows"""

    def __init__(self):
        from overlay import Counters
        self.c = Counters({"perf": r"\Processor Information(_Total)\% Processor Performance", "energy": r"\Energy Meter(*)\Power"})
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            self.base = winreg.QueryValueEx(k, "~MHz")[0]

    def read(self):
        """→ (MHz, watt); số nào máy không đo được thì None"""
        got = self.c.read()
        perf = got.get("perf", {}).get("_Total")
        watt = sum(v for n, v in got.get("energy", {}).items() if n.upper().endswith("_PKG")) / 1000
        return self.base * perf / 100 if perf else None, watt if watt > 0 else None


class Limiter:
    EVERY, RISE_EVERY = 2.0, 6.0         # nhịp đo; nới trần thì thưa hơn, vì mỗi lần đổi Windows phải nạp lại chế độ nguồn

    def __init__(self, win, folder, log, lock=None, plans=None, meter=None, clock=time.monotonic):
        self.win, self.log, self.clock = win, log, clock
        self.journal = os.path.join(folder, "nguon-cu.json")
        self.lock = lock or threading.RLock()                        # chung khoá với Engine: hai bên cùng đổi chế độ nguồn
        self._plans, self._meter = plans, meter
        self.old = {}                    # chế độ nguồn → {"AC": {mục: giá trị cũ}, "DC": {...}}
        self.cfg = dict(DEFAULT)
        self.laptop = self.split = False     # split: xem hardware.py, Windows cần cho nửa số nhân nghỉ khi chơi game
        self.hungry = True               # CPU máy bàn loại ăn điện (Intel K, AMD X); loại thường khoảng 65 W nên "cool" phải thấp hơn
        self.already = False             # chế độ nguồn vốn đã nhanh sẵn, "perf" không đổi được gì
        self.cap = self.known = None     # trần xung đang đặt (None: không); trần gần nhất đã giữ được đúng công suất
        self.put, self.rose, self.wait = None, -1e9, self.RISE_EVERY
        self.now, self.at, self.seen = (None, None), -1e9, 0
        self.metered = False
        self.error = 0                   # mã lỗi Windows khi không ghi được
        self.thread, self.stop_flag = None, threading.Event()
        self.turn = threading.RLock()    # đổi cấu hình lần lượt

    # ---------------------------------------------------------------- đo
    @property
    def meter(self):
        if self._meter is None:
            self._meter = Meter()
            time.sleep(1)                # bộ đếm cần hai lần đọc cách nhau mới ra số
        return self._meter

    def measure(self):
        with self.lock:
            m = self.meter
            if self.clock() - self.at >= 0.9:
                self.now, self.at = m.read(), self.clock()
                self.seen = max(self.seen, self.now[0] or 0)
                self.metered = self.metered or self.now[1] is not None
            return self.now

    @property
    def base(self):
        return self.meter.base

    @property
    def top(self):
        """Xung cao nhất trên thanh kéo. Windows không cho biết xung boost nên ước lượng theo xung gốc."""
        rate = 1.8 if self.base < 3000 else 1.5 if self.base < 3800 else 1.25
        return int(-(-max(self.seen, self.base * rate) // 100) * 100)

    @property
    def floor(self):
        return max(800, int(self.base * 0.35) // 50 * 50)

    # ---------------------------------------------------------------- cấu hình
    def presets(self):
        cool, eco = (25, 15) if self.laptop else (65 if self.hungry else 45, 35)
        if self.metered:
            return {"stock": (0, 0), "cool": (cool, 0), "eco": (eco, 0)}
        # máy không đo được công suất: giữ theo xung, "cool" là tắt boost
        return {"stock": (0, 0), "cool": (0, int(self.base) // 50 * 50), "eco": (0, max(self.floor, int(self.base * 0.7) // 50 * 50))}

    @property
    def busy(self):
        """Có gì phải giữ không"""
        return self.cfg["id"] == "perf" or self.goal() != (0, 0)

    def goal(self):
        """→ (watt, MHz) phải giữ bằng chế độ nguồn, 0 là không giới hạn"""
        if self.cfg["id"] in ("stock", "perf"):
            return 0, 0
        return (self.cfg["watt"], self.cfg["mhz"]) if self.cfg["id"] == "custom" else self.presets()[self.cfg["id"]]

    def set(self, cfg):
        with self.turn:
            with self.lock:
                self.cfg = clean(cfg)
                self.cap = self.known = None
                self.error, self.rose, self.wait = 0, -1e9, self.RISE_EVERY
            if not self.busy:
                self.stop()
            elif self.thread is None:
                self.stop_flag.clear()
                self.thread = threading.Thread(target=self._run, daemon=True)
                self.thread.start()
            else:
                self.tick()

    def _run(self):
        while not self.stop_flag.is_set():
            try:
                self.tick()
            except Exception as e:                                   # noqa: BLE001 — hỏng một nhịp thì nhịp sau thử lại
                self.log.warning("Giới hạn CPU lỗi: %r", e)
            self.stop_flag.wait(self.EVERY)

    def stop(self, restore=True):
        self.stop_flag.set()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(5)
        self.thread = None
        if restore:
            self.restore()

    def leave(self):
        """App sắp tắt hẳn mà giữ tối ưu: không còn ai đo, nên chốt trần xung đã giữ được đúng công suất"""
        self.stop(restore=False)
        with self.lock:
            cap = self.cap or self.known
            if self.cfg["id"] == "perf" or self.busy and cap:
                self._apply(cap)             # Engine có thể vừa đổi chế độ nguồn: chế độ mới cũng phải có trần

    # ---------------------------------------------------------------- chỉnh
    def next_cap(self, mhz, watt):
        """Trần xung cho nhịp tới, None là không cần trần"""
        want, limit = self.goal()
        top = limit or self.top
        if not want or watt is None or mhz is None:
            return limit or None
        f = min(self.cap or top, top)
        if watt > want * 1.03:
            f = min(f, mhz) * max(0.7, (want / watt) ** 0.5)
            self.known = max(self.floor, f)
            if self.clock() - self.rose <= 2.5 * self.EVERY:         # vừa nới đã vượt: lần sau chờ lâu hơn, khỏi nhảy lên nhảy xuống
                self.wait = min(300.0, self.wait * 3)
        elif watt < want * 0.9 and mhz >= f * 0.92 and self.clock() - self.rose >= (self.wait if watt > want / 2 else self.RISE_EVERY):
            f *= min(1.12, (want / max(watt, 1)) ** 0.35)
            self.rose = self.clock()
        f = int(max(self.floor, min(top, f))) // 50 * 50
        return f if f < self.top else None

    def tick(self):
        self.meter                       # lần đầu mất một giây, đừng giữ khoá trong lúc đó
        with self.lock:
            if not self.busy:
                return
            self.cap = None if self.cfg["id"] == "perf" else self.next_cap(*self.measure())
            self._apply(self.cap)

    def _apply(self, cap):
        plan = self.win.get_plan()
        # đang ở chế độ Tiết kiệm pin (người dùng chọn, hoặc Engine lúc máy rảnh) thì để máy được nghỉ
        fast = {k: v for k, v in FAST.items() if self.cfg["id"] == "perf" and plan != SAVER_PLAN and not (self.split and k.startswith("park"))}
        if not plan or (plan, cap, len(fast)) == self.put:
            return
        if self._plans is None:
            self._plans = Plans()
        for other in [x for x in self.old if x != plan]:             # vừa chuyển chế độ nguồn: trả chế độ cũ về nguyên
            self._give_back(other)
        if plan not in self.old:
            self.old[plan] = {side: {k: v for k in SETTINGS for v in [self._plans.read(plan, side, k)] if v is not None}
                              for side in ("AC", "DC")}
            self._save()
        failed, self.error = self.error, 0
        self.already = bool(fast) and all(self.old[plan]["AC"].get(k, v) == v for k, v in fast.items())
        for side, was in self.old[plan].items():
            for key, v in was.items():
                new = v
                if cap and key.startswith("freq"):
                    new = min(v, cap) if v else cap
                elif key in FAST:
                    new = fast.get(key, v) if side == "AC" else v        # chạy pin thì không ép
                elif cap and cap <= self.base:                       # CPU không nghe theo "freq" thì vẫn nghe theo "state"
                    new = min(v, max(5, round(100 * cap / self.base)))
                self.error = self._plans.write(plan, side, key, new) or self.error
        self.win.set_plan(plan)                                      # nạp lại thì số mới mới có tác dụng
        if self.error and self.error != failed:
            self.log.warning("Windows không cho đổi chế độ nguồn, mã lỗi %s", self.error)
        self.put = None if self.error else (plan, cap, len(fast))    # bị từ chối thì nhịp sau thử lại

    # ---------------------------------------------------------------- trả lại
    def _give_back(self, plan):
        codes = {self._plans.write(plan, side, key, v) for side, was in self.old[plan].items() for key, v in was.items()}
        if codes <= {0, 2}:              # 2: chế độ nguồn này đã bị xoá. Lỗi khác thì giữ số gốc lại để lần sau trả tiếp
            del self.old[plan]
        else:
            self.log.warning("Chưa trả lại được chế độ nguồn, mã lỗi %s", sorted(codes))
        self._save()

    def restore(self):
        with self.lock:
            if self.old:
                self._plans = self._plans or Plans()
                for plan in list(self.old):
                    self._give_back(plan)
                now = self.win.get_plan()
                if now:
                    self.win.set_plan(now)
            self.cap = self.put = None

    def recover(self):
        """Lần trước bị tắt ngang, hoặc thoát mà giữ tối ưu: trả các số cũ trước, rồi mới áp lại cấu hình đã chọn"""
        try:
            with open(self.journal, encoding="utf-8") as f:
                d = json.load(f)
            self.old = {str(GUID.of(p)): {s: {k: int(v) for k, v in d[p][s].items() if k in SETTINGS} for s in ("AC", "DC")} for p in d}
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError, AttributeError, KeyError) as e:
            self.log.warning("nguon-cu.json hỏng: %r", e)
            return
        self.restore()

    def _save(self):
        try:
            with open(self.journal + ".tmp", "w", encoding="utf-8") as f:
                json.dump(self.old, f)
            os.replace(self.journal + ".tmp", self.journal)
        except OSError as e:
            self.log.warning("Không ghi được nguon-cu.json: %s", e)

    # ---------------------------------------------------------------- cho giao diện
    def _fast(self):
        if self.cfg["id"] != "perf":
            return ""
        return "battery" if self.win.on_battery() else "saver" if self.win.get_plan() == SAVER_PLAN else "already" if self.already else "on"

    def status(self, load):
        self.meter
        with self.lock:
            mhz, watt = self.measure()
            want, _ = self.goal()
            stuck = bool(want and watt and self.cap and self.cap <= self.floor and watt > want * 1.1)
            return {"cfg": self.cfg, "load": round(load * 100), "mhz": mhz and round(mhz), "watt": watt and round(watt, 1), "cap": self.cap,
                    "base": round(self.base), "floor": self.floor, "top": self.top, "watts": WATTS, "metered": self.metered,
                    "presets": self.presets(), "why": "denied" if self.error else "stuck" if stuck else "", "fast": self._fast()}


def trial(win, folder, log):
    """Cho bước tự kiểm tra, lúc CPU đang bận hết: đặt trần 60% xung gốc xem có xuống không, rồi trả lại. → chuỗi kết quả"""
    x = Limiter(win, folder, log)
    plan, p = win.get_plan(), Plans()
    was = {k: p.read(plan, "AC", k) for k in SETTINGS}
    before = x.measure()
    x.cfg = {"id": "custom", "watt": 0, "mhz": int(x.base * 0.6) // 50 * 50}
    x.tick()
    try:
        wrote = p.read(plan, "AC", "freq") == x.cfg["mhz"]
        time.sleep(3)
        after = x.measure()
        x.restore()
        x.cfg = dict(DEFAULT, id="perf")
        x.tick()
        fast = {k: p.read(plan, "AC", k) for k in FAST if was[k] is not None}
    finally:
        x.restore()
    same = was == {k: p.read(plan, "AC", k) for k in SETTINGS}
    show = lambda m: "/".join("-" if v is None else "%.0f" % v for v in m)      # noqa: E731
    return "cpu-nhanh=%s(%s) cpu-ghi=%s cpu-tra-lai=%s cpu-MHz/W=%s->%s" % (
        "ok" if fast and all(v == FAST[k] for k, v in fast.items()) else "LOI %s" % fast, ",".join("%s:%s" % (k, was[k]) for k in FAST),
        "ok" if wrote and not x.error else "LOI(%s)" % x.error, "ok" if same else "SAI", show(before), show(after))
