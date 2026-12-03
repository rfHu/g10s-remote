"""置入输入框后的飘字提示：屏幕下方居中的一个小窗，说一句就走。

样式与时长按 docs/麦克风键置入输入框-开发方案.md 第七节：
  · WS_POPUP + 分层半透明 + 点击穿透 + 不激活 + 不进任务栏
  · 深灰药丸、白字、屏幕下方居中（距底约 15%），固定位置形成肌肉记忆
  · 显示 1.8 秒，300ms 淡出

为什么要单独开一个线程：窗口得有自己的 GetMessage 循环，而 bridge 的主线程
被键盘钩子和 Raw Input 循环占着，不能在那里等消息。调用方（焦点判定线程）
调用 show() 之后立刻返回，不等动画。

线程里把 DPI 感知设成 PER_MONITOR_AWARE_V2：bridge 本身不是 DPI 感知的，
若跟着进程走，高分屏上这张小卡片会被系统位图拉伸，字会糊。

任何一步失败都只写日志，不抛异常 —— 提示是锦上添花，绝不能因为它让录音出错。
"""

import ctypes
import threading
import time
from ctypes import wintypes

u32 = ctypes.WinDLL("user32", use_last_error=True)
g32 = ctypes.WinDLL("gdi32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ---------------------------------------------------------------- Win32 常量
WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008

SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
LWA_ALPHA = 0x00000002
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040

WM_PAINT = 0x000F
WM_TIMER = 0x0113
WM_APP = 0x8000
WM_APP_SHOW = WM_APP + 1
WM_APP_HIDE = WM_APP + 2

DT_LEFT = 0x0000
DT_CENTER = 0x0001
DT_VCENTER = 0x0004
DT_SINGLELINE = 0x0020
DT_CALCRECT = 0x0400
DT_NOPREFIX = 0x0800

TRANSPARENT = 1
NULL_PEN = 8
MONITOR_DEFAULTTONEAREST = 2
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4

# ---------------------------------------------------------------- 外观参数
ALPHA = 236                # 不透明度 0-255，太实会像系统弹窗
BG_COLOR = 0x2A2626        # COLORREF：反着写的 RGB(38,38,42)
FG_COLOR = 0xF2F2F2        # RGB(242,242,242)
FONT_NAME = "Microsoft YaHei UI"
FONT_PX = 16.0             # 96 DPI 下的字号
PAD_X = 22
PAD_Y = 13
HOLD_S = 1.8               # 停留
FADE_S = 0.3               # 淡出
TICK_MS = 20
BOTTOM_RATIO = 0.15        # 距屏幕底部约 15%


# ---------------------------------------------------------------- 结构体
class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MSG(ctypes.Structure):
    _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD), ("pt", POINT)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wintypes.HDC), ("fErase", wintypes.BOOL),
                ("rcPaint", RECT), ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT),
                ("rcWork", RECT), ("dwFlags", wintypes.DWORD)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)

# ---------------------------------------------------------------- 函数签名
# 一律写全 argtypes/restype：64 位下漏写会把指针截成 32 位，崩在莫名其妙的地址
u32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
u32.RegisterClassExW.restype = wintypes.WORD
u32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
u32.CreateWindowExW.restype = wintypes.HWND
u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u32.DefWindowProcW.restype = ctypes.c_ssize_t
u32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
u32.GetMessageW.restype = ctypes.c_int
u32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
u32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
u32.DispatchMessageW.restype = ctypes.c_ssize_t
u32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
u32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD]
u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                             ctypes.c_int, ctypes.c_int, wintypes.UINT]
u32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.BOOL]
g32.CreateRoundRectRgn.argtypes = [ctypes.c_int] * 6
g32.CreateRoundRectRgn.restype = wintypes.HANDLE
u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
u32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
u32.BeginPaint.restype = wintypes.HDC
u32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
u32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT), wintypes.BOOL]
u32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
u32.SetTimer.restype = ctypes.c_size_t
u32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
u32.GetForegroundWindow.restype = wintypes.HWND
u32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
u32.MonitorFromWindow.restype = wintypes.HANDLE
u32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
u32.GetDpiForWindow.argtypes = [wintypes.HWND]
u32.GetDpiForWindow.restype = wintypes.UINT
u32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
u32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p

g32.CreateCompatibleDC.argtypes = [wintypes.HDC]
g32.CreateCompatibleDC.restype = wintypes.HDC
g32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
g32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
g32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
g32.SelectObject.restype = wintypes.HGDIOBJ
g32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
g32.DeleteDC.argtypes = [wintypes.HDC]
g32.CreateSolidBrush.argtypes = [wintypes.DWORD]
g32.CreateSolidBrush.restype = wintypes.HBRUSH
g32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
g32.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
g32.CreateFontW.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                            ctypes.c_int, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
                            wintypes.DWORD, wintypes.LPCWSTR]
g32.CreateFontW.restype = wintypes.HFONT
g32.RoundRect.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, ctypes.c_int, ctypes.c_int]
u32.DrawTextW.argtypes = [wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int,
                          ctypes.POINTER(RECT), wintypes.UINT]
