"""把光标送进前台窗口的输入框（UI Automation，ctypes 直调 COM）。

不引入任何第三方依赖：不需要 comtypes / pywin32 / uiautomation，
打包体积不变，PyInstaller 也不需要额外 hook。

对外只有三个函数：

    available()      UIA 在当前线程是否可用
    check_focus()    焦点是否已经在「可写的输入框」里 -> (FocusState, 说明)
    focus_input()    找输入框、把焦点放进去、插入点移到末尾 -> (ok, 说明)

两个函数都会阻塞几十到几百毫秒（跨进程 COM 调用）。
**必须放在后台线程调用**，不能直接跑在键盘钩子回调里：
低级钩子回调超过系统阈值会被 Windows 静默摘钩，整个程序从此失灵且没有任何提示。

探测依据见 docs/麦克风键置入输入框-开发方案.md 第八节，实测结论：
WorkBuddy / DeepSeek Harness / Edge(Chromium) 三者的输入框都是 Edit，
GetFocusedElement 都如实返回，SetFocus 都在 10ms 内真生效，不需要补真实点击。
"""

import ctypes
import os
import sys
import threading
import time
from ctypes import POINTER, byref, c_int, c_int64, c_ushort, c_void_p, c_wchar_p
from ctypes import wintypes

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
ole32 = ctypes.WinDLL("ole32")
oleaut32 = ctypes.WinDLL("oleaut32")

# 与 bridge.py 保持一致：给我们自己注入的事件打的标记。
# 钩子看到这个值会当作自己的事件跳过，避免「注入的点击反过来触发别的动作」。
MAGIC_EXTRA = 0x47475331      # "GGS1"

# 真实点击兜底：只有 SetFocus 确认失败才用（三款实测应用都用不到）。
# 关掉它可以让程序在任何情况下都不移动鼠标，代价是个别应用聚焦失败时只能放弃。
ALLOW_CLICK_FALLBACK = True


# ---------------------------------------------------------------- win32 签名
u32.GetForegroundWindow.restype = wintypes.HWND
u32.GetForegroundWindow.argtypes = ()
u32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, POINTER(wintypes.DWORD))
u32.GetWindowThreadProcessId.restype = wintypes.DWORD
u32.GetWindowRect.argtypes = (wintypes.HWND, POINTER(wintypes.RECT))
u32.GetWindowRect.restype = wintypes.BOOL
u32.IsWindow.argtypes = (wintypes.HWND,)
u32.IsWindow.restype = wintypes.BOOL
u32.GetCursorPos.argtypes = (POINTER(wintypes.POINT),)
u32.GetCursorPos.restype = wintypes.BOOL
u32.SetCursorPos.argtypes = (c_int, c_int)
u32.SetCursorPos.restype = wintypes.BOOL
u32.mouse_event.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                            wintypes.DWORD, ctypes.c_size_t)
u32.mouse_event.restype = None
u32.keybd_event.argtypes = (wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t)
u32.keybd_event.restype = None
u32.SetForegroundWindow.argtypes = (wintypes.HWND,)
u32.SetForegroundWindow.restype = wintypes.BOOL

k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
k32.OpenProcess.restype = wintypes.HANDLE
k32.CloseHandle.argtypes = (wintypes.HANDLE,)
k32.CloseHandle.restype = wintypes.BOOL
k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD,
                                           ctypes.c_wchar_p, POINTER(wintypes.DWORD))
k32.QueryFullProcessImageNameW.restype = wintypes.BOOL

oleaut32.SysFreeString.argtypes = (c_void_p,)
oleaut32.SysFreeString.restype = None
oleaut32.SafeArrayDestroy.argtypes = (c_void_p,)
oleaut32.SafeArrayDestroy.restype = ctypes.c_long


# ---------------------------------------------------------------- GUID
class GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


def _guid(text):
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

# c_long 的别名，不要写子类：ctypes 对内置标量作 restype 时直接返回 int，
# 子类会走构造路径返回原始字节，比较全部失效。
HRESULT = ctypes.c_long
RPC_E_CHANGED_MODE = -2147417850      # 0x80010106：该线程已被初始化为 STA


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
    """x64 上是 24 字节。只用到 vt 与低 64 位。"""
    _fields_ = [("vt", c_ushort), ("r1", c_ushort), ("r2", c_ushort), ("r3", c_ushort),
                ("val", c_int64), ("pad", c_int64)]


