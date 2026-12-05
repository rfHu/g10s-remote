"""音量键时序探针 v2（临时，测完删除）。

相比 v1，同时接三条通道，用来定位「为什么收不到」：
  1. Raw Input 消费者页 0x00E9 / 0x00EA（音量键报文）
  2. Raw Input 鼠标页，作为「注册到底有没有生效」的对照
  3. 低级键盘钩子，看音量键生成的 VK 0xAF / 0xAE

对每条音量事件，都记录「到达那一刻」的主音量，并在 20/40/60/90/120/200ms
各读一次。用来判断变化前的原值能不能抓到。

用法：python tools/volprobe2.py 180 20   # 等第一下最多 180 秒，采集 20 秒
"""

import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading
import time

ole32 = ctypes.WinDLL("ole32")
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

HRESULT = ctypes.c_long
CLSCTX_ALL = 0x17
COINIT_MULTITHREADED = 0x0

WM_INPUT = 0x00FF
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105

RID_INPUT = 0x10000003
RIDI_INPUT = 0x10000001
RIM_TYPEMOUSE = 0
RIM_TYPEHID = 2
RIDEV_INPUTSINK = 0x00000100
WH_KEYBOARD_LL = 13

USAGE_VOL_UP = 0x00E9
USAGE_VOL_DOWN = 0x00EA

LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "volprobe2.log")
_LOG_LOCK = threading.Lock()
_LOG_FH = None
T0 = time.perf_counter()


def emit(line):
    with _LOG_LOCK:
        print(line, flush=True)
        if _LOG_FH:
            _LOG_FH.write(line + "\n")
            _LOG_FH.flush()


def stamp(t=None):
    return ((t if t is not None else time.perf_counter()) - T0) * 1000.0


# ---------------- COM：主音量标量 ----------------

class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD),
                ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


def _guid(text):
    parts = text.strip("{}").split("-")
    g = GUID()
    g.Data1 = int(parts[0], 16)
    g.Data2 = int(parts[1], 16)
    g.Data3 = int(parts[2], 16)
    rest = parts[3] + parts[4]
    for i in range(8):
        g.Data4[i] = int(rest[i * 2:i * 2 + 2], 16)
    return g


CLSID_MMDE = _guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
IID_IMMDE = _guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
IID_VOL = _guid("{5CDF2C82-841E-4546-9722-0CF74078229A}")

ole32.CoCreateInstance.argtypes = (ctypes.POINTER(GUID), ctypes.c_void_p, wt.DWORD,
                                   ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
ole32.CoCreateInstance.restype = HRESULT


def _vtable(obj, index):
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return vtbl[index]


def _call(obj, index, restype, argtypes, *args):
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(_vtable(obj, index))
    return fn(obj, *args)


def make_endpoint():
    ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
    p_enum = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(ctypes.byref(CLSID_MMDE), None, CLSCTX_ALL,
                                ctypes.byref(IID_IMMDE), ctypes.byref(p_enum))
    if hr != 0:
        raise OSError("CoCreateInstance hr=0x%08X" % (hr & 0xFFFFFFFF))
    p_dev = ctypes.c_void_p()
    hr = _call(p_enum, 4, HRESULT,
               (ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)),
               0, 0, ctypes.byref(p_dev))
    if hr != 0:
        raise OSError("GetDefaultAudioEndpoint hr=0x%08X" % (hr & 0xFFFFFFFF))
    p_vol = ctypes.c_void_p()
    hr = _call(p_dev, 3, HRESULT,
               (ctypes.POINTER(GUID), wt.DWORD, ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p)),
               ctypes.byref(IID_VOL), CLSCTX_ALL, None, ctypes.byref(p_vol))
    if hr != 0:
        raise OSError("Activate hr=0x%08X" % (hr & 0xFFFFFFFF))
    for obj in (p_dev, p_enum):
        _call(obj, 2, ctypes.c_ulong, ())
    return p_vol


def get_volume(p_vol):
    if not p_vol:
        return None
    f = ctypes.c_float(0.0)
    hr = _call(p_vol, 9, HRESULT, (ctypes.POINTER(ctypes.c_float),), ctypes.byref(f))
    return round(f.value * 100, 1) if hr == 0 else None


# ---------------- 窗口 / Raw Input ----------------

