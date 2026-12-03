"""诊断「为什么这个窗口找不到/选不出输入框」。

用法：
    python tools/probe_pick.py --hwnd 0x9075C
    python tools/probe_pick.py                # 找标题含关键字的窗口
    python tools/probe_pick.py --find Edge

打印：控件总数、网页模式、每个 Edit/Document 的面积与拒绝原因、
祖先链里有没有 Document（分档依据），以及 _pick 最终会选谁。
只读，不改焦点、不注入。
"""

import argparse
import ctypes
import os
import sys
import time
from ctypes import byref, c_void_p
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import uia_focus as U

u32 = U.u32
k32 = ctypes.WinDLL("kernel32", use_last_error=True)


def find_window(substr):
    hits = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(h, _):
        if not u32.IsWindowVisible(h):
            return True
        b = ctypes.create_unicode_buffer(512)
        u32.GetWindowTextW(h, b, 512)
        t = b.value.strip()
        if not t:
            return True
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        ph = k32.OpenProcess(0x1000, False, pid.value)
        pb = ctypes.create_unicode_buffer(512)
        n = wintypes.DWORD(512)
        k32.QueryFullProcessImageNameW(ph, 0, pb, byref(n))
        proc = os.path.basename(pb.value)
        if substr.lower() in t.lower() or substr.lower() in proc.lower():
            hits.append((h, proc, t))
        return True

    u32.EnumWindows(cb, 0)
    return hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", default="")
    ap.add_argument("--find", default="")
    args = ap.parse_args()

    hwnd = None
    if args.hwnd:
        hwnd = int(args.hwnd, 0)
    else:
        hits = find_window(args.find) if args.find else []
        if hits:
            for h, p, t in hits:
                print("候选窗口 %s | %s | %s" % (hex(h), p, t[:50]))
            hwnd = hits[0][0]
        else:
            hwnd = u32.GetForegroundWindow()
    if not hwnd:
        print("没有窗口")
        return

    b = ctypes.create_unicode_buffer(512)
    u32.GetWindowTextW(hwnd, b, 512)
    print("窗口 %s 标题=%r" % (hex(hwnd), b.value[:60]))

    autom = U._automation()
    if not autom:
        print("UIA 不可用")
        return
    win_area = U._window_area(hwnd)
    print("窗口面积 %d" % win_area)
    win = U._element_from_handle(autom, hwnd)
    if not win:
        print("取不到窗口元素")
        return

    t0 = time.time()
    raw = U._walk(autom, win)
    elems = []
    for p in raw:
        if U._read_ctype(p) in (U.CT_EDIT, U.CT_DOCUMENT):
            elems.append(U.Elem(p))
        else:
            U._release(p)
    has_page = any(e.ctype == U.CT_DOCUMENT and win_area and e.area * 5 >= win_area * 4
                   for e in elems)
    print("控件 %d 个，其中 Edit/Document %d 个，网页模式=%s，遍历 %.0f ms"
          % (len(raw), len(elems), has_page, (time.time() - t0) * 1000))

    walker = U._control_view_walker(autom)
    for i, e in enumerate(elems, 1):
        rej = U._rejection(e, win_area)
        ind = U._in_document(walker, e.ptr) if walker else None
        print("  #%d %-8s 面积=%-7d rect=%-22s 在Document=%s 名称=%r"
              % (i, U._ctype_name(e.ctype), e.area, str(e.rect), ind, e.name[:24]))
        if rej:
            print("      拒绝: %s" % "; ".join(rej))

    cands = [e for e in elems if not U._rejection(e, win_area)]
    print("基础规则合格 %d 个" % len(cands))
    if walker and cands:
        target = U._pick(cands, U._cursor(), walker, has_page)
        if target is None:
            print("→ _pick 结论：全被分档规则排除（网页模式下只认祖先链含 Document 的框）")
            for e in cands:
                print("   %-8s 面积=%-7d 在Document=%s 名称=%r"
                      % (U._ctype_name(e.ctype), e.area,
                         U._in_document(walker, e.ptr), e.name[:24]))
        else:
            print("→ _pick 选中：%s 面积=%d 名称=%r"
                  % (U._ctype_name(target.ctype), target.area, target.name[:24]))
    if walker:
        U._release(walker)


if __name__ == "__main__":
    main()
