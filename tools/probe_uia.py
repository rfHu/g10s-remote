"""只读探测前台窗口的 UI Automation 结构，回答开发方案第五节的五个问题。

  1. 输入框在辅助功能树里是 Edit 还是 Document？面积占窗口多少？
  2. 焦点确实在输入框里时，GetFocusedElement 返回什么？
  3. 焦点在正文里时，返回什么？
  4. SetFocus 之后 HasKeyboardFocus 是真还是假（Chromium 的假聚焦）？
  5. 候选的祖先链里有没有 Document（网页内 / 应用界面 的分档依据）？

默认纯只读：只枚举、只读属性，不改焦点、不点击、不注入任何键。
加 --test-focus 才会对最佳候选调一次 SetFocus（会移走焦点，需要手动点回）。

用法：
    python tools/probe_uia.py                  # 只读，跑一次
    python tools/probe_uia.py --test-focus     # 额外试一次 SetFocus
    python tools/probe_uia.py --hwnd 0x1A2B3C  # 指定窗口，默认取前台窗口
    python tools/probe_uia.py --all            # 连 Text / Group 等节点一起列

需要跑两次做对比：一次焦点在输入框里，一次焦点在正文里。
"""

import argparse
import ctypes
import os
import sys
import time
from ctypes import POINTER, byref, c_int, c_int64, c_ushort, c_void_p, c_wchar_p
from ctypes import wintypes

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32")
oleaut32 = ctypes.WinDLL("oleaut32")

# ---- 必须显式声明签名 ----
# 不声明时 ctypes 默认按 C int 传参，64 位指针会被截断成 32 位，
# 表现为「小数据量时偶发正常、数据一多就 access violation」。
oleaut32.SafeArrayGetLBound.argtypes = (c_void_p, ctypes.c_uint, POINTER(ctypes.c_long))
oleaut32.SafeArrayGetLBound.restype = ctypes.c_long
oleaut32.SafeArrayGetUBound.argtypes = (c_void_p, ctypes.c_uint, POINTER(ctypes.c_long))
oleaut32.SafeArrayGetUBound.restype = ctypes.c_long
oleaut32.SafeArrayAccessData.argtypes = (c_void_p, POINTER(c_void_p))
oleaut32.SafeArrayAccessData.restype = ctypes.c_long
oleaut32.SafeArrayUnaccessData.argtypes = (c_void_p,)
oleaut32.SafeArrayUnaccessData.restype = ctypes.c_long
oleaut32.SafeArrayDestroy.argtypes = (c_void_p,)
oleaut32.SafeArrayDestroy.restype = ctypes.c_long
oleaut32.SysFreeString.argtypes = (c_void_p,)
oleaut32.SysFreeString.restype = None

u32.GetWindowTextW.argtypes = (wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int)
u32.GetWindowTextW.restype = ctypes.c_int
u32.GetWindowRect.argtypes = (wintypes.HWND, POINTER(wintypes.RECT))
u32.GetWindowRect.restype = wintypes.BOOL
u32.GetForegroundWindow.restype = wintypes.HWND
u32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, POINTER(wintypes.DWORD))
u32.GetWindowThreadProcessId.restype = wintypes.DWORD

k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
k32.OpenProcess.restype = wintypes.HANDLE
k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD,
                                           ctypes.c_wchar_p, POINTER(wintypes.DWORD))
k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
k32.CloseHandle.argtypes = (wintypes.HANDLE,)
k32.CloseHandle.restype = wintypes.BOOL

# ---------------- GUID ----------------
class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def _guid(text):
    """从 "{FFFFFFFF-FFFF-FFFF-FFFF-FFFFFFFFFFFF}" 构造 GUID。"""
    s = text.strip("{}").replace("-", "")
    g = GUID()
    g.Data1 = int(s[0:8], 16)
    g.Data2 = int(s[8:12], 16)
    g.Data3 = int(s[12:16], 16)
    for i in range(8):
        g.Data4[i] = int(s[16 + i * 2:18 + i * 2], 16)
    return g


CLSID_CUIAutomation = _guid("FF48DBA4-60EF-4201-AA87-54103EEF594E")
IID_IUIAutomation = _guid("30CBE57D-D9D0-452A-AB13-7AC5AC4825EE")