# ---------------------------------------------------------------- COM 调用
def _vcall(punk, index, restype, argtypes, *args):
    """按 vtable 下标调用 COM 方法（IUnknown 占 0/1/2，接口方法从 3 开始）。"""
    if not punk:
        return restype(-1)
    vtbl = ctypes.cast(punk, POINTER(POINTER(c_void_p)))[0]
    proto = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    return proto(vtbl[index])(punk, *args)


def _release(punk):
    if punk:
        _vcall(punk, 2, ctypes.c_ulong, [])


# IUIAutomation
UIA_CompareElements = 3
UIA_ElementFromHandle = 6
UIA_GetFocusedElement = 8
UIA_get_ControlViewWalker = 14

# IUIAutomationElement
E_SetFocus = 3
E_GetCurrentPropertyValue = 10
E_get_CurrentProcessId = 20
E_get_CurrentControlType = 21
E_get_CurrentName = 23
E_get_CurrentHasKeyboardFocus = 26
E_get_CurrentIsKeyboardFocusable = 27
E_get_CurrentIsEnabled = 28
E_get_CurrentIsPassword = 35
E_get_CurrentIsOffscreen = 38
E_get_CurrentBoundingRectangle = 43
E_GetCurrentPattern = 16

# IUIAutomationTreeWalker
W_GetParentElement = 3
W_GetFirstChildElement = 4
W_GetNextSiblingElement = 6

# IUIAutomationTextPattern
TP_get_DocumentRange = 7
TP_GetSelection = 5

# IUIAutomationTextRange
TR_Clone = 3
TR_CompareEndpoints = 5
TR_MoveEndpointByRange = 15
TR_Select = 16

# IUIAutomationTextRangeArray
TRA_get_Length = 3
TRA_GetElement = 4

# IUIAutomationTextRange 的端点
EP_START = 0
EP_END = 1

PID_IS_READONLY = 30046
CT_EDIT = 50004
CT_DOCUMENT = 50030
CT_WINDOW = 50000
PATTERN_TEXT = 10014

CTYPE_NAMES = {50000: "Window", 50004: "Edit", 50005: "Button", 50020: "Text",
               50026: "Group", 50030: "Document", 50033: "Pane", 50044: "TabItem"}


def _ctype_name(ct):
    return CTYPE_NAMES.get(ct, str(ct))


# ---------------------------------------------------------------- 日志
_logger = None


def set_logger(fn):
    """bridge 传入自己的 log()，让这里的失败原因进同一个日志文件。"""
    global _logger
    _logger = fn


def _log(msg):
    if _logger:
        try:
            _logger("[uia] " + msg)
        except Exception:
            pass


# ---------------------------------------------------------------- 按线程持有 UIA 对象
_tls = threading.local()


def _automation():
    """当前线程的 IUIAutomation 实例；拿不到返回 None。"""
    obj = getattr(_tls, "autom", None)
    if obj:
        return obj
    hr = ole32.CoInitializeEx(None, 0)          # COINIT_MULTITHREADED
    if not _ok(hr) and int(hr) != RPC_E_CHANGED_MODE:
        _log("CoInitializeEx 失败 0x%08X" % _hr_hex(hr))
        return None
    # RPC_E_CHANGED_MODE 说明该线程已经是 STA（比如跑在 GUI 线程里）。
    # 这种情况下不重新初始化，直接在已有套间里用即可。
    ptr = c_void_p()
    hr = ole32.CoCreateInstance(byref(CLSID_CUIAutomation), None, 1,
                                byref(IID_IUIAutomation), byref(ptr))
    if not _ok(hr) or not ptr.value:
        _log("CoCreateInstance(CUIAutomation) 失败 0x%08X" % _hr_hex(hr))
        return None
    _tls.autom = ptr.value
    return _tls.autom


def available():
    return _automation() is not None


