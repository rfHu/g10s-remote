"""音量键「长按」报文探针（临时，测完删除）。

目的：一次采集看清三件事
  1. 按住音量键不放时，设备到底每隔多久重发一条「按下」；
  2. 长按中途会不会冒出 `0x0000`（会的话，靠归零判松手就不成立）；
  3. 松手那一刻的报文长什么样、之后还有没有尾声。

与 volprobe2.py 的区别：不做音量采样（不要 COM 干扰），只记报文本身；
每条报文都写，不节流；采集窗口固定，到点自己退出，不留后台进程。

用法：python tools/volhold_probe.py [等待秒数=150] [采集秒数=16]
"""

import ctypes
import ctypes.wintypes as wt
import os
import re
import sys
import threading
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WM_INPUT = 0x00FF
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002

RID_INPUT = 0x10000003
RIDI_DEVICENAME = 0x20000007
RIM_TYPEHID = 2
RIDEV_INPUTSINK = 0x00000100

LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "volhold_probe.log")
VID_PID_RE = re.compile(r"vid_1915&pid_1025")

T0 = time.perf_counter()
_FH = None
_LOCK = threading.Lock()


def emit(line):
    with _LOCK:
        try:
            print(line, flush=True)
        except Exception:
            pass
        if _FH:
            _FH.write(line + "\n")
            _FH.flush()


def ms(t):
    return (t - T0) * 1000.0


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wt.DWORD), ("dwSize", wt.DWORD),
                ("hDevice", ctypes.c_void_p), ("wParam", wt.WPARAM)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT),
                ("dwFlags", wt.DWORD), ("hwndTarget", wt.HWND)]


