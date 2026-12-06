# -*- coding: utf-8 -*-
"""
hook_cost.py —— 量一个「空」的全员鼠标钩子到底要吃掉多少资源

背景：飞鼠开着时，返回键短按发出的是鼠标页右键（与真鼠标右键报文完全一样），
      想把它翻译成 0xA6，只能靠 WH_MOUSE_LL 拦下再对照 Raw Input 判来源。
      钩子本身不便宜：**所有鼠标事件**（含每一次移动）都要回调一次。

本探针只装钩子、只计数，**不拦、不改、不吞**任何事件。
钩子装在独立线程（这也是最终架构的形态），避免主线程阻塞干扰测量。

用法（本目录下）：
    python hook_cost.py

输出每 5 秒一行：回调次数、换算的频率、本进程 CPU 占用、单次回调最大耗时。
前 5 秒是「没装钩子」的基线。
"""

import ctypes
import ctypes.wintypes as wt
import sys
import threading
import time

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WH_MOUSE_LL = 14
WM_MOUSEMOVE = 0x0200
HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wt.WPARAM, wt.LPARAM)

counts = {"move": 0, "btn": 0, "other": 0}
max_cost = [0.0]           # 单次回调最大耗时（秒）
hook_handle = [None]
hook_thread_id = [0]

_user32_callnext = user32.CallNextHookEx
_user32_callnext.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
_user32_callnext.restype = ctypes.c_ssize_t


def hook_proc(n_code, w_param, l_param):
    t0 = time.perf_counter()
    if n_code == 0:
        if w_param == WM_MOUSEMOVE:
            counts["move"] += 1
        elif 0x0201 <= w_param <= 0x020E:
            counts["btn"] += 1
        else:
            counts["other"] += 1
    cost = time.perf_counter() - t0
    if cost > max_cost[0]:
        max_cost[0] = cost
    return _user32_callnext(None, n_code, w_param, l_param)


PROC_REF = HOOKPROC(hook_proc)


def hook_thread():
    """低级钩子回调运行在安装它的线程上，所以这里单独起一个线程跑消息循环。"""
    user32.SetWindowsHookExW.restype = ctypes.c_void_p
    user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC,
                                         ctypes.c_void_p, wt.DWORD]
    user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p

    hook_thread_id[0] = kernel32.GetCurrentThreadId()
    h = user32.SetWindowsHookExW(WH_MOUSE_LL, PROC_REF,
                                 kernel32.GetModuleHandleW(None), 0)
    hook_handle[0] = h
    if not h:
        print("安装钩子失败 err=%d" % ctypes.get_last_error(), flush=True)
        return
    msg = wt.MSG()
    while True:
        ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
        if ret <= 0:
            break
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


def report(prev_counts, prev_cpu, prev_t, label):
    now_c = dict(counts)
    cpu = time.process_time()
    now = time.perf_counter()
    dt = now - prev_t
    dcpu = cpu - prev_cpu
    dmove = now_c["move"] - prev_counts["move"]
    dbtn = now_c["btn"] - prev_counts["btn"]
    other = now_c["other"] - prev_counts["other"]
    total = dmove + dbtn + other
    print("[%6.1fs] %-8s 回调 %5d 次（移动 %5d / 按键 %3d）  约 %5.1f 次每秒  "
          "本进程 CPU %5.1f%%  单次最大 %.3f ms"
          % (now, label, total, dmove, dbtn, total / dt if dt else 0,
             dcpu / dt * 100.0 if dt else 0, max_cost[0] * 1000.0), flush=True)
    max_cost[0] = 0.0
    return now_c, cpu, now


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    secs = 26.0
    for i, a in enumerate(sys.argv):
        if a == "--secs" and i + 1 < len(sys.argv):
            secs = float(sys.argv[i + 1])

    print("本探针只统计，不拦任何事件。", flush=True)
    print("前 5 秒是基线（没装钩子），之后装钩子；这段时间请持续慢速划动鼠标，"
          "并顺手点几下左右键。", flush=True)
    print("-" * 100, flush=True)

    t_start = time.perf_counter()
    prev_counts = dict(counts)
    prev_cpu = time.process_time()
    prev_t = t_start

    installed = False
    th = None
    while True:
        time.sleep(5.0)
        if not installed:
            prev_counts, prev_cpu, prev_t = report(
                prev_counts, prev_cpu, prev_t, "基线")
            th = threading.Thread(target=hook_thread, daemon=True)
            th.start()
            time.sleep(0.3)
            if hook_handle[0]:
                print("钩子已安装（线程 %d）" % hook_thread_id[0], flush=True)
                installed = True
                prev_counts = dict(counts)
                prev_cpu = time.process_time()
                prev_t = time.perf_counter()
            else:
                print("钩子安装失败，继续测基线。", flush=True)
            continue
        prev_counts, prev_cpu, prev_t = report(prev_counts, prev_cpu, prev_t, "带钩子")
        if time.perf_counter() - t_start >= secs:
            break

    if installed:
        user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
        user32.UnhookWindowsHookEx(hook_handle[0])
    print("结束。", flush=True)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
