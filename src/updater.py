# -*- coding: utf-8 -*-
"""
updater.py — hỏi bản mới, tải và cài khi người dùng bấm.

Không có luồng chạy nền: chỉ hỏi GitHub khi giao diện gọi check(), mà giao diện chỉ gọi lúc
cửa sổ đang mở. Bản có cảnh báo khi build được đánh dấu pre-release nên app không thấy.
"""

import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.request

REPO = "hoang7ong/Poptimizer"
LATEST = "https://api.github.com/repos/%s/releases/latest" % REPO
SETUP_NAME = "Poptimizer-Setup.exe"
CHECK_EVERY_S = 6 * 3600
RETRY_S = 600
MAX_BYTES = 200 * 1024 * 1024


def parse(version):
    """'v2.0.7' → (2, 0, 7); sai dạng thì None."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(version).strip())
    return tuple(map(int, m.groups())) if m else None


def open_url(url, timeout=10):
    ctx = ssl.create_default_context()
    try:
        import certifi                       # Windows mới cài có thể chưa có sẵn chứng chỉ gốc
        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    req = urllib.request.Request(url, headers={"User-Agent": "Poptimizer"})
    return urllib.request.urlopen(req, timeout=timeout, context=ctx)


def setup_args(exe):
    """Cài đè đúng kiểu đã cài (mọi người dùng hay riêng tôi), giữ nguyên lựa chọn mở cùng Windows."""
    exe = os.path.normcase(os.path.abspath(exe))
    roots = [os.environ.get(k) for k in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")]
    everyone = any(r and exe.startswith(os.path.normcase(r) + os.sep) for r in roots)
    return ["/SILENT", "/SP-", "/NORESTART", "/MERGETASKS=!autostart", "/relaunch=1",
            "/ALLUSERS" if everyone else "/CURRENTUSER"]


class Updater:
    def __init__(self, version, folder, log):
        self.version = version               # "" hoặc 0.0.0 = chạy từ mã nguồn, không cập nhật
        self.folder = os.path.join(folder, "update")
        self.log = log
        self.enabled = bool(parse(version)) and parse(version) != (0, 0, 0)
        self.status = "idle"                 # idle · none · nonet · available · downloading · installing
        self.found = None                    # {"version", "size", "sha256"}
        self.progress = 0
        self.error = ""                      # mã để giao diện dịch
        self._next = 0.0
        self._busy = threading.Lock()
        self._cancel = threading.Event()

    def state(self):
        return {"status": self.status, "current": self.version, "progress": self.progress, "error": self.error,
                "version": self.found["version"] if self.found else ""}

    # ---- hỏi bản mới ----
    def check(self, force=False):
        if not self.enabled or self.status in ("downloading", "installing") \
                or (not force and time.monotonic() < self._next) or not self._busy.acquire(blocking=False):
            return self.state()
        try:
            shutil.rmtree(self.folder, ignore_errors=True)         # bộ cài của lần cập nhật trước
            with open_url(LATEST) as r:
                rel = json.loads(r.read(1 << 20))
            new = parse(rel.get("tag_name"))
            asset = next((a for a in rel.get("assets", []) if a.get("name") == SETUP_NAME), None)
            self._next = time.monotonic() + CHECK_EVERY_S
            self.error = ""
            if new and asset and new > parse(self.version):
                digest = str(asset.get("digest") or "")
                self.found = {"version": "%d.%d.%d" % new, "size": int(asset["size"]),
                              "sha256": digest[7:].lower() if digest.startswith("sha256:") else ""}
                self.status = "available"
            else:
                self.found, self.status = None, "none"
        except Exception as e:               # noqa: BLE001 — mất mạng, GitHub bận: thử lại sau
            self.log.info("Chưa hỏi được bản mới: %s", e)
            self._next = time.monotonic() + RETRY_S
            if not self.found:
                self.status = "nonet"
        finally:
            self._busy.release()
        return self.state()

    # ---- tải và cài ----
    def start(self):
        if self.status == "available" and self._busy.acquire(blocking=False):
            self._cancel.clear()
            self.status, self.progress, self.error = "downloading", 0, ""
            threading.Thread(target=self._work, daemon=True).start()
        return self.state()

    def cancel(self):
        self._cancel.set()

    def _work(self):
        try:
            path = self._download()
            if path:
                self.install(path)
        except Exception as e:               # noqa: BLE001
            self.log.warning("Không tải được bản mới: %s", e)
            self.error = "u_fail"
        finally:
            self.status = "available"
            self._busy.release()

    def _download(self):
        f = self.found
        if not 0 < f["size"] <= MAX_BYTES:
            raise ValueError("cỡ file lạ: %s" % f["size"])
        os.makedirs(self.folder, exist_ok=True)
        path = os.path.join(self.folder, SETUP_NAME)
        got, sha = 0, hashlib.sha256()
        url = "https://github.com/%s/releases/download/v%s/%s" % (REPO, f["version"], SETUP_NAME)
        with open_url(url, 30) as r, open(path + ".part", "wb") as out:
            while True:
                if self._cancel.is_set():
                    return None
                block = r.read(256 * 1024)
                if not block:
                    break
                out.write(block)
                sha.update(block)
                got += len(block)
                if got > f["size"]:
                    break
                self.progress = got * 100 // f["size"]
        if got != f["size"] or (f["sha256"] and sha.hexdigest() != f["sha256"]):
            raise ValueError("file tải về không khớp")
        os.replace(path + ".part", path)
        return None if self._cancel.is_set() else path

    def install(self, path):
        """Bộ cài gọi --quit để app trả lại mọi thiết lập rồi thoát, cài đè và mở lại. Hàm này chỉ chạy tiếp khi việc cài KHÔNG thành."""
        self.status = "installing"
        env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
        try:
            code = subprocess.Popen([path] + setup_args(sys.executable), env=env).wait()
        except OSError as e:
            code = e
        self.log.warning("Bộ cài dừng giữa chừng (mã %s)", code)       # hay gặp: bấm No khi Windows hỏi quyền
        self.error = "u_stop"