# ---------------- HRESULT / VARIANT ----------------
# 用 c_long 的别名而不是子类：ctypes 对内置标量类型作 restype 时直接返回 Python int，
# 子类会走构造路径、返回原始字节，导致比较失效。
HRESULT = ctypes.c_long


def _ok(hr):
    try:
        return int(hr) >= 0
    except (TypeError, ValueError):
        return False


def _hr_hex(hr):
    try:
        return int(hr) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return 0


class VARIANT(ctypes.Structure):
    """x64 上是 24 字节：8 字节头 + 16 字节 union。只用到 vt 与低 64 位。"""
    _fields_ = [("vt", c_ushort), ("r1", c_ushort), ("r2", c_ushort), ("r3", c_ushort),
                ("val", c_int64), ("pad", c_int64)]


class SAFEARRAY(ctypes.Structure):
    _fields_ = [("cDims", c_ushort), ("fFeatures", c_ushort), ("cbElements", ctypes.c_ulong),
                ("cLocks", ctypes.c_ulong), ("pvData", c_void_p),
                ("rgsabound", ctypes.c_ulong * 2)]


# ---------------- COM 调用 ----------------
def vcall(punk, index, restype, argtypes, *args):
    """按 vtable 下标调用 COM 方法（IUnknown 占 0/1/2，接口方法从 3 开始）。"""
    if not punk:
        return restype(-1)
    vtbl = ctypes.cast(punk, POINTER(POINTER(c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    return proto(vtbl[index])(punk, *args)


def release(punk):
    if punk:
        vcall(punk, 2, ctypes.c_ulong, [])


# IUIAutomation
UIA_CompareElements = 3
UIA_GetRootElement = 5
UIA_ElementFromHandle = 6
UIA_GetFocusedElement = 8
UIA_get_ControlViewWalker = 14
UIA_get_ControlViewCondition = 18

# IUIAutomationElement
E_SetFocus = 3
E_FindAll = 6
E_GetCurrentPropertyValue = 10
E_get_CurrentProcessId = 20
E_get_CurrentControlType = 21
E_get_CurrentName = 23
E_get_CurrentHasKeyboardFocus = 26
E_get_CurrentIsKeyboardFocusable = 27
E_get_CurrentIsEnabled = 28
E_get_CurrentClassName = 30
E_get_CurrentIsPassword = 35
E_get_CurrentIsOffscreen = 38
E_get_CurrentFrameworkId = 40
E_get_CurrentBoundingRectangle = 43
E_GetCurrentPattern = 16  # 序号 14

# IUIAutomationTreeWalker
W_GetParentElement = 3
W_GetFirstChildElement = 4
W_GetNextSiblingElement = 6

# 属性 / 类型 / 模式 ID
PID_IS_READONLY = 30046
CT_EDIT = 50004
CT_DOCUMENT = 50030
CT_TEXT = 50020
CT_GROUP = 50026
CT_PANE = 50033
CT_WINDOW = 50000
PATTERN_TEXT = 10014

CTYPE_NAMES = {
    50000: "Window", 50001: "Pane?", 50002: "?",
    50004: "Edit", 50005: "Button", 50007: "ComboBox", 50008: "CheckBox",
    50009: "Hyperlink", 50012: "List", 50013: "ListItem", 50015: "MenuBar",
    50017: "MenuItem", 50020: "Text", 50021: "ToolBar", 50022: "ToolTip",
    50023: "Tree", 50024: "TreeItem", 50025: "Custom", 50026: "Group",
    50027: "Thumb", 50028: "DataGrid", 50029: "DataItem", 50030: "Document",
    50031: "SplitButton", 50032: "Window?", 50033: "Pane", 50034: "Header",
    50035: "HeaderItem", 50036: "Table", 50038: "Separator", 50039: "ScrollBar",
    50040: "ScrollBar?", 50041: "StatusBar", 50043: "Tab", 50044: "TabItem",
    50045: "Text?",
}


def ctype_name(ct):
    return CTYPE_NAMES.get(ct, str(ct))


# ---------------- 元素读取 ----------------
class Elem:
    """IUIAutomationElement 的只读快照。"""

    __slots__ = ("ptr", "ctype", "name", "cls", "rect", "enabled", "offscreen",
                 "focusable", "focus", "password", "readonly", "pid", "fw", "text_pattern")

    def __init__(self, ptr):
        self.ptr = ptr
        r = wintypes.RECT()
        vcall(ptr, E_get_CurrentBoundingRectangle, HRESULT, [POINTER(wintypes.RECT)], byref(r))
        self.rect = (r.left, r.top, max(0, r.right - r.left), max(0, r.bottom - r.top))

        self.ctype = ctypes.c_int(0)
        vcall(ptr, E_get_CurrentControlType, HRESULT, [POINTER(c_int)], byref(self.ctype))
        self.ctype = self.ctype.value

        self.name = self._bstr(E_get_CurrentName)
        self.cls = self._bstr(E_get_CurrentClassName)

        self.enabled = self._bool(E_get_CurrentIsEnabled)
        self.offscreen = self._bool(E_get_CurrentIsOffscreen)
        self.focusable = self._bool(E_get_CurrentIsKeyboardFocusable)
        self.focus = self._bool(E_get_CurrentHasKeyboardFocus)
        self.password = self._bool(E_get_CurrentIsPassword)

        pid = c_int(0)
        vcall(ptr, E_get_CurrentProcessId, HRESULT, [POINTER(c_int)], byref(pid))
        self.pid = pid.value

        self.readonly = self._prop_bool(PID_IS_READONLY)
        self.text_pattern = self._has_pattern(PATTERN_TEXT)
        self.fw = self._bstr(E_get_CurrentFrameworkId)

    def _bstr(self, index):
        out = c_void_p()
        hr = vcall(self.ptr, index, HRESULT, [POINTER(c_void_p)], byref(out))
        if not _ok(hr) or not out.value:
            return ""
        try:
            return ctypes.cast(out, c_wchar_p).value or ""
        finally:
            oleaut32.SysFreeString(out)

    def _bool(self, index):
        out = wintypes.BOOL(0)
        hr = vcall(self.ptr, index, HRESULT, [POINTER(wintypes.BOOL)], byref(out))
        return bool(out.value) if _ok(hr) else None

    def _prop_bool(self, propid):
        v = VARIANT()
        hr = vcall(self.ptr, E_GetCurrentPropertyValue, HRESULT,
                   [c_int, POINTER(VARIANT)], propid, byref(v))
        if not _ok(hr) or not v.vt:
            return None
        if v.vt == 11:  # VT_BOOL
            return bool(v.val & 0xFFFF)
        return None

    def _has_pattern(self, pattern_id):
        out = c_void_p()
        hr = vcall(self.ptr, E_GetCurrentPattern, HRESULT, [c_int, POINTER(c_void_p)],
                   pattern_id, byref(out))
        if _ok(hr) and out.value:
            release(out)
            return True
        return False

    @property
    def area(self):
        return self.rect[2] * self.rect[3]

    def __del__(self):
        # 由调用方统一 Release，这里不重复处理
        pass


def element_from_handle(autom, hwnd):
    out = c_void_p()
    hr = vcall(autom, UIA_ElementFromHandle, HRESULT, [wintypes.HWND, POINTER(c_void_p)],
               wintypes.HWND(hwnd), byref(out))
    return out.value if _ok(hr) else None


def focused_element(autom):
    out = c_void_p()
    hr = vcall(autom, UIA_GetFocusedElement, HRESULT, [POINTER(c_void_p)], byref(out))
    return out.value if _ok(hr) else None


def find_descendants(autom, elem, condition=None, limit=3000, max_depth=30):
    """用 TreeWalker 广度优先遍历后代。

    不用 FindAll：它返回 SAFEARRAY，在 MTA 下解析容易踩到无效指针直接崩溃；
    TreeWalker 一次一个元素，慢一些但稳定，而且能提前截断。
    """
    if isinstance(elem, Elem):
        elem = elem.ptr
    walker = c_void_p()
    hr = vcall(autom, UIA_get_ControlViewWalker, HRESULT, [POINTER(c_void_p)], byref(walker))
    if not _ok(hr) or not walker.value:
        return []
    items = []
    queue = [(elem, 0)]
    while queue and len(items) < limit:
        cur, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        child = c_void_p()
        hr = vcall(walker.value, W_GetFirstChildElement, HRESULT,
                   [c_void_p, POINTER(c_void_p)], cur, byref(child))
        while _ok(hr) and child.value and len(items) < limit:
            vcall(child.value, 1, ctypes.c_ulong, [])  # 自己持一份引用
            items.append(child.value)
            queue.append((child.value, depth + 1))
            nxt = c_void_p()
            hr = vcall(walker.value, W_GetNextSiblingElement, HRESULT,
                       [c_void_p, POINTER(c_void_p)], child.value, byref(nxt))
            child = nxt
    release(walker.value)
    return items


def ancestors(autom, elem, limit=10):
    """沿 Control View 往上走，返回 [(ctrltype, name, cls, area, is_document)]。"""
    walker = c_void_p()
    hr = vcall(autom, UIA_get_ControlViewWalker, HRESULT, [POINTER(c_void_p)], byref(walker))
    if not _ok(hr) or not walker.value:
        return []
    chain = []
    cur = elem.ptr if isinstance(elem, Elem) else elem
    vcall(cur, 1, ctypes.c_ulong, [])  # AddRef
    for _ in range(limit):
        nxt = c_void_p()
        hr = vcall(walker.value, W_GetParentElement, HRESULT,
                   [c_void_p, POINTER(c_void_p)], cur, byref(nxt))
        release(cur)
        if not _ok(hr) or not nxt.value:
            break
        cur = nxt.value
        e = Elem(cur)
        chain.append((e.ctype, e.name, e.cls, e.area))
        if e.ctype == CT_WINDOW:
            break
    if cur:
        release(cur)
    release(walker.value)
    return chain


def has_document_ancestor(autom, elem):
    for ct, _n, _c, _a in ancestors(autom, elem, limit=12):
        if ct == CT_DOCUMENT:
            return True
    return False


# ---------------- 判定（与开发方案第四节一致）----------------
def verdict(e, win_area):
    """返回 (结论, 原因列表)。"""
    problems = []
    if e.ctype not in (CT_EDIT, CT_DOCUMENT):
        problems.append("类型不是 Edit/Document（是 %s）" % ctype_name(e.ctype))
    if not e.enabled:
        problems.append("IsEnabled 为假")
    if e.offscreen:
        problems.append("IsOffscreen 为真")
    if e.password:
        problems.append("IsPassword 为真")
    if e.readonly:
        problems.append("IsReadOnly 为真")
    if e.ctype == CT_DOCUMENT and win_area and e.area * 5 >= win_area * 4:
        problems.append("Document 面积 ≥ 窗口 4/5（会被当正文排除）")
    return ("在框里" if not problems else "不在框里"), problems


# ---------------- 输出 ----------------
def fmt_area(px):
    return "{:,}".format(px)


def window_info(hwnd):
    buf = ctypes.create_unicode_buffer(512)
    u32.GetWindowTextW(wintypes.HWND(hwnd), buf, 512)
    title = buf.value
    pid = wintypes.DWORD(0)
    u32.GetWindowThreadProcessId(wintypes.HWND(hwnd), byref(pid))
    name = "?"
    h = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        pbuf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if k32.QueryFullProcessImageNameW(h, 0, pbuf, byref(size)):
            name = os.path.basename(pbuf.value)
        k32.CloseHandle(h)
    r = wintypes.RECT()
    u32.GetWindowRect(wintypes.HWND(hwnd), byref(r))
    rect = (r.left, r.top, r.right - r.left, r.bottom - r.top)
    return {"hwnd": hwnd, "title": title, "pid": pid.value, "proc": name, "rect": rect}


def dump_elem(tag, e, win_area, autom, show_chain=True):
    out = []
    pct = (e.area / win_area * 100) if win_area else 0
    out.append("[%s] 类型=%s(%d)  面积=%s (占窗口 %.1f%%)  位置=(%d,%d) 尺寸=%dx%d"
               % (tag, ctype_name(e.ctype), e.ctype, fmt_area(e.area), pct,
                  e.rect[0], e.rect[1], e.rect[2], e.rect[3]))
    out.append("      名称=%r  类名=%r  框架=%s  pid=%d"
               % (e.name[:60], e.cls, e.fw, e.pid))
    out.append("      enabled=%s offscreen=%s focusable=%s hasFocus=%s password=%s readonly=%s TextPattern=%s"
               % (e.enabled, e.offscreen, e.focusable, e.focus, e.password, e.readonly, e.text_pattern))
    if show_chain:
        chain = ancestors(autom, e)
        out.append("      祖先链（含 Document: %s）:" % ("是" if any(c[0] == CT_DOCUMENT for c in chain) else "否"))
        for i, (ct, nm, cl, ar) in enumerate(chain, 1):
            out.append("        %2d. %-10s 面积=%-12s 类名=%-32s 名称=%r"
                       % (i, ctype_name(ct), fmt_area(ar), cl[:32], nm[:40]))
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hwnd", type=lambda s: int(s, 0), default=0)
    ap.add_argument("--test-focus", action="store_true")
    ap.add_argument("--all", action="store_true", help="连 Text/Group 等节点一起列出")
    ap.add_argument("--limit", type=int, default=32)
    args = ap.parse_args()

    ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    autom = c_void_p()
    hr = ole32.CoCreateInstance(byref(CLSID_CUIAutomation), None, 1,
                                byref(IID_IUIAutomation), byref(autom))
    if not _ok(hr) or not autom.value:
        print("CoCreateInstance 失败 hr=0x%08X" % _hr_hex(hr))
        return 1

    hwnd = args.hwnd or u32.GetForegroundWindow()
    if not hwnd:
        print("没有前台窗口")
        return 1
    info = window_info(hwnd)
    win_area = info["rect"][2] * info["rect"][3]

    lines = []
    lines.append("=" * 78)
    lines.append("探测时间 %s" % time.strftime("%Y-%m-%d %H:%M:%S"))
    lines.append("前台窗口 hwnd=0x%08X  进程=%s  pid=%d" % (hwnd, info["proc"], info["pid"]))
    lines.append("窗口标题 %r" % info["title"])
    lines.append("窗口矩形 (%d,%d) %dx%d  面积=%s"
                 % (info["rect"][0], info["rect"][1], info["rect"][2], info["rect"][3],
                    fmt_area(win_area)))

    win = element_from_handle(autom, hwnd)
    if not win:
        print("ElementFromHandle 失败，窗口可能已关闭")
        return 1
    win_elem = Elem(win)

    # ---- 1. 焦点元素 ----
    lines.append("")
    lines.append("--- 1. 焦点元素 GetFocusedElement ---")
    fptr = None
    for attempt in range(3):
        fptr = focused_element(autom)
        if fptr:
            break
        time.sleep(0.25)
    if not fptr:
        lines.append("拿不到焦点元素（可能树未建好，或焦点在别的桌面）")
    else:
        fe = Elem(fptr)
        lines.append(dump_elem("焦点", fe, win_area, autom))
        v, problems = verdict(fe, win_area)
        # 焦点元素是否就是窗口本身（说明焦点在窗口层面，不是控件）
        same = wintypes.BOOL(0)
        vcall(autom, UIA_CompareElements, HRESULT,
              [c_void_p, c_void_p, POINTER(wintypes.BOOL)], fptr, win, byref(same))
        if same.value:
            lines.append("      注意：焦点元素 == 窗口本身（焦点没有落到任何控件上）")
        lines.append("      判定：%s%s" % (v, ("  原因: " + "; ".join(problems)) if problems else ""))
        release(fptr)

    # ---- 2. 候选 ----
    lines.append("")
    lines.append("--- 2. 窗口内候选（%s）---" % ("全部控件" if args.all else "Edit / Document"))
    t0 = time.time()
    raw = []
    for attempt in range(3):
        raw = find_descendants(autom, win)
        if raw:
            break
        time.sleep(0.25)
    cost = (time.time() - t0) * 1000
    lines.append("整棵树共 %d 个控件，遍历耗时 %.0f ms" % (len(raw), cost))

    cands = []
    for p in raw:
        e = Elem(p)
        if args.all or e.ctype in (CT_EDIT, CT_DOCUMENT):
            cands.append(e)
        else:
            release(p)

    if not cands:
        lines.append("没有候选。若这次焦点在输入框里，说明输入框没被暴露成 Edit/Document。")
    else:
        # 按视觉位置排序，便于对照
        cands.sort(key=lambda e: (e.rect[1], e.rect[0]))
        head = ("%3s %-9s %-11s %-6s %-14s %-5s %-5s %-6s %-4s %-5s %-5s %-6s %s"
                % ("#", "类型", "面积", "占窗口", "位置", "聚焦", "可聚焦", "只读", "离屏", "密码",
                   "Text", "在Doc", "名称"))
        lines.append(head)
        lines.append("-" * len(head))
        shown = cands[:args.limit]
        for i, e in enumerate(shown, 1):
            pct = (e.area / win_area * 100) if win_area else 0
            in_doc = has_document_ancestor(autom, e)
            lines.append("%3d %-9s %-11s %5.1f%% (%5d,%5d) %-5s %-5s %-6s %-4s %-5s %-5s %-6s %s"
                         % (i, ctype_name(e.ctype), fmt_area(e.area), pct, e.rect[0], e.rect[1],
                            "Y" if e.focus else "-", "Y" if e.focusable else "-",
                            "Y" if e.readonly else "-", "Y" if e.offscreen else "-",
                            "Y" if e.password else "-", "Y" if e.text_pattern else "-",
                            "Y" if in_doc else "-", e.name[:26]))

        # 每个候选按判定规则过一遍
        lines.append("")
        lines.append("--- 3. 候选照判定规则过一遍 ---")
        for i, e in enumerate(shown, 1):
            v, problems = verdict(e, win_area)
            mark = "✓" if v == "在框里" else "✗"
            lines.append("%s #%d %s %s%s" % (mark, i, ctype_name(e.ctype),
                                             v, ("（" + "; ".join(problems) + "）") if problems else ""))

        # ---- 4. SetFocus 真伪 ----
        if args.test_focus:
            lines.append("")
            lines.append("--- 4. SetFocus 真伪测试 ---")
            target = None
            for e in shown:
                if e.ctype in (CT_EDIT, CT_DOCUMENT) and verdict(e, win_area)[0] == "在框里":
                    target = e
                    break
            if target is None:
                lines.append("没有合格的候选，跳过")
            else:
                lines.append("目标：#%s 面积=%s 名称=%r"
                             % (ctype_name(target.ctype), fmt_area(target.area), target.name[:40]))
                before = focused_element(autom)
                hr = vcall(target.ptr, E_SetFocus, HRESULT, [])
                lines.append("SetFocus 返回 hr=0x%08X" % _hr_hex(hr))
                time.sleep(0.40)
                state = wintypes.BOOL(0)
                vcall(target.ptr, E_get_CurrentHasKeyboardFocus, HRESULT,
                      [POINTER(wintypes.BOOL)], byref(state))
                lines.append("目标自身 HasKeyboardFocus = %s" % bool(state.value))
                after = focused_element(autom)
                if after:
                    same = wintypes.BOOL(0)
                    vcall(autom, UIA_CompareElements, HRESULT,
                          [c_void_p, c_void_p, POINTER(wintypes.BOOL)], after, target.ptr, byref(same))
                    lines.append("GetFocusedElement 是否等于目标 = %s" % bool(same.value))
                    if not same.value:
                        ae = Elem(after)
                        lines.append("  实际焦点：类型=%s 面积=%s 名称=%r"
                                     % (ctype_name(ae.ctype), fmt_area(ae.area), ae.name[:40]))
                    release(after)
                else:
                    lines.append("GetFocusedElement 拿不到元素")
                if before:
                    release(before)
                lines.append("结论：%s" % ("真聚焦（可省掉真实点击）" if state.value
                                           else "假聚焦（必须补真实点击）"))

    for e in cands:
        release(e.ptr)
    release(win)

    text = "\n".join(lines)
    print(text)
    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "probe_uia_out.txt")
    out = os.path.abspath(out)
    try:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
        print("\n（以上内容已写入 %s）" % out)
    except OSError as exc:
        print("\n写入文件失败：%s" % exc)
    return 0


if __name__ == "__main__":
    sys.exit(main())
