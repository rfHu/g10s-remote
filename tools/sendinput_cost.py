"""量 SendInput 注入鼠标右键的耗时，判断补发为何偶尔要 16-17ms。

三组对照：
  A 裸 SendInput（没有钩子）
  B 装了低级鼠标钩子，从普通线程（非钩子线程）SendInput
  C 装了钩子，从钩子线程自身 SendInput
  D 同 B，但先 timeBeginPeriod(1)

用法：python tools/sendinput_cost.py [每组的次数，默认 12]
注意：跑之前先退出 bridge.py，否则我们会和它的右键接管逻辑抢事件。
"""
import ctypes
import queue
import sys
import threading
import time
from ctypes import wintypes

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_MOUSE_LL = 14
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
QS_ALLINPUT = 0x04FF
WM_APP = 0x8000
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTU(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("pad", ctypes.c_byte * 32)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTU)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_ssize_t)
u32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
u32.CallNextHookEx.restype = wintypes.LPARAM

TAG = 0x5EED5EED        # 补发事件的标记，钩子看到就放行


def send_right(flag):
    i = INPUT()
    i.type = 0
    i.u.mi.dwFlags = flag
    i.u.mi.dwExtraInfo = TAG
    n = u32.SendInput(1, ctypes.byref(i), ctypes.sizeof(INPUT))
    if n != 1:
        raise OSError(ctypes.get_last_error(), "SendInput 失败")


def hook_proc(n_code, w_param, l_param):
    return u32.CallNextHookEx(None, n_code, w_param, l_param)


HOOK_REF = HOOKPROC(hook_proc)
_hook = [None]
_hook_tid = [0]
_stop = [False]


def hook_thread():
    _hook_tid[0] = k32.GetCurrentThreadId()
    _hook[0] = u32.SetWindowsHookExW(WH_MOUSE_LL, HOOK_REF, None, 0)
    if not _hook[0]:
        print("钩子安装失败 err=%d" % ctypes.get_last_error(), flush=True)
        return
    msg = wintypes.MSG()
    while not _stop[0]:
        r = u32.MsgWaitForMultipleObjects(0, None, False, 30000, QS_ALLINPUT)
        if r == 0:
            while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == WM_APP:
                    while not JOBS.empty():
                        JOBS.get_nowait()()
                    continue
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))


def measure(label, n, use_hook_thread=False):
    times = []
    for _ in range(n):
        if use_hook_thread:
            job = threading.Event()

            def work():
                t0 = time.perf_counter()
                try:
                    send_right(MOUSEEVENTF_RIGHTDOWN)
                    time.sleep(0.02)
                    send_right(MOUSEEVENTF_RIGHTUP)
                finally:
                    times.append((time.perf_counter() - t0) * 1000.0)
                    job.set()

            JOBS.put(work)
            u32.PostThreadMessageW(_hook_tid[0], WM_APP, 0, 0)
            job.wait(1.0)
        else:
            t0 = time.perf_counter()
            send_right(MOUSEEVENTF_RIGHTDOWN)
            time.sleep(0.02)
            send_right(MOUSEEVENTF_RIGHTUP)
            times.append((time.perf_counter() - t0) * 1000.0)
        time.sleep(0.25)
    # 扣掉固定的 20ms 间隔，只留注入本身
    pure = [max(0.0, t - 20.0) for t in times]
    pure_sorted = sorted(pure)
    print("%-28s 次数=%2d  中位 %.2fms  最大 %.2fms  明细 %s"
          % (label, n, pure_sorted[len(pure)//2], pure_sorted[-1],
             " ".join("%.1f" % v for v in pure)), flush=True)


JOBS = queue.Queue()


def main():
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 12

    print("A 阶段：没有钩子", flush=True)
    measure("A 裸 SendInput（无钩子）", n)

    th = threading.Thread(target=hook_thread, daemon=True)
    th.start()
    for _ in range(50):
        if _hook[0]:
            break
        time.sleep(0.02)
    print("钩子已安装（线程 %d）" % _hook_tid[0], flush=True)
    time.sleep(0.3)

    measure("B 有钩子 / 普通线程注入", n)
    measure("C 有钩子 / 钩子线程注入", n, use_hook_thread=True)

    # D：请求 1ms 定时器精度后再量一次 B
    k32.timeBeginPeriod(1)
    time.sleep(0.2)
    measure("D 有钩子 + timeBeginPeriod(1)", n)
    k32.timeEndPeriod(1)

    _stop[0] = True
    if _hook[0]:
        u32.UnhookWindowsHookEx(_hook[0])


if __name__ == "__main__":
    main()
