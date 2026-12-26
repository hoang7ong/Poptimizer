# -*- coding: utf-8 -*-
"""Tạo bộ cài Poptimizer-Setup.exe. Chạy: python tools/build.py (GitHub Actions cũng dùng file này).

Mọi chi tiết ghi vào build-log.txt. Chữ in ra màn hình không dấu để cmd nào cũng hiện đúng.
"""

import os
import shutil
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG = os.path.join(ROOT, "build-log.txt")
EXE = os.path.join(ROOT, "dist", "Poptimizer", "Poptimizer.exe")
SETUP = os.path.join(ROOT, "Output", "Poptimizer-Setup.exe")
SPARE = "3.13"                    # bản Python dự phòng nếu bản đang có quá mới cho PyInstaller
CI = bool(os.environ.get("GITHUB_ACTIONS"))
VERSION = os.environ.get("APP_VERSION") or "0.0.0"      # GitHub Actions đặt số bản


class Fail(Exception):
    pass


def say(text):
    print(text, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(text + "\n")


def run(cmd, timeout=None):
    """Chạy lệnh, ghi hết đầu ra vào log. Trả về mã thoát."""
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("\n> %s\n" % " ".join(cmd))
        f.flush()
        try:
            return subprocess.run(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL, timeout=timeout).returncode
        except (OSError, subprocess.TimeoutExpired) as e:
            f.write("%r\n" % e)
            return 1


def tail(n=15):
    with open(LOG, encoding="utf-8", errors="replace") as f:
        return "".join(f.readlines()[-n:])


def version_file():
    """Ghi rõ tên app, tác giả, số bản vào file exe để Windows và phần mềm khác nhận ra."""
    nums = tuple(int(x) for x in (VERSION.split(".") + ["0"] * 4)[:4])
    info = [("CompanyName", "Long"), ("ProductName", "Poptimizer"), ("FileDescription", "Poptimizer - PC Optimizer"),
            ("OriginalFilename", "Poptimizer.exe"), ("FileVersion", VERSION), ("ProductVersion", VERSION)]
    path = os.path.join(ROOT, "build", "version.txt")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("VSVersionInfo(ffi=FixedFileInfo(filevers=%r, prodvers=%r), kids=[StringFileInfo([StringTable("
                "'040904B0', [%s])]), VarFileInfo([VarStruct('Translation', [1033, 1200])])])" % (
                    nums, nums, ", ".join("StringStruct(%r, %r)" % kv for kv in info)))
    return path


def app_version():
    """Số bản nằm trong app, để updater.py so với bản mới nhất."""
    path = os.path.join(ROOT, "build", "app-version.txt")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="ascii") as f:
        f.write(VERSION)
    return path


def build_exe():
    say("[1/3] Cai thu vien (lan dau mat vai phut)...")
    if run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
            "-r", os.path.join("tools", "requirements.txt"), "pyinstaller"]):
        raise Fail("Cai thu vien that bai")

    say("[2/3] Dong goi Poptimizer.exe (1-3 phut)...")
    if os.path.exists(EXE):
        try:
            os.remove(EXE)
        except OSError:
            raise Fail("Poptimizer.exe dang chay. Tat app roi thu lai")
    # dạng thư mục: mở nhanh, chỉ một tiến trình, không bung file ra thư mục tạm mỗi lần chạy
    # gọi qua "python -m" vì lệnh pyinstaller thường không có trong PATH
    if run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--noconsole", "--noupx",
            "--name", "Poptimizer", "--specpath", "build",
            "--version-file", version_file(), "--exclude-module", "tkinter",
            "--icon", os.path.join(ROOT, "src", "poptimizer.ico"),
            "--add-data", os.path.join(ROOT, "src", "ui.html") + os.pathsep + ".",
            "--add-data", os.path.join(ROOT, "src", "poptimizer.ico") + os.pathsep + ".",
            "--add-data", app_version() + os.pathsep + ".",
            "--hidden-import", "updater", "--hidden-import", "minitray", "--collect-data", "certifi",
            "--collect-all", "webview", "--hidden-import", "engine", "--hidden-import", "winapi",
            "--hidden-import", "hardware", "--hidden-import", "gpu", "--hidden-import", "cards", "--hidden-import", "cpu", "--hidden-import", "overlay",
            os.path.join("src", "Poptimizer.pyw")]) or not os.path.exists(EXE):
        raise Fail("Dong goi Poptimizer.exe that bai")
    return selftest()


def selftest():
    """Mở thử file exe ở chế độ tự kiểm tra: có hạ được app ngốn CPU rồi trả lại không."""
    out = os.path.join(ROOT, "build", "selftest.txt")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    if os.path.exists(out):
        os.remove(out)
    run([EXE, "--selftest", out], timeout=180)
    text = "khong co ket qua"
    if os.path.exists(out):
        with open(out, encoding="utf-8") as f:
            text = f.read().strip()
    if "ha=ok" in text and "SAI" not in text:
        say("      Thu tren Windows that: " + text)
        if CI and "mang=ok" not in text:
            say("      CANH BAO: app khong noi duoc GitHub nen se khong tu cap nhat duoc")
        if CI:
            probe_quiet()
        return True
    say("[!] CANH BAO: Poptimizer.exe chua qua duoc buoc tu kiem tra:\n" + text)
    if CI:                        # bản phát hành thì phải chạy được, không cho qua
        raise Fail("Poptimizer.exe khong qua buoc tu kiem tra")
    return False