u32.DrawTextW.restype = ctypes.c_int
g32.GetStockObject.argtypes = [ctypes.c_int]
g32.GetStockObject.restype = wintypes.HGDIOBJ
g32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                       wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD]
k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
k32.GetModuleHandleW.restype = wintypes.HMODULE

SRCCOPY = 0x00CC0020

# ---------------------------------------------------------------- 状态
_lock = threading.Lock()
_hwnd = None
_ready = threading.Event()
_started = False
_log = lambda _m: None          # 由 set_logger 换成 bridge 的日志函数

_text = ""
_until = 0.0                    # 本次显示到什么时候
_alpha = ALPHA
_fading = False

# 渲染缓存：文字不变就不重画，WM_PAINT 只做一次 BitBlt
_cache = {"text": None, "w": 0, "h": 0, "dc": None, "bmp": None, "old": None}


def set_logger(fn):
    global _log
    _log = fn


def available():
    """窗口是否已经建好（第一次 show 之后才为真）。"""
    return _hwnd is not None and _ready.is_set()


# ---------------------------------------------------------------- 渲染
def _measure(hdc, text, font):
    old = g32.SelectObject(hdc, font)
    r = RECT(0, 0, 0, 0)
    u32.DrawTextW(hdc, text, -1, ctypes.byref(r),
                  DT_SINGLELINE | DT_CALCRECT | DT_NOPREFIX)
    g32.SelectObject(hdc, old)
    return max(1, r.right - r.left), max(1, r.bottom - r.top)


def _render(text):
    """把这一句画进一张离屏位图，返回 (w, h)；同时更新窗口尺寸与圆角。"""
    hdc_screen = u32.GetDC(None)
    if not hdc_screen:
        return 0, 0
    try:
        dpi = u32.GetDpiForWindow(_hwnd) or 96
        scale = dpi / 96.0
        font = g32.CreateFontW(-int(round(FONT_PX * scale)), 0, 0, 0, 400, 0, 0, 0,
                               1, 0, 0, 5, 0, FONT_NAME)   # CLEARTYPE_QUALITY=5
        if not font:
            return 0, 0
        try:
            probe = g32.CreateCompatibleDC(hdc_screen)
            g32.SelectObject(probe, font)
            tw, th = _measure(probe, text, font)
            g32.DeleteDC(probe)

            pad_x = int(round(PAD_X * scale))
            pad_y = int(round(PAD_Y * scale))
            w = tw + pad_x * 2
            h = th + pad_y * 2

            dc = g32.CreateCompatibleDC(hdc_screen)
            bmp = g32.CreateCompatibleBitmap(hdc_screen, w, h)
            old = g32.SelectObject(dc, bmp)

            bg = g32.CreateSolidBrush(BG_COLOR)
            pen = g32.GetStockObject(NULL_PEN)
            old_pen = g32.SelectObject(dc, pen)
            old_bg = g32.SelectObject(dc, bg)
            # 药丸形：圆角半径取高度的一半
            g32.RoundRect(dc, 0, 0, w, h, h, h)
            g32.SelectObject(dc, old_bg)
            g32.SelectObject(dc, old_pen)
            g32.DeleteObject(bg)

            g32.SetBkMode(dc, TRANSPARENT)
            g32.SetTextColor(dc, FG_COLOR)
            f_old = g32.SelectObject(dc, font)
            rc = RECT(0, 0, w, h)
            u32.DrawTextW(dc, text, -1, ctypes.byref(rc),
                          DT_SINGLELINE | DT_CENTER | DT_VCENTER | DT_NOPREFIX)
            g32.SelectObject(dc, f_old)

            _free_cache()
            _cache.update(text=text, w=w, h=h, dc=dc, bmp=bmp, old=old)
            return w, h
        finally:
            g32.DeleteObject(font)
    finally:
        u32.ReleaseDC(None, hdc_screen)


def _free_cache():
    if _cache["dc"]:
        g32.SelectObject(_cache["dc"], _cache["old"])
        g32.DeleteObject(_cache["bmp"])
        g32.DeleteDC(_cache["dc"])
        _cache.update(dc=None, bmp=None, old=None)


def _place(w, h):
    """放到前台窗口所在显示器的下方居中；固定位置才形成肌肉记忆。"""
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    mon = u32.MonitorFromWindow(u32.GetForegroundWindow(), MONITOR_DEFAULTTONEAREST)
    if not mon or not u32.GetMonitorInfoW(mon, ctypes.byref(mi)):
        return
    work = mi.rcWork
    sw = work.right - work.left
    sh = work.bottom - work.top
    x = work.left + (sw - w) // 2
    y = work.top + int(sh * (1.0 - BOTTOM_RATIO)) - h
    u32.SetWindowPos(_hwnd, wintypes.HWND(HWND_TOPMOST), int(x), int(y), w, h,
                     SWP_NOACTIVATE | SWP_SHOWWINDOW)