user32.CreateWindowExW.restype = wt.HWND
user32.CreateWindowExW.argtypes = (wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   wt.HWND, wt.HMENU, wt.HINSTANCE, ctypes.c_void_p)
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
user32.GetMessageW.argtypes = (ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.DispatchMessageW.argtypes = (ctypes.POINTER(wt.MSG),)
user32.TranslateMessage.argtypes = (ctypes.POINTER(wt.MSG),)
user32.RegisterClassW.restype = wt.ATOM
user32.RegisterClassW.argtypes = (ctypes.c_void_p,)
user32.PostMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
user32.PostQuitMessage.argtypes = (ctypes.c_int,)
user32.GetRawInputData.restype = wt.UINT
user32.GetRawInputData.argtypes = (ctypes.c_void_p, wt.UINT, ctypes.c_void_p,
                                   ctypes.POINTER(wt.UINT), wt.UINT)
user32.GetRawInputDeviceInfoW.restype = wt.UINT
user32.GetRawInputDeviceInfoW.argtypes = (ctypes.c_void_p, wt.UINT, ctypes.c_void_p,
                                          ctypes.POINTER(wt.UINT))
user32.RegisterRawInputDevices.restype = wt.BOOL
user32.RegisterRawInputDevices.argtypes = (ctypes.c_void_p, wt.UINT, wt.UINT)
kernel32.GetModuleHandleW.restype = wt.HINSTANCE
kernel32.GetModuleHandleW.argtypes = (wt.LPCWSTR,)

WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

REPORTS = []            # [(t, usage, hexstr, len)]
ON_REPORT = None        # 收到第一条报文时的回调（main 里挂上）
DEV_CACHE = {}
COUNTS = {"hid": 0, "other": 0, "vol": 0}


def device_is_target(handle_int):
    if handle_int in DEV_CACHE:
        return DEV_CACHE[handle_int]
    n = wt.UINT(0)
    user32.GetRawInputDeviceInfoW(handle_int, RIDI_DEVICENAME, None, ctypes.byref(n))
    ok = False
    if n.value:
        buf = ctypes.create_unicode_buffer(n.value + 2)
        if user32.GetRawInputDeviceInfoW(handle_int, RIDI_DEVICENAME, ctypes.byref(buf),
                                        ctypes.byref(n)):
            path = buf.value.lower()
            ok = bool(VID_PID_RE.search(path))
            emit("  [设备] %s → %s" % (path[-56:], "目标" if ok else "忽略"))
    DEV_CACHE[handle_int] = ok
    return ok


def handle_input(lparam):
    h = ctypes.c_void_p(lparam.value if hasattr(lparam, "value") else int(lparam))
    size = wt.UINT(0)
    user32.GetRawInputData(h, RID_INPUT, None, ctypes.byref(size),
                           ctypes.sizeof(RAWINPUTHEADER))
    if not size.value:
        return
    buf = ctypes.create_string_buffer(size.value)
    got = user32.GetRawInputData(h, RID_INPUT, ctypes.byref(buf),
                                 ctypes.byref(size), ctypes.sizeof(RAWINPUTHEADER))
    if got in (0, 0xFFFFFFFF):
        return
    t = time.perf_counter()
    hdr = RAWINPUTHEADER.from_buffer_copy(buf.raw[:ctypes.sizeof(RAWINPUTHEADER)])
    if hdr.dwType != RIM_TYPEHID:
        return
    COUNTS["hid"] += 1
    handle_int = int(hdr.hDevice or 0)
    if not device_is_target(handle_int):
        COUNTS["other"] += 1
        return
    off = ctypes.sizeof(RAWINPUTHEADER)
    n = int.from_bytes(buf.raw[off:off + 4], "little")
    if n <= 0:
        return
    data = buf.raw[off + 8:off + 8 + n]
    if len(data) < 3:
        emit("+%9.1fms  RAW len=%d %s（非消费者页格式）" % (ms(t), len(data), data.hex(" ")))
        return
    usage = data[1] | (data[2] << 8) if n >= 3 else 0
    if usage in (0x00E9, 0x00EA):
        COUNTS["vol"] += 1
    REPORTS.append((t, usage, data.hex(" "), n))
    emit("+%9.1fms  RAW usage=0x%04X  len=%d  %s"
         % (ms(t), usage, n, data.hex(" ")))
    if ON_REPORT and usage in (0x00E9, 0x00EA):
        ON_REPORT()


def wndproc(hwnd, msg, wparam, lparam):
    if msg == WM_INPUT:
        try:
            handle_input(lparam)
        except Exception as e:
            emit("  [异常] %r" % (e,))
        return 0
    if msg == WM_DESTROY:
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def beep(times=1):
    try:
        import winsound
        for _ in range(times):
            winsound.MessageBeep(winsound.MB_ICONASTERISK)
            time.sleep(0.25)
    except Exception:
        pass


def summarize():
    emit("")
    emit("===== 汇总 =====")
    emit("目标设备报文 %d 条（音量键 %d 条）；其他设备报文 %d 条"
         % (len(REPORTS), COUNTS["vol"], COUNTS["other"]))
    if not REPORTS:
        emit("没有任何目标设备报文 —— 键没按到，或监听没生效")
        return
    press = [r for r in REPORTS if r[1] in (0x00E9, 0x00EA)]
    if len(press) >= 2:
        emit("音量「按下」报文间隔：")
        for a, b in zip(press, press[1:]):
            emit("  +%8.1fms → +%8.1fms   间隔 %7.1fms   %s"
                 % (ms(a[0]), ms(b[0]), ms(b[0]) - ms(a[0]),
                    "0x00E9(加)" if b[1] == 0x00E9 else "0x00EA(减)"))
    zeros = [r for r in REPORTS if r[1] == 0]
    emit("归零报文 %d 条，时刻：%s"
         % (len(zeros), "  ".join("+%.0fms" % ms(r[0]) for r in zeros) or "无"))
    if press and zeros:
        last_press = press[-1][0]
        after = [r for r in zeros if r[0] > last_press]
        emit("最后一次「按下」之后是否出现归零：%s"
             % ("是（+%.0fms）" % ms(after[0][0]) if after else "否"))


def main():
    global _FH
    wait_max = float(sys.argv[1]) if len(sys.argv) > 1 else 150.0
    span = float(sys.argv[2]) if len(sys.argv) > 2 else 16.0

    _FH = open(LOG_PATH, "w", encoding="utf-8")
    emit("音量键长按探针 · 等待 %.0fs / 采集 %.0fs" % (wait_max, span))
    emit("说明：等你按第一下音量键才起算；采集窗口内每条报文都记，不节流")

    inst = kernel32.GetModuleHandleW(None)
    cls = "VolHoldProbeWnd"
    cb = WNDPROC(wndproc)
    wndproc_cb = cb           # 保持引用，否则会被回收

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
    hwnd = user32.CreateWindowExW(0, cls, "volhold", 0, 0, 0, 1, 1,
                                 None, None, inst, None)
    if not hwnd:
        emit("CreateWindow 失败 err=%d" % ctypes.get_last_error())
        return

    dev = RAWINPUTDEVICE(0x0C, 0x01, RIDEV_INPUTSINK, hwnd)
    ok = user32.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(RAWINPUTDEVICE))
    emit("注册消费者页=%s err=%d" % (bool(ok), 0 if ok else ctypes.get_last_error()))
    if not ok:
        return

    state = {"started": False}

    def close_window():
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)

    idle = threading.Timer(wait_max, close_window)
    idle.daemon = True
    idle.start()

    def mark_start():
        if state["started"]:
            return
        state["started"] = True
        idle.cancel()
        emit("---- 收到第一条报文，开始采集 %.0f 秒 ----" % span)
        beep(1)
        t = threading.Timer(span, close_window)
        t.daemon = True
        t.start()

    global ON_REPORT
    ON_REPORT = mark_start

    msg = wt.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))

    beep(2)
    summarize()
    emit("采集结束，探针退出")
    if _FH:
        _FH.close()


if __name__ == "__main__":
    main()