class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wt.DWORD), ("dwSize", wt.DWORD),
                ("hDevice", ctypes.c_void_p), ("wParam", wt.WPARAM)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT),
                ("dwFlags", wt.DWORD), ("hwndTarget", wt.HWND)]


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wt.DWORD), ("scanCode", wt.DWORD),
                ("flags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


user32.CreateWindowExW.restype = wt.HWND
user32.CreateWindowExW.argtypes = (wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p)
user32.GetMessageW.argtypes = (ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
user32.GetRawInputData.restype = wt.UINT
user32.GetRawInputData.argtypes = (ctypes.c_void_p, wt.UINT, ctypes.c_void_p,
                                   ctypes.POINTER(wt.UINT), wt.UINT)
user32.RegisterRawInputDevices.restype = wt.BOOL
user32.RegisterRawInputDevices.argtypes = (ctypes.c_void_p, wt.UINT, wt.UINT)
user32.PostMessageW.restype = wt.BOOL
user32.PostMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
user32.PostQuitMessage.argtypes = (ctypes.c_int,)
user32.RegisterClassW.restype = wt.ATOM
user32.RegisterClassW.argtypes = (ctypes.c_void_p,)
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.DispatchMessageW.argtypes = (ctypes.POINTER(wt.MSG),)
user32.TranslateMessage.argtypes = (ctypes.POINTER(wt.MSG),)
kernel32.GetModuleHandleW.restype = wt.HINSTANCE
kernel32.GetModuleHandleW.argtypes = (wt.LPCWSTR,)

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)

user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.SetWindowsHookExW.argtypes = (ctypes.c_int, HOOKPROC, wt.HINSTANCE, wt.DWORD)
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM)

EVENTS = []
_EV_LOCK = threading.Lock()
_QUEUE = []
_QC = threading.Condition()
_END = object()
MAIN_EP = None
_ARM_HOOK = None
_COUNTS = {"raw": 0, "hid": 0, "mouse": 0, "hook": 0}


def add_event(t, kind, text):
    with _EV_LOCK:
        EVENTS.append((t, kind, text))


def _ptr(v):
    return ctypes.c_void_p(v.value if hasattr(v, "value") else int(v))


def _parse_raw(lparam):
    h = _ptr(lparam)
    size = wt.UINT(0)
    user32.GetRawInputData(h, RID_INPUT, None, ctypes.byref(size),
                           ctypes.sizeof(RAWINPUTHEADER))
    if not size.value:
        return None, None
    buf = ctypes.create_string_buffer(size.value)
    got = user32.GetRawInputData(h, RID_INPUT, buf, ctypes.byref(size),
                                 ctypes.sizeof(RAWINPUTHEADER))
    if got in (0, 0xFFFFFFFF):
        return None, None
    hdr = RAWINPUTHEADER.from_buffer_copy(buf.raw[:ctypes.sizeof(RAWINPUTHEADER)])
    if hdr.dwType == RIM_TYPEMOUSE:
        return "mouse", None
    if hdr.dwType != RIM_TYPEHID:
        return None, None
    off = ctypes.sizeof(RAWINPUTHEADER)
    dw_size_hid = int.from_bytes(buf.raw[off:off + 4], "little")
    raw = buf.raw[off + 8:]
    if dw_size_hid < 3 or len(raw) < 3:
        return "hid", None
    return "hid", raw[1] | (raw[2] << 8)


def _sampler(endpoint):
    while True:
        with _QC:
            while not _QUEUE:
                _QC.wait()
            item = _QUEUE.pop(0)
        if item is _END:
            return
        t0, usage, v0 = item
        marks = []
        for off in (0.02, 0.04, 0.06, 0.09, 0.12, 0.20):
            delay = t0 + off - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            marks.append("%dms=%s" % (off * 1000, get_volume(endpoint)))
        name = "RAW VOL+" if usage == USAGE_VOL_UP else "RAW VOL-"
        add_event(t0, name, "立即=%s  %s" % (v0, "  ".join(marks)))