# ---------------------------------------------------------------- 窗口过程
def _on_show():
    global _alpha, _fading
    with _lock:
        text = _text
    w, h = _render(text)
    if not w:
        return
    rgn = g32.CreateRoundRectRgn(0, 0, w + 1, h + 1, h, h)
    u32.SetWindowRgn(_hwnd, rgn, True)      # 成功后 region 归系统所有，不能自己删
    _place(w, h)
    _alpha = ALPHA
    _fading = False
    u32.SetLayeredWindowAttributes(_hwnd, 0, _alpha, LWA_ALPHA)
    u32.InvalidateRect(_hwnd, None, True)
    u32.SetTimer(_hwnd, 1, TICK_MS, None)


def _on_tick():
    global _alpha, _fading
    now = time.time()
    if not _fading:
        if now < _until:
            return
        _fading = True
    step = int(round(ALPHA / (FADE_S * 1000.0 / TICK_MS)))
    _alpha = max(0, _alpha - max(1, step))
    if _alpha <= 0:
        u32.ShowWindow(_hwnd, SW_HIDE)
        u32.KillTimer(_hwnd, 1)
        _fading = False
        return
    u32.SetLayeredWindowAttributes(_hwnd, 0, _alpha, LWA_ALPHA)


def _wndproc(hwnd, msg, wparam, lparam):
    try:
        if msg == WM_APP_SHOW:
            _on_show()
            return 0
        if msg == WM_APP_HIDE:
            u32.ShowWindow(hwnd, SW_HIDE)
            u32.KillTimer(hwnd, 1)
            return 0
        if msg == WM_TIMER:
            _on_tick()
            return 0
        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            hdc = u32.BeginPaint(hwnd, ctypes.byref(ps))
            if hdc and _cache["dc"]:
                g32.BitBlt(hdc, 0, 0, _cache["w"], _cache["h"],
                           _cache["dc"], 0, 0, SRCCOPY)
            u32.EndPaint(hwnd, ctypes.byref(ps))
            return 0
    except Exception as e:                      # 窗口线程里绝不能把异常抛出去
        _log("[hint] 窗口过程出错 %r" % (e,))
    return u32.DefWindowProcW(hwnd, msg, wparam, lparam)


_PROC = WNDPROC(_wndproc)                       # 必须留引用，否则被回收后回调进野指针


# ---------------------------------------------------------------- 线程
def _thread_main():
    global _hwnd
    try:
        try:
            u32.SetThreadDpiAwarenessContext(
                ctypes.c_void_p(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2))
        except Exception:
            pass
        hinst = k32.GetModuleHandleW(None)
        cls = WNDCLASSEXW()
        cls.cbSize = ctypes.sizeof(WNDCLASSEXW)
        cls.lpfnWndProc = ctypes.cast(_PROC, ctypes.c_void_p)
        cls.hInstance = hinst
        cls.lpszClassName = "G10SRemotHintWnd"
        if not u32.RegisterClassExW(ctypes.byref(cls)):
            err = ctypes.get_last_error()
            if err != 1410:                     # 1410 = 类已注册
                raise OSError("RegisterClassExW 失败 %d" % err)
        hwnd = u32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST,
            "G10SRemotHintWnd", "G10S 提示", WS_POPUP,
            0, 0, 10, 10, None, None, hinst, None)
        if not hwnd:
            raise OSError("CreateWindowExW 失败 %d" % ctypes.get_last_error())
        _hwnd = hwnd
        _ready.set()

        m = MSG()
        while True:
            r = u32.GetMessageW(ctypes.byref(m), None, 0, 0)
            if r == 0 or r == -1:
                break
            u32.TranslateMessage(ctypes.byref(m))
            u32.DispatchMessageW(ctypes.byref(m))
    except Exception as e:
        _log("[hint] 提示窗口创建失败 %r（不影响录音）" % (e,))
        _ready.set()                            # 让调用方别一直等
    finally:
        _hwnd = None if not _ready.is_set() else _hwnd


def _ensure():
    global _started
    with _lock:
        if _started:
            return _hwnd is not None
        _started = True
    threading.Thread(target=_thread_main, name="hint-window", daemon=True).start()
    _ready.wait(1.0)
    return _hwnd is not None


# ---------------------------------------------------------------- 对外接口
def preload():
    """启动时先把窗口建好藏着，第一次要用时不付建窗口的时间。"""
    return _ensure()


def show(text, seconds=HOLD_S):
    """弹一句提示，立刻返回；已有提示则原地换字并重新计时。"""
    global _text, _until
    if not text:
        return False
    if not _ensure():
        return False
    with _lock:
        _text = text
        _until = time.time() + seconds
    u32.PostMessageW(_hwnd, WM_APP_SHOW, 0, 0)
    return True


def hide():
    """立刻收起（比如用户紧接着开始录音，那句「未开始录音」就过时了）。"""
    if _hwnd:
        u32.PostMessageW(_hwnd, WM_APP_HIDE, 0, 0)
