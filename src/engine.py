# -*- coding: utf-8 -*-
"""
engine.py — quyết định app nào phải nhường CPU.

Mỗi giây: đo CPU từng app. Khi máy bận và có app NỀN ăn nhiều CPU thì hạ ưu tiên của nó một nấc;
hết bận, hoặc bạn mở app đó lên, thì trả lại đúng như cũ. Mọi thay đổi được ghi ra file ngay,
nên app này có bị tắt ngang thì lần mở sau vẫn trả lại được.

KHÔNG BAO GIỜ mở tiến trình của Windows, anti-cheat và game. App từng chạy toàn màn hình thì chế độ
tự động cũng không đụng tới.
"""

import json
import os
import threading
import time
from collections import deque

from winapi import ABOVE, BELOW, HIGH_PLAN, IDLE, NORMAL, SAVER_PLAN

# Thành phần Windows và anti-cheat: không bao giờ đụng
SYSTEM = set("""
system registry idle csrss.exe smss.exe wininit.exe winlogon.exe services.exe lsass.exe lsaiso.exe svchost.exe
dwm.exe explorer.exe sihost.exe ctfmon.exe fontdrvhost.exe audiodg.exe taskmgr.exe taskhostw.exe conhost.exe
runtimebroker.exe dllhost.exe applicationframehost.exe textinputhost.exe startmenuexperiencehost.exe
searchhost.exe shellexperiencehost.exe shellhost.exe lockapp.exe securityhealthsystray.exe msmpeng.exe wudfhost.exe
vgc.exe vgtray.exe vgm.exe faceitclient.exe faceit.exe faceitservice.exe faceitac.exe easyanticheat.exe
easyanticheat_eos.exe beservice.exe bedaisy.exe
""".split()) | {"", "memory compression", "secure system"}

# Game biết sẵn. Game khác: tự nhận khi chạy toàn màn hình, hoặc chọn "Game" trong danh sách
GAMES = set("""
cs2.exe csgo.exe valorant.exe valorant-win64-shipping.exe riotclientservices.exe leagueclient.exe leagueclientux.exe
dota2.exe r5apex.exe r5apex_dx12.exe fortniteclient-win64-shipping.exe tslgame.exe overwatch.exe gta5.exe
rainbowsix.exe cod.exe eldenring.exe bg3.exe bg3_dx11.exe helldivers2.exe trove.exe
""".split()) | {"league of legends.exe", "marvel-win64-shipping.exe"}
# App đi kèm game, hay chạy nền cả ngày: không bao giờ đụng như game, nhưng đang mở không có nghĩa là đang chơi
CLIENTS = {"riotclientservices.exe", "leagueclient.exe", "leagueclientux.exe"}

# Hạ mấy app này là hỏng buổi stream hoặc rè tiếng: mặc định để yên, vẫn đổi được
KEEP = {"obs64.exe", "obs32.exe", "audiolink.exe", "discord.exe", "streamlabs obs.exe", "voicemeeter.exe",
        "voicemeeterpro.exe", "voicemeeter8.exe", "wavelink.exe", "nvcontainer.exe"}
# Trình mở game: Windows cho app con thừa hưởng mức ưu tiên thấp, nên hạ mấy app này là game mở từ đó chậm theo
KEEP |= {"steam.exe", "steamwebhelper.exe", "epicgameslauncher.exe", "battle.net.exe", "eadesktop.exe", "ealauncher.exe",
         "upc.exe", "ubisoftconnect.exe", "galaxyclient.exe", "rockstarlauncher.exe", "launcher.exe", "xboxpcapp.exe",
         "xboxapp.exe", "garena.exe", "vnggames.exe", "minecraftlauncher.exe", "playnite.desktopapp.exe",
         "playnite.fullscreenapp.exe", "wegame.exe", "faceit launcher.exe"}

# auto: tự chuyển giữa work và game · idle: treo máy, mọi app nền tiết kiệm điện · off: không đụng gì
MODES = ("auto", "work", "game", "idle", "off")
KINDS = ("auto", "keep", "idle", "low", "high", "game")
LEVEL = {"idle": (IDLE, True), "low": (BELOW, True), "high": (ABOVE, False)}      # (mức ưu tiên, tiết kiệm điện)
KEPT = 600                               # số giây giữ lại cho biểu đồ