def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_INPUT:
        t = time.perf_counter()
        _COUNTS["raw"] += 1
        kind, usage = _parse_raw(lparam)
        if kind == "mouse":
            _COUNTS["mouse"] += 1
            if _COUNTS["mouse"] <= 3:
                add_event(t, "RAW mouse", "（对照：说明注册已生效）")
            return 0
        if kind == "hid":
            _COUNTS["hid"] += 1
            if _COUNTS["hid"] <= 20:
                add_event(t, "RAW hid", "usage=0x%04X" % (usage or 0))
            if usage in (USAGE_VOL_UP, USAGE_VOL_DOWN):
                if _ARM_HOOK:
                    _ARM_HOOK()
                v0 = get_volume(MAIN_EP)
                with _QC:
                    _QUEUE.append((t, usage, v0))
                    _QC.notify()
        return 0
    if msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def kb_proc(nCode, wparam, lparam):
    if nCode == 0:
        try:
            kb = ctypes.cast(_ptr(lparam), ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if kb.vkCode in (0xAF, 0xAE) and wparam in (WM_KEYDOWN, WM_KEYUP,
                                                        WM_SYSKEYDOWN, WM_SYSKEYUP):
                t = time.perf_counter()
                _COUNTS["hook"] += 1
                up = wparam in (WM_KEYUP, WM_SYSKEYUP)
                add_event(t, "HOOK", "vk=0x%02X %s  音量=%s"
                          % (kb.vkCode, "UP" if up else "DOWN", get_volume(MAIN_EP)))
        except Exception as e:
            emit("  [钩子异常] %r" % (e,))
    return user32.CallNextHookEx(None, nCode, wparam, lparam)


def main():
    global MAIN_EP, _LOG_FH, _ARM_HOOK
    wait_max = float(sys.argv[1]) if len(sys.argv) > 1 else 180.0
    span = float(sys.argv[2]) if len(sys.argv) > 2 else 20.0

    _LOG_FH = open(LOG_PATH, "w", encoding="utf-8")
    MAIN_EP = make_endpoint()
    if not MAIN_EP:
        emit("音频端点不可用")
        return
    emit("起始音量 = %s%%" % get_volume(MAIN_EP))
    emit("三通道监听：RawInput(0x0C/0x01) + RawInput(鼠标对照) + 低级键盘钩子(VK 0xAF/0xAE)")
    emit("听到提示音后按：音量+ / 音量- / 音量+按住2秒（用遥控器）")

    worker = threading.Thread(target=_sampler, args=(make_endpoint(),), daemon=True)
    worker.start()

    # 事件列表留一个空位给 T0 对齐
    inst = kernel32.GetModuleHandleW(None)
    cls = "VolProbe2Wnd"
    wndproc_cb = WNDPROC(wndproc)
    kb_cb = HOOKPROC(kb_proc)

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC),
                    ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                    ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                    ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
                    ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]

    wc = WNDCLASSW()
    wc.lpfnWndProc = wndproc_cb
    wc.hInstance = inst
    wc.lpszClassName = cls
    if not user32.RegisterClassW(ctypes.byref(wc)):
        emit("RegisterClass 失败 err=%d" % ctypes.get_last_error())
        return

    ctypes.set_last_error(0)
    hwnd = user32.CreateWindowExW(0, cls, "volprobe2", 0x80000000,   # WS_POPUP，不可见
                                  0, 0, 1, 1, None, None, inst, None)
    if not hwnd:
        emit("CreateWindow 失败 err=%d" % ctypes.get_last_error())
        return

    # 必须在一次调用里注册，分两次调用后一次会覆盖前一次
    devices = (RAWINPUTDEVICE * 2)()
    devices[0] = RAWINPUTDEVICE(0x0C, 0x01, RIDEV_INPUTSINK, hwnd)   # 消费者页
    devices[1] = RAWINPUTDEVICE(0x01, 0x02, RIDEV_INPUTSINK, hwnd)   # 鼠标页（对照）
    ok = user32.RegisterRawInputDevices(ctypes.byref(devices), 2,
                                        ctypes.sizeof(RAWINPUTDEVICE))
    emit("注册两条通道=%s err=%d" % (bool(ok), ctypes.get_last_error() if not ok else 0))

    hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, kb_cb, inst, 0)
    emit("键盘钩子=%s" % ("成功" if hook else "失败 err=%d" % ctypes.get_last_error()))

    # 心跳：每 3 秒把各通道计数写进日志，用来判断「链路没通」还是「没按到」
    def heartbeat():
        while True:
            time.sleep(3)
            emit("[心跳] WM_INPUT=%d  HID=%d  鼠标=%d  钩子=%d"
                 % (_COUNTS["raw"], _COUNTS["hid"], _COUNTS["mouse"], _COUNTS["hook"]))

    hb = threading.Thread(target=heartbeat, daemon=True)
    hb.start()

    try:
        import winsound
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
        time.sleep(0.35)
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
    except Exception:
        pass

    armed = {"done": False}

    def close_window():
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

    wait_timer = threading.Timer(wait_max, close_window)
    wait_timer.daemon = True
    wait_timer.start()

    def arm_span():
        with _EV_LOCK:
            if armed["done"]:
                return
            armed["done"] = True
        wait_timer.cancel()
        add_event(time.perf_counter(), "----", "收到第一下，开始 %d 秒采集" % int(span))
        t = threading.Timer(span, close_window)
        t.daemon = True
        t.start()

    _ARM_HOOK = arm_span

    msg = wt.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))

    with _QC:
        _QUEUE.append(_END)
        _QC.notify()
    time.sleep(0.4)

    emit("")
    emit("===== 时间线 =====")
    with _EV_LOCK:
        rows = sorted(EVENTS, key=lambda x: x[0])
    for t, kind, text in rows:
        emit("+%9.1fms  %-10s %s" % (stamp(t), kind, text))
    emit("统计：HID 报文 %d 条 / 鼠标 %d 条 / 钩子 %d 条"
         % (_COUNTS["hid"], _COUNTS["mouse"], _COUNTS["hook"]))


if __name__ == "__main__":
    main()