def probe_quiet():
    """Chạy ẩn như lúc mở cùng Windows rồi mở cửa sổ lên: bên trong phải có giao diện, không phải khung xám."""
    out = os.path.join(ROOT, "build", "quiet.txt")
    code = run([EXE, "--selftest-quiet", out], timeout=150)
    text = "khong co ket qua"
    if os.path.exists(out):
        with open(out, encoding="utf-8") as f:
            text = f.read().strip()
    bad = code or "SAI" in text or "mo-lai=ok" not in text
    say("      %sMo tu khay (ma thoat %s): %s" % ("CANH BAO: " if bad else "", code, text))


def find_iscc():
    found = shutil.which("iscc")
    if found:
        return found
    for var, sub in (("ProgramFiles(x86)", ""), ("ProgramFiles", ""), ("LOCALAPPDATA", "Programs")):
        base = os.environ.get(var)
        for name in ("Inno Setup 6", "Inno Setup 7"):
            path = os.path.join(base or "", sub, name, "ISCC.exe")
            if base and os.path.exists(path):
                return path
    return None


def build_setup():
    say("[3/3] Tao bo cai...")
    iscc = find_iscc()
    if not iscc:
        say("      Chua co Inno Setup, dang tu cai. Windows hoi thi bam Yes...")
        if CI:
            run(["choco", "install", "innosetup", "-y", "--no-progress"])
        else:
            run(["winget", "install", "-e", "--id", "JRSoftware.InnoSetup", "--silent",
                 "--accept-package-agreements", "--accept-source-agreements"])
        iscc = find_iscc()
    if not iscc:
        raise Fail("Khong tu cai duoc Inno Setup. Tai o jrsoftware.org/isdl.php roi chay lai.\n"
                   "    Trong luc do co the dung thu muc dist\\Poptimizer")
    if os.path.exists(SETUP):
        os.remove(SETUP)
    if run([iscc, "/DAppVer=" + VERSION, os.path.join("tools", "installer.iss")]) or not os.path.exists(SETUP):
        raise Fail("Inno Setup bao loi")


def app_pids():
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Poptimizer.exe", "/FO", "CSV", "/NH"],
                       capture_output=True, text=True, errors="replace")
    return {x.split('","')[1] for x in r.stdout.splitlines() if x.startswith('"Poptimizer.exe"')}


def probe_update():
    """GitHub Actions: cài thật, bảo app tự cập nhật bằng chính bộ cài này, xem nó có tự mở lại không."""
    app = os.path.join(os.environ["LOCALAPPDATA"], "Programs", "Poptimizer")
    exe = os.path.join(app, "Poptimizer.exe")
    result = "SAI: khong cai duoc"
    if run([SETUP, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER"], timeout=180) == 0 and os.path.exists(exe):
        first = str(subprocess.Popen([exe, "--selftest-update", SETUP]).pid)
        result, end, seen = "SAI: app khong tu mo lai", time.time() + 180, {}
        while time.time() < end:
            time.sleep(2)
            now = app_pids()
            # bản --quit mà bộ cài gọi cũng mang tên này nhưng chỉ sống chốc lát: phải thấy một bản mới chạy liền 10 giây
            seen = {} if first in now else {p: seen.get(p, 0) + 1 for p in now}
            if max(seen.values(), default=0) >= 5:
                result = "ok"
                break
    if os.path.exists(os.path.join(app, "unins000.exe")):
        run([os.path.join(app, "unins000.exe"), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART"], timeout=120)
    run(["taskkill", "/F", "/IM", "Poptimizer.exe"])
    say("      %sThu tu cap nhat: %s" % ("" if result == "ok" else "CANH BAO: ", result))


def main():
    sys.stdout.reconfigure(errors="replace")      # cmd cũ không in được chữ có dấu
    spare = "--spare" in sys.argv
    if not spare:
        open(LOG, "w", encoding="utf-8").close()
    say("Python %s" % sys.version.split()[0])
    try:
        good = False
        try:
            good = build_exe()
        except Fail as e:
            if spare or CI or "dang chay" in str(e):
                raise
            say("[!] %s" % e)
        if not good and not spare and not CI and sys.version_info[:2] != tuple(map(int, SPARE.split("."))):
            # Python quá mới thường là lý do: tự cài thêm bản dự phòng, không đụng bản đang dùng
            say("    Thu lai bang Python %s..." % SPARE)
            run(["py", "install", SPARE])
            if run(["py", "-" + SPARE, "--version"]) == 0:
                return subprocess.run(["py", "-" + SPARE, os.path.abspath(__file__), "--spare"], cwd=ROOT).returncode
        if not os.path.exists(EXE):
            raise Fail("Khong tao duoc Poptimizer.exe")
        build_setup()
        if CI:
            probe_update()
    except Fail as e:
        print("\n----- cuoi build-log.txt -----\n" + tail().encode("ascii", "replace").decode())
        say("\n[X] %s" % e)
        return 1
    say("\nXONG: Output\\Poptimizer-Setup.exe" + ("" if good else "  (co canh bao, xem o tren)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