# ---------------------------------------------------------------- 元素
class Elem:
    """IUIAutomationElement 的只读快照。"""

    __slots__ = ("ptr", "ctype", "name", "rect", "enabled", "offscreen", "focusable",
                 "focus", "password", "readonly", "pid", "text_pattern")

    def __init__(self, ptr):
        self.ptr = ptr
        r = wintypes.RECT()
        _vcall(ptr, E_get_CurrentBoundingRectangle, HRESULT, [POINTER(wintypes.RECT)], byref(r))
        self.rect = (r.left, r.top, max(0, r.right - r.left), max(0, r.bottom - r.top))

        ct = c_int(0)
        _vcall(ptr, E_get_CurrentControlType, HRESULT, [POINTER(c_int)], byref(ct))
        self.ctype = ct.value

        self.name = self._bstr(E_get_CurrentName)
        self.enabled = self._bool(E_get_CurrentIsEnabled)
        self.offscreen = self._bool(E_get_CurrentIsOffscreen)
        self.focusable = self._bool(E_get_CurrentIsKeyboardFocusable)
        self.focus = self._bool(E_get_CurrentHasKeyboardFocus)
        self.password = self._bool(E_get_CurrentIsPassword)

        pid = c_int(0)
        _vcall(ptr, E_get_CurrentProcessId, HRESULT, [POINTER(c_int)], byref(pid))
        self.pid = pid.value

        self.readonly = self._prop_bool(PID_IS_READONLY)
        self.text_pattern = self._has_pattern(PATTERN_TEXT)

    def _bstr(self, index):
        out = c_void_p()
        hr = _vcall(self.ptr, index, HRESULT, [POINTER(c_void_p)], byref(out))
        if not _ok(hr) or not out.value:
            return ""
        try:
            return ctypes.cast(out, c_wchar_p).value or ""
        finally:
            oleaut32.SysFreeString(out)

    def _bool(self, index):
        out = wintypes.BOOL(0)
        hr = _vcall(self.ptr, index, HRESULT, [POINTER(wintypes.BOOL)], byref(out))
        return bool(out.value) if _ok(hr) else None

    def _prop_bool(self, propid):
        v = VARIANT()
        hr = _vcall(self.ptr, E_GetCurrentPropertyValue, HRESULT,
                    [c_int, POINTER(VARIANT)], propid, byref(v))
        if not _ok(hr) or not v.vt:
            return None
        if v.vt == 11:      # VT_BOOL
            return bool(v.val & 0xFFFF)
        return None

    def _has_pattern(self, pattern_id):
        out = c_void_p()
        hr = _vcall(self.ptr, E_GetCurrentPattern, HRESULT, [c_int, POINTER(c_void_p)],
                    pattern_id, byref(out))
        if _ok(hr) and out.value:
            _release(out)
            return True
        return False

    @property
    def area(self):
        return self.rect[2] * self.rect[3]

    def contains(self, x, y):
        return (self.rect[0] <= x < self.rect[0] + self.rect[2] and
                self.rect[1] <= y < self.rect[1] + self.rect[3])

    def center(self):
        return (self.rect[0] + self.rect[2] // 2, self.rect[1] + self.rect[3] // 2)


def _window_pid(hwnd):
    pid = wintypes.DWORD(0)
    u32.GetWindowThreadProcessId(wintypes.HWND(hwnd), byref(pid))
    return pid.value


def _window_area(hwnd):
    r = wintypes.RECT()
    if not u32.GetWindowRect(wintypes.HWND(hwnd), byref(r)):
        return 0
    return max(0, r.right - r.left) * max(0, r.bottom - r.top)


def _element_from_handle(autom, hwnd):
    out = c_void_p()
    hr = _vcall(autom, UIA_ElementFromHandle, HRESULT,
                [wintypes.HWND, POINTER(c_void_p)], wintypes.HWND(hwnd), byref(out))
    return out.value if _ok(hr) and out.value else None


def _focused_element(autom):
    out = c_void_p()
    hr = _vcall(autom, UIA_GetFocusedElement, HRESULT, [POINTER(c_void_p)], byref(out))
    return out.value if _ok(hr) and out.value else None


def _control_view_walker(autom):
    w = c_void_p()
    hr = _vcall(autom, UIA_get_ControlViewWalker, HRESULT, [POINTER(c_void_p)], byref(w))
    return w.value if _ok(hr) and w.value else None


def _read_ctype(ptr):
    ct = c_int(0)
    _vcall(ptr, E_get_CurrentControlType, HRESULT, [POINTER(c_int)], byref(ct))
    return ct.value


def _walk(autom, root, limit=3000, max_depth=30):
    """ControlView 广度优先遍历，返回原始指针列表（调用方负责 Release）。

    不用 FindAll：它返回 SAFEARRAY，在 MTA 下解析容易踩到无效指针直接崩进程；
    TreeWalker 一次一个元素，慢一点但稳定，还能提前截断。
    """
    walker = _control_view_walker(autom)
    if not walker:
        return []
    items = []
    queue = [(root, 0)]
    try:
        while queue and len(items) < limit:
            cur, depth = queue.pop(0)
            if depth >= max_depth:
                continue
            child = c_void_p()
            hr = _vcall(walker, W_GetFirstChildElement, HRESULT,
                        [c_void_p, POINTER(c_void_p)], cur, byref(child))
            while _ok(hr) and child.value and len(items) < limit:
                _vcall(child.value, 1, ctypes.c_ulong, [])      # 自己持一份引用
                items.append(child.value)
                queue.append((child.value, depth + 1))
                nxt = c_void_p()
                hr = _vcall(walker, W_GetNextSiblingElement, HRESULT,
                            [c_void_p, POINTER(c_void_p)], child.value, byref(nxt))
                child = nxt
    finally:
        _release(walker)
    return items


def _in_document(walker, ptr, limit=12):
    """祖先链里有没有 Document —— 用来区分「网页内容里的输入框」和「应用自己的工具栏」。

    只读 ControlType，一级一次调用，不走 Elem（读全部属性太贵）。
    """
    cur = ptr
    _vcall(cur, 1, ctypes.c_ulong, [])          # AddRef，下面统一 Release
    try:
        for _ in range(limit):
            parent = c_void_p()
            hr = _vcall(walker, W_GetParentElement, HRESULT,
                        [c_void_p, POINTER(c_void_p)], cur, byref(parent))
            _release(cur)
            cur = parent.value if _ok(hr) else None
            if not cur:
                return False
            ct = _read_ctype(cur)
            if ct == CT_DOCUMENT:
                return True
            if ct == CT_WINDOW:
                return False
        return False
    finally:
        if cur:
            _release(cur)


# ---------------------------------------------------------------- 判定规则
def _rejection(e, win_area):
    """不能当输入框的原因；返回空列表表示合格。"""
    reasons = []
    if e.ctype == CT_EDIT:
        pass
    elif e.ctype == CT_DOCUMENT:
        # 整页正文本身也是可编辑的 Document，不排掉会把光标送进文章里
        if win_area and e.area * 5 >= win_area * 4:
            reasons.append("Document 占窗口 %.0f%%（当正文排除）" % (e.area * 100.0 / win_area))
    else:
        reasons.append("类型是 %s" % _ctype_name(e.ctype))
    if not e.enabled:
        reasons.append("IsEnabled 为假")
    if e.offscreen:
        reasons.append("IsOffscreen 为真")
    if e.password:
        reasons.append("密码框")
    if e.readonly:
        reasons.append("只读")
    if not e.focusable:
        reasons.append("不可聚焦")
    if e.area <= 0:
        reasons.append("面积为 0")
    return reasons


def _pick(cands, mouse, walker, has_page):
    """按「先分档、再离鼠标近、再优先有 TextPattern」排序取第一个。"""
    if not cands:
        return None
    mx, my = mouse
    scored = []
    for e in cands:
        if has_page:
            # 窗口里有整页正文 → 这是浏览器 / Electron，只认网页内容里的框，
            # 免得把光标送进 Chrome 的地址栏。
            tier = 0 if _in_document(walker, e.ptr) else 1
            if tier == 1:
                continue
        else:
            tier = 0
        inside = 0 if e.contains(mx, my) else 1
        cx, cy = e.center()
        dist = abs(cx - mx) + abs(cy - my)
        has_text = 0 if e.text_pattern else 1
        scored.append((tier, inside, dist, has_text, e.area, id(e), e))
    if not scored:
        return None
    scored.sort(key=lambda t: t[:5])
    return scored[0][-1]


# ---------------------------------------------------------------- 鼠标 / 键盘
def _cursor():
    p = wintypes.POINT()
    u32.GetCursorPos(byref(p))
    return (p.x, p.y)


def _click_center(e):
    """真实点击一次（只在 SetFocus 确认失败时用）。点击后把鼠标移回原处。"""
    old = _cursor()
    x, y = e.center()
    try:
        u32.SetCursorPos(x, y)
        time.sleep(0.02)
        u32.mouse_event(0x0002, 0, 0, 0, MAGIC_EXTRA)      # LEFTDOWN
        time.sleep(0.04)
        u32.mouse_event(0x0004, 0, 0, 0, MAGIC_EXTRA)      # LEFTUP
    finally:
        u32.SetCursorPos(old[0], old[1])
    return True


def _send_ctrl_end():
    """TextPattern 不可用时的兜底：注入 Ctrl+End。"""
    u32.keybd_event(0x11, 0, 0, MAGIC_EXTRA)               # Ctrl down
    time.sleep(0.01)
    u32.keybd_event(0x23, 0, 0, MAGIC_EXTRA)               # End down
    time.sleep(0.01)
    u32.keybd_event(0x23, 0, 0x0002, MAGIC_EXTRA)          # End up
    time.sleep(0.01)
    u32.keybd_event(0x11, 0, 0x0002, MAGIC_EXTRA)          # Ctrl up
    return True


# ---------------------------------------------------------------- 插入点移到末尾
def _text_pattern(e):
    out = c_void_p()
    hr = _vcall(e.ptr, E_GetCurrentPattern, HRESULT, [c_int, POINTER(c_void_p)],
                PATTERN_TEXT, byref(out))
    return out.value if _ok(hr) and out.value else None


def _document_range(pattern):
    out = c_void_p()
    hr = _vcall(pattern, TP_get_DocumentRange, HRESULT, [POINTER(c_void_p)], byref(out))
    return out.value if _ok(hr) and out.value else None


def _caret_at_end(pattern, doc_range):
    """当前选区是不是「空范围且停在文末」。

    返回 True / False / None：None 表示读不到选区（空输入框），无法判断，
    调用方应当按「未知」处理，不要当成失败。

    必须同时比起点和终点：只比终点的话，「整篇被选中」也会满足（起点 0、终点=文末），
    那种状态下语音上屏会把全文替换掉。
    """
    arr = c_void_p()
    hr = _vcall(pattern, TP_GetSelection, HRESULT, [POINTER(c_void_p)], byref(arr))
    if not _ok(hr) or not arr.value:
        return None
    try:
        n = c_int(0)
        _vcall(arr.value, TRA_get_Length, HRESULT, [POINTER(c_int)], byref(n))
        if n.value <= 0:
            return None
        r = c_void_p()
        hr = _vcall(arr.value, TRA_GetElement, HRESULT, [c_int, POINTER(c_void_p)], 0, byref(r))
        if not _ok(hr) or not r.value:
            return False
        try:
            at_end = False
            for ep in (EP_START, EP_END):
                cp = c_int(-1)
                hr = _vcall(r.value, TR_CompareEndpoints, HRESULT,
                            [c_int, c_void_p, c_int, POINTER(c_int)],
                            ep, doc_range, EP_END, byref(cp))
                if not _ok(hr) or cp.value != 0:
                    return False
                at_end = True
            return at_end
        finally:
            _release(r.value)
    finally:
        _release(arr.value)


def _caret_to_end(e):
    """把插入点移到文末。返回 (ok, 说明)。

    TextPattern 优先：纯接口调用，不注入按键，不受输入法干扰。
    失败才退回 Ctrl+End（注入给前台窗口的，不是给本程序的）。
    """
    pattern = _text_pattern(e)
    if not pattern:
        _send_ctrl_end()
        return True, "无 TextPattern，已注入 Ctrl+End"
    doc = None
    clone = None
    try:
        doc = _document_range(pattern)
        if not doc:
            _send_ctrl_end()
            return True, "取不到 DocumentRange，已注入 Ctrl+End"

        out = c_void_p()
        hr = _vcall(doc, TR_Clone, HRESULT, [POINTER(c_void_p)], byref(out))
        clone = out.value if _ok(hr) and out.value else None
        if not clone:
            _send_ctrl_end()
            return True, "Clone 失败，已注入 Ctrl+End"

        # 把克隆范围的起点挪到文档末尾 -> 得到一个停在文末的空范围
        _vcall(clone, TR_MoveEndpointByRange, HRESULT,
               [c_int, c_void_p, c_int], EP_START, doc, EP_END)
        cp = c_int(-1)
        hr = _vcall(clone, TR_CompareEndpoints, HRESULT,
                    [c_int, c_void_p, c_int, POINTER(c_int)],
                    EP_START, clone, EP_END, byref(cp))
        if not _ok(hr) or cp.value != 0:
            # 不是空范围就绝不 Select：否则会把整篇文字选中，
            # 接下来语音上屏可能直接把全文替换掉。
            return False, "范围不是空范围（cp=%d），已放弃" % cp.value

        hr = _vcall(clone, TR_Select, HRESULT, [])
        if not _ok(hr):
            _send_ctrl_end()
            return True, "Select 失败(0x%08X)，已注入 Ctrl+End" % _hr_hex(hr)

        # Chromium 把选区同步到渲染层有几十毫秒延迟，立刻读会读到旧状态。
        # 这里只等结果、不改变结论：最多 200ms，通常第一轮就为真。
        # 空输入框（没有选区）时读不到范围，返回 None —— 那是「无法确认」，不是失败。
        at_end = False
        unknown = False
        for _ in range(10):
            v = _caret_at_end(pattern, doc)
            if v is True:
                at_end = True
                break
            if v is None:
                unknown = True
                break
            time.sleep(0.02)
        if unknown:
            return True, "TextPattern 就位（空输入框，无法确认）"
        return True, "TextPattern 就位（文末确认=%s）" % at_end
    finally:
        if clone:
            _release(clone)
        if doc:
            _release(doc)
        _release(pattern)


# ---------------------------------------------------------------- 对外接口
class FocusState:
    IN = "in"            # 焦点已经在可写的输入框里 -> 直接录音
    OUT = "out"          # 明确不在 -> 试着把光标放进去
    UNKNOWN = "unknown"  # 查询本身失败 -> 调用方应当放行（直接录音），别折腾


def check_focus():
    """焦点是否在可写输入框里。返回 (FocusState, 说明)。"""
    autom = _automation()
    if not autom:
        return FocusState.UNKNOWN, "UIA 不可用"
    hwnd = u32.GetForegroundWindow()
    if not hwnd:
        return FocusState.OUT, "没有前台窗口"
    fg_pid = _window_pid(hwnd)
    ptr = _focused_element(autom)
    if not ptr:
        return FocusState.UNKNOWN, "GetFocusedElement 失败"
    try:
        e = Elem(ptr)
        if fg_pid and e.pid != fg_pid:
            return FocusState.OUT, "焦点属于别的进程（pid=%d）" % e.pid
        reasons = _rejection(e, _window_area(hwnd))
        if reasons:
            return FocusState.OUT, "%s：%s" % (_ctype_name(e.ctype), "; ".join(reasons))
        return FocusState.IN, "%s 面积=%d 名称=%r" % (_ctype_name(e.ctype), e.area, e.name[:24])
    finally:
        _release(ptr)


def focus_input():
    """把光标送进前台窗口的输入框，并把插入点移到文末。返回 (ok, 说明)。"""
    autom = _automation()
    if not autom:
        return False, "UIA 不可用"
    hwnd = u32.GetForegroundWindow()
    if not hwnd:
        return False, "没有前台窗口"
    win_area = _window_area(hwnd)
    win = _element_from_handle(autom, hwnd)
    if not win:
        return False, "取不到窗口元素（可能刚关闭）"

    raw = []
    elems = []
    walker = None
    try:
        t0 = time.time()
        raw = _walk(autom, win)
        # 只给 Edit / Document 建快照，别的一个字节都不读 —— 一个 Elem 要十几次跨进程调用
        for p in raw:
            if _read_ctype(p) in (CT_EDIT, CT_DOCUMENT):
                elems.append(Elem(p))
            else:
                _release(p)
        cost = (time.time() - t0) * 1000

        has_page = any(e.ctype == CT_DOCUMENT and win_area and e.area * 5 >= win_area * 4
                       for e in elems)
        cands = [e for e in elems if not _rejection(e, win_area)]
        _log("遍历 %d 个控件 / %d 个候选 / %d 个合格 / 网页模式=%s / %.0f ms"
             % (len(raw), len(elems), len(cands), has_page, cost))
        if not cands:
            # 把前几个被拒的原因写进日志：下次「按了没反应」能直接看出卡在哪一条
            for e in elems[:5]:
                _log("  不可用 %s 面积=%d：%s"
                     % (_ctype_name(e.ctype), e.area, "; ".join(_rejection(e, win_area))))
            return False, "这个窗口没有可输入的框"

        walker = _control_view_walker(autom)
        target = _pick(cands, _cursor(), walker, has_page) if walker else None
        if target is None:
            return False, "候选都被分档规则排除了"

        hr = _vcall(target.ptr, E_SetFocus, HRESULT, [])
        if not _ok(hr):
            return False, "SetFocus 失败 0x%08X" % _hr_hex(hr)

        # 实测 10ms 内就生效，这里给到 150ms 是为了慢机器和首次建树
        focused = False
        for _ in range(15):
            time.sleep(0.01)
            got = wintypes.BOOL(0)
            _vcall(target.ptr, E_get_CurrentHasKeyboardFocus, HRESULT,
                   [POINTER(wintypes.BOOL)], byref(got))
            if got.value:
                focused = True
                break

        if not focused:
            if not ALLOW_CLICK_FALLBACK:
                _log("SetFocus 未生效且点击兜底已关闭，放弃")
                return False, "SetFocus 未生效（该应用需要真实点击）"
            _log("SetFocus 未生效，补一次真实点击")
            _click_center(target)
            for _ in range(15):
                time.sleep(0.01)
                got = wintypes.BOOL(0)
                _vcall(target.ptr, E_get_CurrentHasKeyboardFocus, HRESULT,
                       [POINTER(wintypes.BOOL)], byref(got))
                if got.value:
                    focused = True
                    break
            if not focused:
                return False, "点击后焦点仍未进入"

        ok, why = _caret_to_end(target)
        return True, "%s（%s · %s · 面积 %d）" % (
            why, _ctype_name(target.ctype), target.name[:20], target.area)
    finally:
        for e in elems:
            _release(e.ptr)
        if win:
            _release(win)
        if walker:
            _release(walker)


# ---------------------------------------------------------------- 自测
def _main(argv):
    def out(msg):
        print(msg)
    set_logger(out)

    if "--hwnd" in argv:
        i = argv.index("--hwnd")
        hwnd = int(argv[i + 1], 0)
        u32.SetForegroundWindow(wintypes.HWND(hwnd))
        time.sleep(0.4)

    fg = u32.GetForegroundWindow()
    pid = _window_pid(fg)
    h = k32.OpenProcess(0x1000, False, pid)
    name = "?"
    if h:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        if k32.QueryFullProcessImageNameW(h, 0, buf, byref(size)):
            name = os.path.basename(buf.value)
        k32.CloseHandle(h)
    print("前台：%s  pid=%d  hwnd=0x%08X" % (name, pid, fg))

    state, why = check_focus()
    print("check_focus -> %s（%s）" % (state, why))

    if "--focus" in argv:
        t0 = time.time()
        ok, why = focus_input()
        print("focus_input -> %s（%s） 耗时 %.0f ms" % (ok, why, (time.time() - t0) * 1000))
        time.sleep(0.3)
        state, why = check_focus()
        print("聚焦后 check_focus -> %s（%s）" % (state, why))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