class Engine(threading.Thread):
    TICK, TICK_HIDDEN = 1.0, 2.0         # cửa sổ ẩn thì đo thưa đi một nửa
    # (máy bận từ, app ăn từ bao nhiêu nhân): lúc thường và lúc chơi game
    NORMAL_AT, GAME_AT = (0.60, 0.80), (0.35, 0.40)
    HOT_S, COOL_S, HOLD_S = 2.0, 5.0, 8.0
    GAME_TRIM_AT = 0.70                  # vào chế độ game mà RAM đầy hơn mức này thì thu bớt của app nền
    TRIM_AT, TRIM_EVERY_S, TRIM_MIN = 0.85, 300.0, 100 << 20

    def __init__(self, win, folder, cfg, log, me=()):
        super().__init__(daemon=True)
        self.win, self.cfg, self.log = win, cfg, log           # cfg: xem DEFAULTS trong Poptimizer.pyw
        self.journal = os.path.join(folder, "dang-doi.json")
        self.me = {n.lower() for n in me}
        self.lock = threading.RLock()
        self.stop_flag = threading.Event()
        self.prev, self.pids, self.t = {}, {}, None
        self.hot, self.cool, self.tamed = {}, {}, {}
        self.held = {}                   # pid → [create, như cũ, mức mới, eco, nhân, tên, tự động?]
        self.denied = set()              # tiến trình Windows không cho đổi (chạy quyền Admin)
        self.full = set()                # app từng phủ kín màn hình: coi như game, không đụng
        self.plan = self.plan_to = None  # chế độ nguồn trước khi app đổi, và chế độ app đã đổi sang
        self.plan_failed = set()
        self.split_cache = False         # xem hardware.py, "split"
        self.saved = ""
        self.usage, self.total, self.playing, self.helped = {}, 0.0, "", 0
        self.session = None
        self.error = ""
        self.mine, self.front, self.last = [], "", ""                # last: app dùng gần nhất, không kể app này và Windows
        self.hist, self.seq = deque(maxlen=KEPT), 0                  # (CPU, RAM, độ mượt, có đang hạ app nào)
        self.core_prev, self.cores = [], []
        self.lag = deque([0.0] * 5, maxlen=5)
        self.events = deque(maxlen=300)                              # [giờ, mã, app, số lần]
        self.is_awake, self.trimmed_at = False, -1e9
        self.asked_at, self.ticks = -1e9, 0      # lần cuối giao diện hỏi số liệu; số lần đã đo
        self.hidden, self.cost = None, None      # mốc bắt đầu chạy ngầm; % CPU cả máy mà app dùng khi chạy ngầm

    # ---------------------------------------------------------------- quy tắc
    def kind(self, name):
        if name in SYSTEM or name in self.me:
            return "system"
        if name in GAMES:                # game biết sẵn thì luôn là game, tránh lỡ tay mở nhầm
            return "game"
        rule = self.cfg["rules"].get(name)
        return rule if rule in KINDS else "keep" if name in KEEP else "auto"

    def is_game(self, name):
        return self.kind(name) == "game" and name not in CLIENTS

    def _which(self, mine, front):
        """Đang chơi game nào: game đang mở trước mặt; không có thì game vừa chơi; không nữa thì game tốn RAM nhất"""
        ram = {}
        for p in mine:
            if self.is_game(p.name):
                ram[p.name] = ram.get(p.name, 0) + p.ram
        return front if front in ram else self.playing if self.playing in ram else max(ram, key=ram.get, default="")

    def touchable(self, name):
        return self.kind(name) not in ("system", "game")

    def mask(self, name):
        """Các nhân app được dùng, dạng bit. None: không giới hạn."""
        m = sum(1 << c for c in set(self.cfg["cores"].get(name, ())) if 0 <= c < self.win.cores)
        return m if 0 < m < (1 << self.win.cores) - 1 and self.win.cores <= 64 else None

    def event(self, code, name=""):
        with self.lock:
            now, last = time.time(), self.events[-1] if self.events else None
            if last and last[1] == code and last[2] == name and now - last[0] < 5:
                last[3] += 1             # nhiều tiến trình của cùng một app: gộp một dòng
            else:
                self.events.append([now, code, name, 1])

    def in_use(self, name):
        """App đang dùng, vừa dùng, hoặc từng phủ kín màn hình"""
        return name in (self.front, self.last) or name in self.full

    @property
    def now(self):
        """Chế độ đang thật sự áp dụng: work, game, idle hoặc off"""
        m = self.cfg["mode"]
        return m if m != "auto" else "game" if self.playing else "work"

    def plan_for(self, now):
        """→ (chế độ nguồn nên dùng, None là để nguyên; lý do)"""
        if now not in ("game", "idle"):
            return None, "p_keep"
        if not self.cfg["power"]:
            return None, "p_off"
        if now == "idle":
            return SAVER_PLAN, "p_saver"
        if self.split_cache:
            return None, "p_split"
        if self.win.on_battery():
            return None, "p_battery"
        return HIGH_PLAN, "p_high"

    # ---------------------------------------------------------------- mỗi giây
    def tick(self, now):
        procs = self.win.snapshot()
        with self.lock:
            dt = now - self.t if self.t is not None else 0
            self.t = now
            cores, disk, busy, prev = {}, {}, 0.0, self.prev
            for p in procs:
                old = prev.get(p.pid)
                if dt > 0 and p.pid and old and old[0] == p.create:
                    cores[p.pid] = max(0.0, (p.cpu - old[1]) / 1e7 / dt)
                    disk[p.pid] = max(0, p.io - old[2]) / dt
                    busy += cores[p.pid]
            self._heirs(procs, prev)
            self.prev = {p.pid: (p.create, p.cpu, p.io) for p in procs}
            self.total = min(1.0, busy / self.win.cores)
            by = {p.pid: p for p in procs}
            self.pids = {p.pid: p.name for p in procs}
            if self.session is None and self.win.pid in by:
                self.session = by[self.win.pid].session

            fg, full = self.win.foreground()
            front = by[fg].name if fg in by else ""
            if full and front and self.kind(front) == "auto":
                self.full.add(front)
            mine = [p for p in procs if p.session == self.session and self.kind(p.name) != "system"]
            self.mine, self.front = mine, front
            if front and self.kind(front) != "system":
                self.last = front
            game = self._which(mine, front)
            if game != self.playing:
                self.event("game_on", game) if game else self.event("game_off", self.playing)
            self.playing = game
            self._usage(procs, cores, disk)
            self._core_load()

            on = self.now != "off"
            self._block() if on else None
            self._reconcile(self._decide(mine, cores, front, now) if on else {}, by)
            self._power(self.plan_for(self.now)[0])
            running = {p.name for p in mine}
            awake = on and any(n in running for n in self.cfg["awake"])
            if awake != self.is_awake:
                self.win.awake(awake)
                self.is_awake = awake
            used, size = self.win.memory()
            if on and self.cfg["autotrim"] and used >= size * self.TRIM_AT and now - self.trimmed_at >= self.TRIM_EVERY_S:
                self.trimmed_at = now
                if self.trim():
                    self.event("autotrim")
            smooth = 1 - min(1.0, max(0.0, sum(self.lag) / len(self.lag) - 0.02) / 0.2)
            times = max(1, min(10, round(dt)))       # biểu đồ luôn là mỗi giây một điểm
            self.hist.extend([(round(self.total * 100), round(used * 100 / size), round(smooth * 100),
                               int(any(h[6] for h in self.held.values())))] * times)
            self.seq += times
            self.ticks += 1

    def _heirs(self, procs, prev):
        """App con mới mở thừa hưởng mức thấp từ app cha đang bị hạ: đưa về bình thường, rồi xét riêng như mọi app"""
        for p in procs:
            h = self.held.get(p.parent)
            if h and prev and p.base in (4, 6) and h[2] in (BELOW, IDLE) and p.create > h[0] and p.pid not in self.held \
                    and (p.pid not in prev or prev[p.pid][0] != p.create) and self.touchable(p.name):
                self.win.restore(p.pid, p.create, [NORMAL, 0, 0, 0], h[2], False)

    def _usage(self, procs, cores, disk):
        """Gộp theo tên app, làm mượt để danh sách không nhảy loạn. → [CPU, RAM, đĩa, luồng, số tiến trình]"""
        seen = {}
        for p in procs:
            if p.pid:
                u = seen.setdefault(p.name or "system", [0.0, 0, 0.0, 0, 0])
                u[0] += cores.get(p.pid, 0.0) / self.win.cores
                u[1] += p.ram
                u[2] += disk.get(p.pid, 0.0)
                u[3] += p.threads
                u[4] += 1
        for n, u in seen.items():
            old = self.usage.get(n)
            if old:
                u[0], u[2] = old[0] * 0.6 + u[0] * 0.4, old[2] * 0.6 + u[2] * 0.4
        self.usage = seen

    def _core_load(self):
        now, old = self.win.core_times(), self.core_prev
        if len(now) == len(old):
            self.cores = [round(100 * (1 - (a[0] - b[0]) / max(1, a[1] - b[1]))) for a, b in zip(now, old)]
        self.core_prev = now

    def _block(self):
        """App bị cấm chạy: tắt ngay khi thấy."""
        for p in self.mine:
            if p.name in self.cfg["block"] and self.touchable(p.name) and (p.pid, p.create) not in self.denied:
                if self.win.kill(p.pid, p.create):
                    self.event("blocked", p.name)
                else:
                    self.denied.add((p.pid, p.create))
                    self.event("denied", p.name)

    def _decide(self, mine, cores, front, now):
        """→ {pid: (mức ưu tiên, tiết kiệm điện, nhân được dùng)} cho những app cần khác bình thường"""
        mode = self.now
        busy_at, cores_at = self.GAME_AT if mode == "game" else self.NORMAL_AT
        at = busy_at, min(cores_at, 0.15 * self.win.cores)           # máy ít nhân thì một app nhỏ cũng đủ gây khựng
        want, alive = {}, set()
        for p in mine:
            k = self.kind(p.name)
            if k == "game" or p.name in self.cfg["block"]:
                continue
            (cls, eco), mask = LEVEL.get(k, (None, False)), self.mask(p.name)
            if k == "auto" and p.name != front and p.name not in self.full:
                alive.add(p.pid)
                if mode == "idle":
                    if p.base == 8 or p.pid in self.held:            # app đã tự hạ mình thấp hơn thì để yên
                        cls, eco = BELOW, True
                elif self._tame(p, cores.get(p.pid, 0.0), at, now):
                    cls = BELOW
            if cls or mask:
                want[p.pid] = (cls, eco, mask)
        if mode == "idle":
            alive = set()
        for d in (self.hot, self.cool, self.tamed):
            for pid in [x for x in d if x not in alive]:
                del d[pid]
        return want

    def _tame(self, p, c, at, now):
        """App nền này có đang phải nhường CPU không"""
        busy_at, cores_at = at
        if p.pid in self.tamed:
            if c < cores_at / 2 or self.total < busy_at - 0.2:
                since = self.cool.setdefault(p.pid, now)
                if now - since >= self.COOL_S and now - self.tamed[p.pid] >= self.HOLD_S:
                    del self.tamed[p.pid], self.cool[p.pid]
                    return False
            else:
                self.cool.pop(p.pid, None)
            return True
        if c >= cores_at and self.total >= busy_at and p.base == 8 and (p.pid, p.create) not in self.denied:
            if now - self.hot.setdefault(p.pid, now) >= self.HOT_S:
                self.tamed[p.pid] = now
                self.hot.pop(p.pid)
                return True
        else:
            self.hot.pop(p.pid, None)
        return False

    # ---------------------------------------------------------------- đổi và trả lại
    def _reconcile(self, want, by):
        for pid, h in list(self.held.items()):
            p = by.get(pid)
            if p is None or p.create != h[0]:
                del self.held[pid]                       # app đã tắt
            elif want.get(pid) != (h[2], h[3], h[4]):
                self._give_back(pid)
        for pid, (cls, eco, mask) in want.items():
            p = by[pid]
            if pid in self.held or (pid, p.create) in self.denied:
                continue
            was = self.win.apply(pid, p.create, cls, eco, mask)
            if was is None:
                self.denied.add((pid, p.create))
                self.tamed.pop(pid, None)
                self.event("denied", p.name)
                continue
            self.held[pid] = [p.create, was, cls, eco, mask, p.name, pid in self.tamed]
            if pid in self.tamed:
                self.helped += 1
                self.event("eased", p.name)
                self.log.info("Hạ ưu tiên %s (PID %d), CPU cả máy %.0f%%", p.name, pid, self.total * 100)
        self.denied = {d for d in self.denied if d[0] in by and by[d[0]].create == d[1]}
        self._save()

    def _give_back(self, pid):
        create, was, cls, eco, mask, name, auto = self.held.pop(pid)
        self.win.restore(pid, create, was, cls, eco, mask)
        if auto:
            self.event("restored", name)

    def _power(self, want):
        """want: chế độ nguồn cần có, None là trả lại như cũ"""
        if want is None:
            self.plan_failed.clear()
        if want in self.plan_failed:
            want = None                  # máy này không có chế độ đó
        if want == self.plan_to:
            return
        now = self.win.get_plan()
        if self.plan_to and now != self.plan_to:         # người dùng đã tự đổi thì để yên
            if want is None:
                self.plan = self.plan_to = None
            self._save()
            return
        if want is None:
            self.win.set_plan(self.plan)
            self.plan = self.plan_to = None
            self.event("plan_back")
        elif now and now != want:
            before = self.plan, self.plan_to
            self.plan, self.plan_to = self.plan or now, want
            self._save()
            if self.win.set_plan(want):
                self.event("plan_high" if want == HIGH_PLAN else "plan_saver")
            else:
                self.plan, self.plan_to = before
                self.plan_failed.add(want)
                self.log.info("Máy này không có chế độ nguồn %s", want)
        self._save()

    # ---------------------------------------------------------------- nhật ký để lỡ bị tắt ngang
    def _save(self):
        text = json.dumps({"plan": self.plan, "to": self.plan_to, "procs": [[pid, *h[:5]] for pid, h in sorted(self.held.items())]})
        if text == self.saved:
            return
        try:
            with open(self.journal + ".tmp", "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(self.journal + ".tmp", self.journal)
            self.saved = text
        except OSError as e:
            self.log.warning("Không ghi được nhật ký thay đổi: %s", e)

    def recover(self):
        """Lần trước bị tắt ngang: trả lại những gì còn dang dở."""
        try:
            with open(self.journal, encoding="utf-8") as f:
                d = json.load(f)
            for pid, create, was, cls, eco, *mask in d.get("procs", []):
                self.win.restore(pid, create, was, cls, eco, *mask)
            if d.get("plan") and self.win.get_plan() == d.get("to", HIGH_PLAN):
                self.win.set_plan(d["plan"])
            if d.get("procs") or d.get("plan"):
                self.log.info("Đã trả lại %d app từ lần chạy trước", len(d.get("procs", [])))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, AttributeError) as e:
            self.log.warning("Nhật ký thay đổi hỏng: %s", e)
        self._save()

    def release_all(self):
        with self.lock:
            for pid in list(self.held):
                self._give_back(pid)
            self.tamed, self.hot, self.cool = {}, {}, {}
            self._power(None)

    # ---------------------------------------------------------------- người dùng bấm
    def trim(self, name=None):
        """Thu lại RAM đang nhàn rỗi của một app, hoặc của mọi app nền. → số tiến trình đã dọn"""
        with self.lock:
            done = 0
            for p in self.mine:
                k = self.kind(p.name)
                ok = p.name == name and self.touchable(name) if name else (
                    k in ("auto", "low", "idle") and not self.in_use(p.name)
                    and p.ram >= self.TRIM_MIN)
                done += bool(ok and self.win.trim(p.pid, p.create))
            return done

    def end(self, name):
        """Đóng app ngay. → True nếu đóng hết"""
        with self.lock:
            if not self.touchable(name):
                return False
            hits = [self.win.kill(p.pid, p.create) for p in self.mine if p.name == name]
            self.event("ended" if hits and all(hits) else "denied", name)
            return bool(hits) and all(hits)

    def decide(self, mode):
        """Đổi chế độ, đo lại máy một lượt rồi báo đã quyết định gì. → [[mã, số liệu...], ...]"""
        with self.lock:
            self.cfg["mode"], self.asked_at = mode, time.monotonic()
            self.event("mode_" + mode)
            until = self.ticks + 2
        end = time.monotonic() + 6
        while self.ticks < until and time.monotonic() < end and not self.stop_flag.is_set():
            time.sleep(0.1)
        if mode == "off":
            return []
        used, size = self.win.memory()
        freed = None
        if self.now == "game" and used >= size * self.GAME_TRIM_AT:
            self.trim()
            time.sleep(0.5)
            freed = max(0, used - self.win.memory()[0])
            self.event("trimmed")
        with self.lock:
            now, out = self.now, []
            if self.playing:
                out.append(["d_game", self.playing])
            back = {p.name for p in self.mine if self.kind(p.name) == "auto" and not self.in_use(p.name)}
            if now == "idle":
                out.append(["d_idle", len({h[5] for h in self.held.values() if h[3]})])
            else:
                out.append(["d_watch", len(back), round((self.GAME_AT if now == "game" else self.NORMAL_AT)[0] * 100)])
                heavy = sorted((n for n in back if n in self.usage and self.usage[n][0] >= 0.01), key=lambda n: -self.usage[n][0])
                if heavy:
                    out.append(["d_heavy", *heavy[:3]])
            keep = sorted({p.name for p in self.mine if self.kind(p.name) == "keep"})
            if keep:
                out.append(["d_keep", *keep[:3]])
            plan, why = self.plan_for(now)
            out.append(["p_none"] if plan in self.plan_failed and plan else [why])
            if mode == "auto" and now == "work" and self.plan_for("game")[0]:
                out[-1] = ["p_wait"]
            if now == "game":
                out.append(["r_ok", round(used * 100 / size)] if freed is None else ["r_freed", freed])
            return out

    def path(self, name):
        with self.lock:
            pids = [pid for pid, n in self.pids.items() if n == name]
        return next((x for x in map(self.win.path, pids) if x), "")

    # ---------------------------------------------------------------- chạy
    def _measure_lag(self):
        """Một luồng ưu tiên thường xin dậy sau 0,2 giây: dậy trễ bao nhiêu thì app khác cũng khựng bấy nhiêu."""
        self.win.thread_as_normal_app()
        while not self.stop_flag.is_set():
            t = time.perf_counter()
            time.sleep(0.2)
            self.lag.append(time.perf_counter() - t - 0.2)
            if not self.watched:
                self.stop_flag.wait(self.TICK_HIDDEN - 0.2)

    @property
    def watched(self):
        """Cửa sổ có đang mở không (giao diện hỏi số liệu ít nhất 5 giây một lần)"""
        return time.monotonic() - self.asked_at < 7

    def _weigh(self):
        """App này tốn bao nhiêu CPU lúc chạy ngầm"""
        if self.watched:
            self.hidden = None
        elif self.hidden is None:
            self.hidden = time.process_time(), time.monotonic()
        elif time.monotonic() - self.hidden[1] >= 30:
            self.cost = 100 * (time.process_time() - self.hidden[0]) / (time.monotonic() - self.hidden[1]) / self.win.cores

    def run(self):
        self.recover()
        threading.Thread(target=self._measure_lag, daemon=True).start()
        while not self.stop_flag.is_set():
            try:
                self.tick(time.monotonic())
                self.error = ""
            except Exception as e:       # noqa: BLE001 — một lần đo hỏng thì bỏ qua, giây sau đo lại
                if str(e) != self.error:
                    self.error = str(e)
                    self.log.exception("Lỗi khi đo: %s", e)
            self._weigh()
            self.stop_flag.wait(self.TICK if self.watched else self.TICK_HIDDEN)

    def plan_to_leave(self):
        """Chế độ nguồn sẽ ở lại nếu người dùng thoát và giữ tối ưu"""
        plan = self.plan_for("game" if self.cfg["mode"] == "auto" else self.now)[0]
        return None if plan in self.plan_failed else plan

    def leave(self):
        """App sắp tắt hẳn nhưng người dùng muốn giữ tối ưu. Không còn ai canh nên hạ sẵn mọi app nền một nấc.
        dang-doi.json vẫn ghi mức cũ: lần mở app sau sẽ trả lại hết."""
        self.stop_flag.set()
        if self.is_alive():
            self.join(5)
        with self.lock:
            mode = self.cfg["mode"]
            if mode in ("auto", "game"):
                for p in self.mine:
                    if (self.kind(p.name) == "auto" and p.pid not in self.held and p.base == 8
                            and not self.in_use(p.name) and (p.pid, p.create) not in self.denied):
                        was = self.win.apply(p.pid, p.create, BELOW, False, None)
                        if was is not None:
                            self.held[p.pid] = [p.create, was, BELOW, False, None, p.name, True]
                self._power(self.plan_to_leave())
            self._save()

    def close(self):
        self.stop_flag.set()
        if self.is_alive():
            self.join(5)
        self.release_all()

    # ---------------------------------------------------------------- cho giao diện
    def status(self, since=0):
        """since: số thứ tự mẫu biểu đồ giao diện đã có, chỉ gửi phần mới."""
        self.asked_at = time.monotonic()
        with self.lock:
            cfg, state = self.cfg, {}
            for h in self.held.values():
                state.setdefault(h[5], set()).add("eased" if h[6] else {IDLE: "idle", BELOW: "low", ABOVE: "high"}.get(h[2], ""))
            ours = {p.name for p in self.mine}
            ruled = set(cfg["rules"]) | set(cfg["cores"]) | set(cfg["awake"]) | set(cfg["block"])
            apps = []
            for n in list(self.usage) + sorted(ruled - set(self.usage)):
                u, kind = self.usage.get(n), self.kind(n)
                if u and n not in ours and n not in ruled:
                    kind = "system"                          # dịch vụ chạy nền của máy, không phải app của người dùng
                st = state.get(n, ())
                apps.append({
                    "name": n, "kind": "keep" if n in CLIENTS else kind, "fixed": kind == "system" or n in GAMES, "run": bool(u),
                    "cpu": round(u[0] * 100, 1) if u else 0, "ram": u[1] if u else 0, "disk": round(u[2]) if u else 0,
                    "threads": u[3] if u else 0, "count": u[4] if u else 0,
                    "state": next((x for x in ("eased", "idle", "low", "high") if x in st), "full" if n in self.full else ""),
                    "cores": sorted(set(cfg["cores"].get(n, ()))) if self.mask(n) else [],
                    "awake": n in cfg["awake"], "block": n in cfg["block"]})
            used, size = self.win.memory()
            new = min(max(0, self.seq - since), len(self.hist)) if since <= self.seq else len(self.hist)
            return {"mode": cfg["mode"], "now": self.now, "cpu": round(self.total * 100), "ram": [used, size],
                    "smooth": self.hist[-1][2] if self.hist else 100,
                    "tamed": sorted({h[5] for h in self.held.values() if h[6]}), "game": self.playing,
                    "helped": self.helped, "boost": self.plan is not None, "error": self.error, "apps": apps,
                    "cost": None if self.cost is None else round(self.cost, 2),
                    "ncores": self.win.cores, "cores": self.cores, "seq": self.seq,
                    "hist": list(self.hist)[len(self.hist) - new:]}

    def memory(self):
        """Thành phần RAM cho trang Bộ nhớ"""
        used, size = self.win.memory()
        c = self.win.ram()
        rest = max(0, size - c["modified"] - c["standby"] - c["free"])
        with self.lock:
            top = sorted(((n, u[1]) for n, u in self.usage.items()), key=lambda x: -x[1])[:8]
        return dict(c, total=size, used=used, inuse=rest, top=top)
