# -*- coding: utf-8 -*-
"""
gpu.py — quy tắc ép xung an toàn, dùng chung cho mọi hãng. Nói chuyện với card: cards.py

Xem thì không cần Admin; chỉnh thì cần, nên việc chỉnh chạy ở một tiến trình phụ (guard).
Tiến trình phụ ở lại canh suốt lúc card đang được chỉnh và tự trả lại khi: quá nóng, driver lỗi, app chính
tắt hoặc treo, người dùng không xác nhận. Chỉ khi người dùng chọn "Thoát và giữ tối ưu" thì mức đã qua
kiểm tra mới ở lại sau khi app tắt, và chỉ với card chắc chắn xoá nó khi khởi động lại máy.
"""

import time

from cards import CARDS, KEYS, GpuError, clamp, open_card      # noqa: F401 — nơi khác gọi qua gpu.

SILENT_S, TRIAL_S = 10, 90               # đang thử: app im quá lâu, hoặc thử quá lâu, thì trả lại
REFUSED, UNDONE, HOT, LOST, LEFT = 2, 3, 4, 5, 6      # mã thoát của guard


def now_set(lim):
    return {k: lim[k][0] for k in KEYS if lim[k]}


def stock_of(lim):
    return {k: lim[k][3] if k == "power" else 0 for k in KEYS if lim[k]}


def presets(lim, card):
    """Cấu hình sẵn cho card này. Chỉ "perf" tăng điện, và chỉ với card có MORE: card đã chạm trần điện thì tăng
    xung không thôi gần như không nhanh hơn."""
    out, stock = [{"id": "stock", **stock_of(lim)}], stock_of(lim)
    if lim["power"]:
        quiet = card.quiet(lim["power"])
        if quiet < lim["power"][3]:
            out.append({"id": "quiet", **stock, "power": quiet})
    if lim["core"]:
        for name, (core, mem) in card.BOOST.items():
            p = {"id": name, **stock, "core": min(core, lim["core"][2])}
            if lim["mem"]:
                p["mem"] = min(mem, lim["mem"][2])
            if name == "perf" and lim["power"] and card.MORE:
                p["power"] = max(lim["power"][3], min(lim["power"][2], int(lim["power"][3] * card.MORE)))
            out.append(p)
    return out


def touched(lim):
    """Card có đang bị phần mềm khác chỉnh không (hỏi khi app này không chỉnh gì)"""
    now, stock = now_set(lim), stock_of(lim)
    return any(abs(now[k] - stock[k]) > (5 if k == "power" and lim["unit"] == "W" else 0) for k in now)


def raises(want, lim):
    """Có mức nào cao hơn mặc định không: có thì phải kiểm tra độ ổn định"""
    stock = stock_of(lim)
    return any((want.get(k) or 0) > stock[k] for k in stock if want.get(k) is not None)


def settle(gpu, values, pause=time.sleep):
    """Trả card về values, đọc lại thấy đúng mới tính là xong. Driver vừa khởi động lại có thể từ chối vài giây đầu,
    nên thử vài lần. → có trả được không"""
    for _ in range(8):
        try:
            gpu.put(values)
            now = now_set(gpu.limits())
            if all(k in now and abs(now[k] - v) <= 1 for k, v in values.items()):
                return True
        except GpuError:
            pass
        pause(1)
        gpu.reopen()
    return False


def guard(gpu, want, link, pause=time.sleep):
    """Chạy trong tiến trình phụ quyền Admin. link nói chuyện với app chính:
    tell(tên) · asked(tên, mili giây) → có tín hiệu không · beat() → app còn sống không · alive() → app chính còn chạy không.
    → REFUSED, UNDONE, HOT, LOST: card đã về mặc định · LEFT: người dùng muốn giữ sau khi app tắt"""
    lim = gpu.limits()
    stock = stock_of(lim)
    back = stock
    try:
        try:
            gpu.put(want)
            for _ in range(5):           # có driver mất một lúc mới báo số mới
                mine = now_set(gpu.limits())
                dead = [k for k in stock if want.get(k) not in (None, stock[k]) and mine.get(k) == stock[k]]
                if not dead:
                    break
                pause(0.2)
        except GpuError:
            return REFUSED
        if dead:
            return REFUSED               # driver nhận lệnh nhưng có mục không đổi: đừng báo là đã bật
        link.tell("on")
        kept, silent, spent, over, step = False, 0.0, 0.0, 0.0, 0.2
        while True:
            if link.asked("undo", int(step * 1000)) or not link.alive():
                return UNDONE
            try:
                over = over + step if gpu.too_hot() else 0.0
                seen = now_set(gpu.limits())
                changed = any(mine[k] != stock[k] and seen.get(k) != mine[k] for k in mine)
            except GpuError:
                return LOST
            if over >= 2:
                return HOT
            if changed:                  # driver vừa khởi động lại, hoặc có phần mềm khác cũng đang chỉnh card
                return LOST
            if kept and link.asked("leave", 0):
                back = None
                return LEFT
            if not kept:
                spent += step
                silent = 0.0 if link.beat() else silent + step
                if link.asked("keep", 0):
                    kept, step = True, 1.0
                    link.tell("kept")
                elif silent >= SILENT_S or spent >= TRIAL_S:
                    return UNDONE
    finally:
        if back is not None:
            settle(gpu, back, pause)
