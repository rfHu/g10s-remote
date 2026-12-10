"""G10S Pro 遥控器桥接：把遥控器改造成「对话 / 观看 / 自定义」三模输入设备。

两类按键走的技术路径不同：
  · 系统会翻译的键（播放 0xB3、返回 0xA6、灯泡 0x5D、PageUp/Down）：
    用低级键盘钩子吃掉原键，改发我们想要的键或组合键。
  · 系统会丢弃的键（麦克风 0xCF、OK 0x41）：只能靠 Raw Input 读原始报文再注入。

静音键（0xAD）是特例：真正的静音发生在 HID 驱动层，比键盘钩子更低，拦不住；
只能在它生效后用 Core Audio 把状态设回去（蓝牙设备还要等一个 AVRCP 往返）。

麦克风键（0xCF）先确认光标在不在输入框里：在就照常录音；不在就只把光标放进去，
本次不录音（等用户看见光标再按一次），详情见 uia_focus.py。

Raw Input 只注册 Consumer Control（0x0C/0x01），不碰键盘页和鼠标页。

用法：
    python bridge.py                    # 正常跑
    python bridge.py --dry-run          # 只注册、只挂钩子，不注入任何按键
    python bridge.py --debug            # 打印每一条消费者页报文
    python bridge.py --silent-key mute  # 静音键恢复原生静音（不切模式）
    python bridge.py --no-voice         # 关掉语音映射
"""

import argparse
import ctypes
import json
import os
import queue
import re
import secrets
import sys
import threading
import time
from ctypes import wintypes

import custom_mode

try:
    import uia_focus
except Exception as _e:            # 模块缺失或被安全软件拦下：功能降级为「直接录音」
    uia_focus = None
    _UIA_IMPORT_ERR = repr(_e)
else:
    _UIA_IMPORT_ERR = ""

u32 = ctypes.WinDLL("user32", use_last_error=True)
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateMutexW.restype = ctypes.c_void_p
k32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
k32.GetModuleHandleW.restype = ctypes.c_void_p
sendinput = u32.SendInput
# 精准鼠标用绝对定位而不是 SendInput 的相对移动：相对移动要过「提高指针精确度」
# 的加速曲线，同样一步在不同速度下走出的距离不一样，瞄准时会忽快忽慢。
u32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
u32.GetCursorPos.restype = wintypes.BOOL
u32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
u32.SetCursorPos.restype = wintypes.BOOL

# ---------------- 常量 ----------------
RIDEV_INPUTSINK = 0x00000100
RIDEV_NOLEGACY = 0x00000004   # 不让系统为该集合生成传统键鼠事件（消费者页默认行为一并关掉）
MAGIC_EXTRA = 0x47475331      # "GGS1"：给我们自己 SendInput 出来的事件打的标记
WM_INPUT = 0x00FF
WM_APP_KEYMAP = 0x8001        # 钩子把「命中的按键」转发给消息循环处理
WM_TRAYICON = 0x8002          # 托盘图标的回调消息
WM_APP_RC_RBTN = 0x8003       # 鼠标钩子把「吞下的右键」转给主线程判定来源
WM_TIMER = 0x0113             # 定时器（用于区分托盘单击与双击）
WM_COMMAND_ = 0x0111
MENU_OPEN_LOG = 1001
MENU_EXIT = 1002
MENU_AUTOSTART = 1003
MENU_HELP = 1007
MENU_MODE_EDIT = 1005
MENU_MODE_WATCH = 1006
MENU_MODE_CUSTOM1 = 1008
MENU_MODE_CUSTOM2 = 1009
MENU_MODE_PRECISE = 1010
MF_STRING, MF_CHECKED, MF_SEPARATOR, MF_POPUP = 0x0000, 0x0008, 0x0800, 0x0010
MF_GRAYED = 0x0002               # 置灰且不可点（自定义模式未开启时用）

# 托盘左键单击与双击共用一个事件：先起个定时器等 350ms，
# 这段时间内没有第二次点击才算单击。双击时间由系统决定（默认 500ms），
# 350ms 足以区分，又不会让单击感觉拖沓。
TIMER_SINGLE_CLICK = 1
TIMER_POINTER = 2             # 精准鼠标的移动步进（每 16ms 一步）
_PENDING_CLICK = False
AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_NAME = "G10S-Remote"
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x01, 0x02, 0x04
RID_INPUT = 0x10000003
RIDI_DEVICENAME = 0x20000007
WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
RIM_TYPEHID = 2
RIM_TYPEMOUSE = 0
RI_MOUSE_LEFT_BUTTON_DOWN = 0x0001
RI_MOUSE_LEFT_BUTTON_UP = 0x0002
RI_MOUSE_RIGHT_BUTTON_DOWN = 0x0004     # ← 不是 0x0010（那是中键），实测报文就是 0x0004
RI_MOUSE_RIGHT_BUTTON_UP = 0x0008
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
QS_ALLINPUT = 0x04FF
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
RC_RB_MATCH_SECS = 0.08        # 判定窗口：吞下右键后多久内出现设备报文就算遥控器
RC_RB_SETTLE_SECS = 0.0050     # 钩子回调后最多等这么久，没报文就是真鼠标
                               # 实测遥控器报文比钩子晚 1.0–3.0ms（2026-12-06），
                               # 5ms 留余量。曾设 1ms → 报文来不及到，短按被误判成
                               # 真鼠标补发右键，表现为「飞鼠开着时短按返回变右键」。
RC_RB_WAIT_STEP = 0.0005       # 主线程微等步长

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_EXTENDEDKEY = 0x0001

VK_LCONTROL = 0xA2
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_MEDIA_PLAY_PAUSE = 0xB3
VK_BROWSER_BACK = 0xA6        # 遥控器「返回」键被 Windows 翻译成的 VK
VK_BROWSER_HOME = 0xAC        # 「返回」键长按时固件改发 AC Home(0x0223)，长按=右键
VK_APPS = 0x5D                # 遥控器「菜单/灯泡」键（Applications 键）
VK_CONTROL = 0x11
VK_N = 0x4E                   # N（Ctrl+N 新建对话）
VK_Q = 0x51                   # Q（Win+Q 打开 Windows 搜索）
VK_OEM_4 = 0xDB               # [
VK_OEM_6 = 0xDD               # ]

# Alt+Tab 阶段生效时，这些键不触发收尾：
# 修饰键本身（Alt 还按着）、Tab（原生就是轮换窗口）、四个方向键（用来选窗口）
STAGE_KEEP_MODS = {0x10, 0x11, 0x12, 0x14, 0x5B, 0x5C, 0xFC,
                   0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}
# Alt+Tab 浮窗里要用左右/上下选窗口、Tab 轮换，这些不能触发收尾
ALT_TAB_KEEP = STAGE_KEEP_MODS | {0x09, 0x25, 0x26, 0x27, 0x28}
VK_MUTE = 0xAD                # 遥控器「静音」键（消费者页 0x00E2）
VK_UP = 0x26
VK_DOWN = 0x28
VK_LEFT = 0x25
VK_RIGHT = 0x27
# 键位调整新增
VK_SHIFT = 0x10
VK_INSERT = 0x2D
VK_PRIOR = 0x21               # PgUp
VK_NEXT = 0x22                # PgDn
VK_C = 0x43
VK_V = 0x56
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x0002, 0x0004
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x0020, 0x0040
WHEEL_DELTA = 120
WHEEL_MIN_INTERVAL = 0.15     # 滚轮最小间隔：按住时系统约 30 次/秒地催，不节流会缩到底
MODE_ORDER = ("edit", "watch", "precise", "custom1", "custom2")
# 自定义页的显示名不在这里：它存在配置里，改名要立刻全处生效
MODE_LABEL = {"edit": "对话模式", "watch": "观看模式", "precise": "精准鼠标模式"}
KEY_MODE = "edit"             # edit=对话；watch=观看；precise=精准鼠标；custom1/custom2=自定义页
CUSTOM_CFG = custom_mode.default_config()   # 启动时由 load_config() 覆盖
# 两张自定义页的动作表，键是模式 id，互不相干
CUSTOM_CONSUMER_ACTIONS = {pid: {} for pid in custom_mode.PAGE_IDS}  # usage -> action
CUSTOM_MOUSE_ACTIONS = {pid: {} for pid in custom_mode.PAGE_IDS}     # 左键 -> action
CONTROL = None                              # 说明页的本机控制服务
VK_RETURN = 0x0D
VK_ESCAPE = 0x1B
# 扩展键：注入时必须带 KEYEVENTF_EXTENDEDKEY，否则部分程序（尤其浏览器）
# 只看到扫描码、认不出是哪个键
EXTENDED_VKS = {VK_BROWSER_BACK, VK_BROWSER_HOME, VK_MEDIA_PLAY_PAUSE,
                VK_PRIOR, VK_NEXT, VK_INSERT}
# 注入修饰键时 Win/右修饰键也必须带 EXTENDEDKEY，否则目标程序认不出
MOD_EXTENDED_VKS = EXTENDED_VKS | {VK_LWIN, VK_RWIN, 0xA1, 0xA3, 0xA5}

USAGE_PLAY_PAUSE = 0x00CD
USAGE_VOICE = 0x00CF
USAGE_OK = 0x0041          # 飞鼠关闭时 OK 键发的用途码（飞鼠开时它是鼠标左键）
USAGE_MUTE = 0x00E2        # 静音键在消费者页的用途码（与 VK 0xAD 是同一颗键）
USAGE_BACK = 0x0224        # AC Back（返回键，Windows 会翻译成 VK 0xA6）
USAGE_VOL_UP = 0x00E9
USAGE_VOL_DOWN = 0x00EA

# NOLEGACY 之后这些键不再有系统默认行为，全由本程序转发（或有意不转发）
VK_VOLUME_UP = 0xAF
VK_VOLUME_DOWN = 0xAE
CONSUMER_OWNED = False     # 消费者页是否已由本程序独占（main() 按参数设置）
_last_vol_log = 0.0

SIZEOF_RAWINPUTHEADER = 24 if ctypes.sizeof(ctypes.c_void_p) == 8 else 16
_ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong
_PAD = 32 if ctypes.sizeof(ctypes.c_void_p) == 8 else 24

# 语音键按住超过这个秒数就认为松开报文丢了，强制收尾，避免修饰键卡住
VOICE_WATCHDOG_SECS = 120.0
VK_LMENU = 0xA4
VK_TAB = 0x09
OK_ARM_TIMEOUT = 15.0      # Alt+Tab 浮窗最多保持这么久，防止忘了再按一次

ALT_TAB_ARMED = False
ALT_TAB_SINCE = 0.0

# 打包成 exe 后 __file__ 指向临时解包目录，日志必须落在 exe 旁边
if getattr(sys, "frozen", False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_PATH = os.path.join(BASE_DIR, "bridge.log")
_logf = None


def read_version():
    """版本号单一来源：仓库根目录的 VERSION 文件（build.bat 会一并打进 exe）。

    写成函数而不是常量，是为了让源码运行时改完 VERSION 立刻生效，
    打包后则从 _MEIPASS 里读同一份文件，不存在第二个版本号。
    """
    for base in (getattr(sys, "_MEIPASS", None), BASE_DIR):
        if not base:
            continue
        try:
            with open(os.path.join(base, "VERSION"), encoding="utf-8") as f:
                v = f.read().strip()
            if v:
                return v
        except OSError:
            continue
    return "unknown"


VERSION = read_version()
# 托盘提示直接说版本号：光标移上去就能确认「现在跑的是哪一版」，
# 不用再靠日志或任务管理器翻路径。模式与自启动状态由 tray_text() 追加。
TRAY_TIP = "G10S-Remote v%s" % VERSION


_LOG_LOCK = threading.Lock()   # 主线程与后台线程都会写日志，不加锁会串行错乱


def log(msg):
    line = "[%s] %s" % (time.strftime("%H:%M:%S"), msg)
    # --noconsole 打包后 sys.stdout 是 None，直接 print 会抛异常
    if sys.stdout is not None:
        try:
            print(line, flush=True)
        except Exception:
            pass
    if _logf:
        with _LOG_LOCK:
            try:
                _logf.write(line + "\n")
                _logf.flush()
            except Exception:
                pass


def rotate_log(limit=1024 * 1024):
    """启动时把超过 1 MB 的日志改名成 bridge.log.1（只留一份）。

    日志只追加、从不清理，日常用一个月就会到几 MB；真出问题时那个文件既不好发
    也不好读。轮转失败一律忽略（比如另一个实例占着文件），继续追加即可，
    这件事不值得影响启动。
    """
    try:
        if os.path.getsize(LOG_PATH) > limit:
            os.replace(LOG_PATH, LOG_PATH + ".1")
    except OSError:
        pass


# ---------------- SendInput 封装 ----------------
class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", _ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", _ULONG_PTR)]


class _UNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("pad", ctypes.c_byte * _PAD)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _UNION)]


sendinput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
sendinput.restype = wintypes.UINT


def _send(vk, up=False, ext=False, extra=0):
    # 关键：cbSize 必须等于 sizeof(INPUT)（x64 下 40），否则 SendInput 静默失败
    i = INPUT()
    i.type = INPUT_KEYBOARD
    i.u.ki.wVk = vk
    i.u.ki.wScan = 0
    i.u.ki.dwFlags = (KEYEVENTF_KEYUP if up else 0) | (KEYEVENTF_EXTENDEDKEY if ext else 0)
    i.u.ki.time = 0
    i.u.ki.dwExtraInfo = extra
    if sendinput(1, ctypes.byref(i), ctypes.sizeof(INPUT)) != 1:
        raise OSError(ctypes.get_last_error(), "SendInput 失败 vk=0x%02X" % vk)


def tap_right_click():
    """在光标当前位置发一次鼠标右键。"""
    INPUT_MOUSE = 0
    MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP = 0x0008, 0x0010
    for flags in (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP):
        i = INPUT()
        i.type = INPUT_MOUSE
        i.u.mi.dx = 0
        i.u.mi.dy = 0
        i.u.mi.mouseData = 0
        i.u.mi.dwFlags = flags
        i.u.mi.time = 0
        i.u.mi.dwExtraInfo = 0
        if sendinput(1, ctypes.byref(i), ctypes.sizeof(INPUT)) != 1:
            raise OSError(ctypes.get_last_error(), "SendInput 鼠标右键失败")
        time.sleep(0.01)


def tap_chord(mods, vk, fast=False):
    """按住若干修饰键再敲一个键，然后按反序松开。

    fast 用于按住连发：正常节奏一圈 12/15/12/8ms 共约 47ms，会把连发拖到
    20 次/秒，达不到系统键盘的 30 次/秒。压缩到 3/4/3/2ms 后一圈约 12ms。

    所有事件必须带 MAGIC_EXTRA：不带标记的注入会再次进入我们的低级钩子，
    被 preempt_stages 当成「用户按了别的键」，于是按住连发第一发就把自己停掉
    （0.0.6 首个测试包就这样只撤销了两次）。
    """
    d0, d1, d2, d3 = ((0.003, 0.004, 0.003, 0.002) if fast
                      else (0.012, 0.015, 0.012, 0.008))
    for m in mods:
        _send(m, extra=MAGIC_EXTRA)
        time.sleep(d0)
    _send(vk, extra=MAGIC_EXTRA)
    time.sleep(d1)
    _send(vk, up=True, extra=MAGIC_EXTRA)
    time.sleep(d2)
    for m in reversed(mods):
        _send(m, up=True, extra=MAGIC_EXTRA)
        time.sleep(d3)


def alt_tab_open():
    """打开 Alt+Tab 浮窗并保持：按住 Alt，点一下 Tab。

    浮窗之所以不消失，是因为 Alt 一直按着（不是 Tab）。
    Tab 若也按住不放，Windows 会认为它仍处于按下状态，方向键切换容易失效。
    """
    global ALT_TAB_ARMED, ALT_TAB_SINCE
    _send(VK_LMENU)
    time.sleep(0.03)
    _send(VK_TAB)
    time.sleep(0.03)
    _send(VK_TAB, up=True)
    ALT_TAB_ARMED = True
    ALT_TAB_SINCE = time.time()
    log("Alt+Tab 已打开：左右键切换窗口，再按 OK 确认")


def alt_tab_commit(reason=""):
    global ALT_TAB_ARMED
    if not ALT_TAB_ARMED:
        return False
    _send(VK_LMENU, up=True)
    ALT_TAB_ARMED = False
    log("Alt+Tab 已确认%s" % ("（%s）" % reason if reason else ""))
    return True


def alt_tab_cancel(reason=""):
    """取消 Alt+Tab：关掉浮窗但不切换窗口。

    Alt 还按着的时候，Esc 会被浮窗消费（不会传给当前应用），浮窗随之消失、
    当前窗口保持不变；之后再松开 Alt 就不会激活任何窗口。

    这里注入的 Esc 必须带 MAGIC_EXTRA：否则它会再次进入钩子的
    preempt_stages，又一次触发取消，形成递归。
    """
    global ALT_TAB_ARMED
    if not ALT_TAB_ARMED:
        return False
    try:
        _send(VK_ESCAPE, extra=MAGIC_EXTRA)
        time.sleep(0.02)
    except Exception as e:
        log("取消 Alt+Tab 时发送 Esc 失败: %r" % (e,))
    _send(VK_LMENU, up=True)
    ALT_TAB_ARMED = False
    log("Alt+Tab 已取消%s" % ("（%s）" % reason if reason else ""))
    return True


def alt_tab_watchdog():
    if ALT_TAB_ARMED and time.time() - ALT_TAB_SINCE > OK_ARM_TIMEOUT:
        # 超时也按「取消」处理：用户多半是走神了，不该替他把窗口换走
        alt_tab_cancel("超时，自动取消")


_last_wheel = 0.0
_last_wheel_log = 0.0


def tap_wheel(delta):
    """发一格鼠标滚轮。带间隔节流：键盘页按键按住会以约 30 次/秒重复，
    不节流的话滚屏会快到无法阅读。"""
    global _last_wheel
    now = time.time()
    if now - _last_wheel < WHEEL_MIN_INTERVAL:
        return False
    _last_wheel = now
    i = INPUT()
    i.type = 0                      # INPUT_MOUSE
    i.u.mi.dx = 0
    i.u.mi.dy = 0
    i.u.mi.mouseData = ctypes.c_ulong(delta & 0xFFFFFFFF).value
    i.u.mi.dwFlags = MOUSEEVENTF_WHEEL
    i.u.mi.time = 0
    i.u.mi.dwExtraInfo = 0
    if sendinput(1, ctypes.byref(i), ctypes.sizeof(INPUT)) != 1:
        raise OSError(ctypes.get_last_error(), "SendInput 滚轮失败")
    return True


def wheel_ready():
    """节流判断放在按修饰键之前：不该滚的这一次不要白按/白松 Shift。"""
    return time.time() - _last_wheel >= WHEEL_MIN_INTERVAL


def tap_mouse(button):
    """在光标当前位置发一次鼠标点击（左/右/中键）。"""
    flags = {
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
    }.get(button)
    if flags is None:
        return
    for flag in flags:
        i = INPUT()
        i.type = 0                      # INPUT_MOUSE
        i.u.mi.dx = 0
        i.u.mi.dy = 0
        i.u.mi.mouseData = 0
        i.u.mi.dwFlags = flag
        i.u.mi.time = 0
        i.u.mi.dwExtraInfo = MAGIC_EXTRA
        if sendinput(1, ctypes.byref(i), ctypes.sizeof(INPUT)) != 1:
            raise OSError(ctypes.get_last_error(), "SendInput 鼠标%s失败" % button)
        time.sleep(0.01)


# ---------------- 精准鼠标（mouse_move 动作） ----------------
# 为什么不借系统的键盘重复：重复有 250–500ms 首延迟，重复率还是控制面板里的
# 全局设置（默认约 30 次/秒）—— 等于让另一个软件的设置决定瞄准速度。这里自己
# 按 16ms 走一步：按下即动、松开即停，速度只由页面里的 pointer 参数决定。
POINTER_INTERVAL_MS = 16
_PTR = {"keys": {}, "t0": 0.0, "acc": [0.0, 0.0], "timer": 0, "params": None, "width": 0}


def pointer_stop_all():
    """停掉正在进行的移动。切模式、改配置、退出都必须走这里 ——
    否则「按着方向键切走」会留下一只永远在滑的鼠标。"""
    if _PTR["timer"] and HWND:
        u32.KillTimer(HWND, TIMER_POINTER)
    _PTR["timer"] = 0
    _PTR["keys"].clear()
    _PTR["t0"] = 0.0
    _PTR["width"] = 0
    _PTR["acc"][0] = _PTR["acc"][1] = 0.0


def pointer_screen_width():
    """「屏宽百分比」的换算基准：当前逻辑屏宽。

    本程序没有声明 DPI 感知，系统会把坐标按缩放折算后再给过来，所以这里拿到的
    已经是逻辑宽度 —— 300% 缩放的 4K 屏报 1280，100% 缩放的 1080p 屏报 1920。
    但这两者的「同样的百分比能扫过同样大的一屏」观感一致，正是我们要的口径。
    """
    try:
        w = int(u32.GetSystemMetrics(0))
    except Exception:
        w = 0
    return w if w > 0 else 1920        # 取不到就按最常见的 1080p 屏宽算，别让移动失灵


def pointer_params_now():
    """当前模式该用哪套手感参数。

    精准鼠标是固定模式，参数写死在 PRESET_PRECISE_POINTER；自定义页读自己那页的
    page.pointer；其余模式没有移动动作，给一份默认值即可（不要退回页 1 的参数，
    否则「页 1 调过速度」会悄悄影响到别的模式）。
    """
    if KEY_MODE == "precise":
        return dict(PRESET_PRECISE_POINTER)
    i = custom_page_of()
    if i is None:
        return dict(custom_mode.POINTER_DEFAULTS)
    return custom_mode.pointer_params(CUSTOM_CFG, i)


def pointer_press(vk, direction):
    """方向键按下。系统重复会把同一次按住报很多遍，只有第一遍算数。"""
    if vk in _PTR["keys"]:
        return
    if not _PTR["keys"]:
        _PTR["t0"] = time.time()      # 加速从「这一下真正按下去」开始算
        _PTR["params"] = pointer_params_now()
        # 屏宽在按下这一刻定下来走完整段：中途改分辨率/换缩放的概率极低，
        # 但每步都读一次会让「正按着时系统切了缩放」把速度跳一下。
        _PTR["width"] = pointer_screen_width()
    _PTR["keys"][vk] = direction
    if not _PTR["timer"] and HWND:
        _PTR["timer"] = u32.SetTimer(HWND, TIMER_POINTER, POINTER_INTERVAL_MS, None)


def pointer_release(vk):
    _PTR["keys"].pop(vk, None)
    if not _PTR["keys"]:
        pointer_stop_all()


def pointer_step_px(cfg, elapsed_ms, width=None):
    """按住 elapsed_ms 之后，一步（16ms）该走多少像素；可以小于 1。

    速度是「屏宽百分比/秒」，width 是逻辑屏宽（缺省现读），乘出像素再按 16ms
    折算成每步。在初始速度与最终速度之间线性插值，到 accel_ms 就封顶 —— 不封顶
    的话按住十秒之后光标会飞出去，用户想停也停不住。
    """
    span = max(1, int(cfg["accel_ms"]))
    k = min(1.0, max(0.0, elapsed_ms) / span)
    pct = cfg["speed"] + (cfg["speed_max"] - cfg["speed"]) * k
    px_per_sec = pct / 100.0 * (width or pointer_screen_width())
    return px_per_sec * (POINTER_INTERVAL_MS / 1000.0)


def pointer_tick():
    """定时器每一步：按「已经按住多久」在初始/最终速度之间线性插值。"""
    keys = _PTR["keys"]
    if not keys:
        pointer_stop_all()
        return
    cfg = _PTR["params"] or pointer_params_now()
    step = pointer_step_px(cfg, (time.time() - _PTR["t0"]) * 1000.0, _PTR["width"])
    dx = dy = 0.0
    for direction in keys.values():
        ux, uy = custom_mode.MOUSE_DIRS.get(direction, (0, 0))
        dx += ux * step
        dy += uy * step
    if dx and dy:
        # 两轴同时有位移时归一化，否则按住两颗键走斜线会比直线快 41%
        dx *= 0.7071067811865476
        dy *= 0.7071067811865476
    _PTR["acc"][0] += dx
    _PTR["acc"][1] += dy
    mx, my = int(_PTR["acc"][0]), int(_PTR["acc"][1])
    if not mx and not my:
        return                         # 慢速时可能连续几步都不到 1 像素
    _PTR["acc"][0] -= mx
    _PTR["acc"][1] -= my
    pt = wintypes.POINT()
    if u32.GetCursorPos(ctypes.byref(pt)):
        u32.SetCursorPos(pt.x + mx, pt.y + my)


def press_action_mods(mods):
    """只按下不是物理按住的修饰键；返回我们真正注入的那些，供之后精确松开。"""
    injected = []
    for m in mods:
        if u32.GetKeyState(m) & 0x8000:
            continue                    # 用户手上按着，不要替他松开
        _send(m, ext=m in MOD_EXTENDED_VKS, extra=MAGIC_EXTRA)
        injected.append(m)
        time.sleep(0.012)
    return injected


def release_action_mods(injected):
    for m in reversed(injected):
        _send(m, up=True, ext=m in MOD_EXTENDED_VKS, extra=MAGIC_EXTRA)
        time.sleep(0.008)


def install_custom_actions(cfg):
    """把配置装进运行中的映射表。整体 clear+update，不改正在被别的线程引用的表对象。"""
    global CUSTOM_CFG
    CUSTOM_CFG = custom_mode.normalize_config(cfg)
    for i, pid in enumerate(custom_mode.PAGE_IDS):
        vk_table, consumer_table, mouse_table = custom_mode.build_tables(CUSTOM_CFG, i)
        table = KEY_ACTIONS_BY_MODE.setdefault(pid, {})
        table.clear()
        table.update(vk_table)
        CUSTOM_CONSUMER_ACTIONS.setdefault(pid, {}).clear()
        CUSTOM_CONSUMER_ACTIONS[pid].update(consumer_table)
        CUSTOM_MOUSE_ACTIONS.setdefault(pid, {}).clear()
        CUSTOM_MOUSE_ACTIONS[pid].update(mouse_table)


def custom_page_of(mode=None):
    """该模式对应的自定义页序号；不是自定义页返回 None。"""
    return custom_mode.page_index(KEY_MODE if mode is None else mode)


def page_actions(table):
    """取当前页的那张表；非自定义模式下返回空表。"""
    return table.get(KEY_MODE, {}) if KEY_MODE in custom_mode.PAGE_MODES else {}


def apply_custom_config(cfg):
    """说明页保存配置后的回调：热更新映射、刷新托盘，并处理「关掉开关时人还在该页」。"""
    install_custom_actions(cfg)
    # 参数可能刚被改过（速度/加速），把正在走的移动停掉，下次按下按新参数算。
    pointer_stop_all()
    i = custom_page_of()
    if i is not None and not custom_mode.page_enabled(CUSTOM_CFG, i):
        set_mode("edit")
    else:
        # 改名字/换图标都靠这一步：菜单每次弹出重建，但悬停文案是缓存住的
        refresh_tray()
    for j in range(custom_mode.PAGE_COUNT):
        log("%s：快捷切换%s，已配置 %d 个按键"
            % (custom_mode.page_name(CUSTOM_CFG, j),
               "开" if custom_mode.page_enabled(CUSTOM_CFG, j) else "关",
               len(custom_mode.page_entry(CUSTOM_CFG, j).get("bindings", {}))))


def run_action(act, quiet=False, fast=False):
    """钩子与 Raw Input 共用的动作执行口，只在消息循环线程调用。

    动作元组固定三项：(kind, target, 文案)。

    「按住持续」不在这里做任何状态管理：键盘页按键被按住时，系统每约 30ms
    就发一条「按下」，每次照常执行一遍动作即可；松手后事件停止，动作自然停。
    v0.0.5 的「保持按下」锁存机制在 0.0.6 里整个删掉了。

    quiet/fast 只给音量键的按住连发用：连发每秒要跑 30 次，不能每次都写日志，
    组合键也要压缩两次注入之间的间隔才追得上系统键盘的节奏。
    """
    kind, target, text = act
    if kind == "multi":
        for sub in target:
            run_action(sub, quiet=quiet, fast=fast)
        return
    elif kind == "right_click":
        tap_right_click()
    elif kind == "toggle_mode":
        toggle_mode()
        return
    elif kind == "voice":
        # 语音输入：点一次开始、再点一次结束。注入走 Voice 自己的路径，
        # 不带 MAGIC_EXTRA（输入法不认带标记的注入事件）。
        mods, main_vk = target
        if VOICE.held:
            VOICE.release("再次按下")
        else:
            voice_start(mods, main_vk)
        return
    elif kind == "chord":
        mods, main_vk = target
        tap_chord(mods, main_vk, fast=fast)
    elif kind == "wheel":
        mods, delta = target
        if not wheel_ready():
            return
        injected = press_action_mods(mods)
        try:
            if not tap_wheel(delta):
                return
        finally:
            release_action_mods(injected)
    elif kind == "button":
        mods, button = target
        injected = press_action_mods(mods)
        try:
            tap_mouse(button)
        finally:
            release_action_mods(injected)
    elif kind == "mouse_move":
        # 移动由钩子里的 pointer_press / pointer_release 驱动（要知道是哪颗键在按
        # 才能正确松开）。走到这里说明是组合动作里的移动，没有「按住」语义 ——
        # 不动比动一下更不意外。
        return
    elif kind == "copy":
        tap_copy()
    elif kind == "paste":
        tap_paste()
    else:
        tap_key(target, ext=target in EXTENDED_VKS)
    if not quiet:
        log("%s" % text)


def mode_text():
    i = custom_page_of()
    if i is not None:
        return custom_mode.page_name(CUSTOM_CFG, i)
    return MODE_LABEL.get(KEY_MODE, "未知模式")


def allowed_modes():
    """快捷切换（静音键 / 托盘左键）能到达的模式。

    精准鼠标是内置模式，不占自定义页的「允许切换」开关，永远在圈里。
    """
    modes = ["edit", "watch", "precise"]
    for i, pid in enumerate(custom_mode.PAGE_IDS):
        if custom_mode.page_enabled(CUSTOM_CFG, i):
            modes.append(pid)
    return tuple(modes)


def preset_copy_bindings(mode):
    """把固定模式「此刻实际在做什么」转成自定义页能表达的动作（复制到本页用）。

    唯一来源是 KEY_ACTIONS_BY_MODE —— 那张表就是这两种模式真正执行的东西。
    另抄一份对照表，改了一边忘了另一边，就会变成「复制过来的和模式里实际跑的
    不一样」，而这种错只有用户按下去才发现。表里表达不了的三处（麦克风、OK、
    观看模式的上/下键）在下面单独补，降级点写进 notes，确认框会原样转述。
    """
    if CFG is None or mode not in ("edit", "watch", "precise"):
        return None
    out, notes = {}, []
    by_vk = {s["code"]: s["id"] for s in custom_mode.SOURCES if s["channel"] == "vk"}

    def put(src_id, action):
        if src_id and action:
            out[src_id] = {"actions": [action], "note": ""}

    for vk, (kind, target, _text) in KEY_ACTIONS_BY_MODE.get(mode, {}).items():
        if kind == "key":
            act = custom_mode.normalize_action({"kind": "key", "mods": [], "vk": target})
        elif kind == "chord":
            act = custom_mode.normalize_action(
                {"kind": "key", "mods": list(target[0]), "vk": target[1]})
        elif kind == "right_click":
            act = custom_mode.normalize_action({"kind": "button", "button": "right"})
        elif kind == "button":
            act = custom_mode.normalize_action(
                {"kind": "button", "mods": list(target[0]), "button": target[1]})
        elif kind == "wheel":
            act = custom_mode.normalize_action(
                {"kind": "wheel", "mods": list(target[0]), "delta": target[1]})
        elif kind == "mouse_move":
            act = custom_mode.normalize_action({"kind": "mouse_move", "direction": target})
        else:
            act = None
        put(by_vk.get(vk), act)

    # 观看模式的上/下键不进映射表（钩子里的特殊行为）。复制后变成普通滚轮动作，
    # 语义一致：都是一格一格滚。
    if mode == "watch":
        for vk, delta in ((VK_UP, WHEEL_DELTA), (VK_DOWN, -WHEEL_DELTA)):
            put(by_vk.get(vk),
                custom_mode.normalize_action({"kind": "wheel", "delta": delta}))

    # 麦克风：两种模式都是「再按一次结束」的语音输入，快捷键由输入法定（默认 Ctrl+Win）。
    if CFG.voice:
        put("consumer:0xCF", custom_mode.normalize_action(
            {"kind": "voice", "mods": [custom_mode.VK_CONTROL],
             "vk": custom_mode.VK_LWIN}))
    else:
        notes.append("语音输入已关闭（--no-voice），麦克风键没有可复制的内容")

    # OK 键：精准鼠标里就是鼠标左键；对话/观看是 Alt+Tab 状态机（按住不放能选窗口），
    # 自定义页只能注入一次。
    if mode == "precise":
        put("consumer:0x41", custom_mode.normalize_action(
            {"kind": "button", "button": "left"}))
    elif CFG.ok_mode == "alt-tab":
        put("consumer:0x41", custom_mode.normalize_action(
            {"kind": "key", "mods": [custom_mode.VK_MENU], "vk": VK_TAB}))
        notes.append("OK 键只复制为「按一次 Alt+Tab」：固定模式里按住不放能选窗口，"
                     "自定义页没有那个浮窗")
    elif CFG.ok_mode == "enter":
        put("consumer:0x41", custom_mode.normalize_action(
            {"kind": "key", "mods": [], "vk": VK_RETURN}))
    else:
        notes.append("OK 键当前设为「不处理」，没有可复制的内容")
    out_scheme = {"bindings": out, "notes": notes}
    if mode == "precise":
        # 手感参数是这套键位的一部分：「复制过来但速度还是页里原来那个」等于没复制。
        out_scheme["pointer"] = dict(PRESET_PRECISE_POINTER)
    return out_scheme


# 上次所处的模式单独存一个文件：config.json 是说明页整体覆盖保存的，
# 混进去容易在保存配置时被冲掉；模式属于运行时状态，分开更稳。
STATE_PATH = os.path.join(custom_mode.CONFIG_DIR, "state.json")
_STATE_LOCK = threading.Lock()


def save_last_mode():
    """记住当前模式，下次启动接着用。写失败只影响恢复，不影响按键。"""
    with _STATE_LOCK:
        try:
            os.makedirs(custom_mode.CONFIG_DIR, exist_ok=True)
            tmp = STATE_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"last_mode": KEY_MODE}, f)
            os.replace(tmp, STATE_PATH)
        except OSError as e:
            log("记住当前模式失败：%r" % (e,))


def restore_last_mode():
    """启动时回到上次停留的模式。

    上次停在某个自定义页、而这一页现在已经关掉（开关关了或配置被重置），
    就退回对话模式 —— 未启用的页本来也不该被切进去。
    """
    global KEY_MODE
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            mode = json.load(f).get("last_mode")
    except (OSError, ValueError, AttributeError):
        return
    if mode not in MODE_ORDER or mode == KEY_MODE:
        return
    if mode not in allowed_modes():
        i = custom_page_of(mode)
        if i is not None:
            log("上次停在「%s」，但这一页的快捷切换已关闭，本次回到对话模式"
                % custom_mode.page_name(CUSTOM_CFG, i))
        save_last_mode()     # 把记录也拨回来，别每次启动都念一遍
        return
    KEY_MODE = mode
    log("已恢复上次的模式：%s" % mode_text())


def tray_text():
    return "%s ｜ %s ｜ 自启动%s" % (
        TRAY_TIP, mode_text(), "开" if autostart_enabled() else "关")


def refresh_tray():
    """一次性刷新图标与悬停文案（模式切换、自启动开关都走这里）。"""
    if TRAY_NID is None:
        return
    TRAY_NID.hIcon = tray_icon_handle()
    TRAY_NID.szTip = tray_text()
    TRAY_NID.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(TRAY_NID))


def refresh_tray_text():
    refresh_tray()


def set_mode(mode):
    """直接指定模式（托盘子菜单用）。已经是该模式时什么都不做。"""
    global KEY_MODE
    if mode not in MODE_ORDER:
        return False
    if KEY_MODE == mode:
        return False
    # 别把语音/Alt+Tab 的第一阶段状态带进新模式，否则修饰键会卡住。
    if VOICE.held:
        VOICE.release_fast("切换模式")
    if ALT_TAB_ARMED:
        alt_tab_cancel("切换模式")
    # 切模式时连发必须停：否则旧模式的动作会在新模式里继续发
    stop_volume_repeat("切换模式")
    end_volume_session()
    # 同理，正在走的方向键移动也要停：新模式下这颗键多半已经不是「移动」了，
    # 不停的话鼠标会一直滑到用户松手为止。
    pointer_stop_all()
    KEY_MODE = mode
    log("已切换到：%s" % mode_text())
    refresh_tray()
    save_last_mode()      # 下次启动接着停在这个模式
    return True


def toggle_mode():
    modes = allowed_modes()
    cur = KEY_MODE if KEY_MODE in modes else modes[0]
    set_mode(modes[(modes.index(cur) + 1) % len(modes)])
    return mode_text()


def preempt_stages(vk):
    """按下别的键时，先把处于「第一阶段」的切换型功能收尾。

    - 语音输入进行中  → 结束语音（松开语音快捷键），本次按键吞掉
    - Alt+Tab 浮窗打开 → 取消浮窗（松开 Alt），本次按键吞掉

    返回 True 表示这个键被「吸收」了：它只用来收尾，本身的动作不再执行。
    这样语音刚上屏时误按方向键/退格，就不会连带改掉刚说的话。

    语音阶段「任何键」都收尾，包括修饰键 —— 用那个键代替再按一次麦克风键。
    Alt+Tab 阶段仍排除修饰键、方向键与 Tab —— 那是用来选窗口的。

    注意：本函数运行在低级钩子回调里，全程必须极快，只能调 release_fast
    （不加锁，只发两条带 20ms 间隔的 keyup）。
    """
    consumed = False
    # 按了任何键都算「不再按住那颗音量键」：连发立刻停（守卫照常收尾）
    stop_volume_repeat("其他按键")
    if VOICE.held:
        # 不排除修饰键：用户要求「说话时按任何键都算松手」，Ctrl/Shift/Alt 也算。
        # 之所以敢放开，是因为注入的 Ctrl/Win 按下事件到达钩子时 held 仍是 False
        # （mic 键在主线程处理，SendInput 会同步回调钩子，而 held 在两条都发完
        # 之后才置 True），所以不会自我打断。
        try:
            # 静音键的动作走 Raw Input 那条吞不到的通道，先留标记让那边跳过
            # 「切换模式」—— 否则语音中按它会顺带切模式。
            if vk == VK_MUTE:
                note_mute_used_for_voice()
            VOICE.release_fast("被其他按键打断")
        except Exception as e:
            # 兜底：无论如何必须把 Ctrl/Win 松开，否则整个键盘都会变成快捷键
            log("打断语音失败(%r)，强制松开修饰键" % (e,))
            VOICE._force_release("打断失败兜底")
        consumed = True
    if ALT_TAB_ARMED and vk not in ALT_TAB_KEEP:
        # 只关掉浮窗、不切换窗口（原来这里会确认切换，误按其他键就把窗口换走了）
        alt_tab_cancel("被其他按键打断")
        consumed = True
    return consumed


# ---------------- 前台进程（按应用选择剪贴板快捷键） ----------------
u32.GetForegroundWindow.restype = wintypes.HWND
u32.GetForegroundWindow.argtypes = ()
u32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
k32.OpenProcess.restype = ctypes.c_void_p
k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
k32.QueryFullProcessImageNameW.argtypes = (ctypes.c_void_p, wintypes.DWORD,
                                           wintypes.LPWSTR,
                                           ctypes.POINTER(wintypes.DWORD))
k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
k32.CloseHandle.argtypes = (ctypes.c_void_p,)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# Chromium / Gecko 系浏览器都不认 Ctrl+Insert，只能用 Ctrl+C/V。
# 其余应用（含所有终端、VS Code）走 Ctrl+Insert / Shift+Insert —— 在终端里
# Ctrl+C 是 SIGINT，会把正在运行的编译或任务直接打断，代价太大。
BROWSER_EXES = {
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe",
    "vivaldi.exe", "iexplore.exe", "360se.exe", "360chrome.exe",
    "qqbrowser.exe", "sogouexplorer.exe", "liebao.exe", "maxthon.exe",
}


def foreground_process_name():
    """前台窗口的进程名（小写）；取不到时返回空串。"""
    try:
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return ""
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return ""
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value).lower()
        finally:
            k32.CloseHandle(h)
    except Exception:
        return ""
    return ""


def foreground_is_browser():
    return foreground_process_name() in BROWSER_EXES


def tap_copy():
    """浏览器用 Ctrl+C，其他一律 Ctrl+Insert。"""
    if foreground_is_browser():
        tap_chord((VK_CONTROL,), VK_C)
    else:
        tap_chord((VK_CONTROL,), VK_INSERT)


def tap_paste():
    """浏览器用 Ctrl+V，其他一律 Shift+Insert。"""
    if foreground_is_browser():
        tap_chord((VK_CONTROL,), VK_V)
    else:
        tap_chord((VK_SHIFT,), VK_INSERT)


def tap_key(vk, extra=0, ext=False):
    _send(vk, ext=ext, extra=extra)
    time.sleep(0.01)
    _send(vk, up=True, ext=ext, extra=extra)


# 每个模式一张映射表：源 VK -> (种类, 目标, 日志文案)。
# 种类：key=敲一个键；chord=组合键（目标是 (修饰键元组, 主键)）；
#       copy/paste=剪贴板（按前台是否浏览器自动选快捷键）；right_click=鼠标右键。
# 不在当前模式表里的键一律放行 —— 于是「观看模式下播放键恢复原生」这类需求
# 不再需要单独的放行判断，往表里少写一行即可。
# 这张表由 main() 填充。
KEY_ACTIONS_BY_MODE = {"edit": {}, "watch": {}, "precise": {}, "custom1": {}, "custom2": {}}

# 精准鼠标模式：定点瞄准用。方向键按住持续移动、PgUp/PgDn 滚轮、返回给 Esc、
# 长按返回给右键、OK 给左键 —— 光标与确认/取消都在遥控器上，不必开飞鼠。
# 手感参数（下面 PRESET_PRECISE_POINTER）是实测调出来的：慢起步、600ms 内加速到
# 10 倍，按住能扫屏、轻点只挪几个像素。
# 数字单位是「屏宽百分比/秒」，与屏幕分辨率无关（见方案规范 11.2）。
PRESET_PRECISE_POINTER = {"speed": 10, "speed_max": 100, "accel_ms": 600}
PRESET_PRECISE_KEYS = {
    VK_MEDIA_PLAY_PAUSE: ("chord", ((VK_LWIN,), VK_Q), "播放键 → Win+Q（Windows 搜索）"),
    VK_BROWSER_BACK: ("key", VK_ESCAPE, "返回键 → Esc（取消 / 关掉弹窗）"),
    VK_BROWSER_HOME: ("right_click", None, "长按返回 → 鼠标右键"),
    VK_PRIOR: ("wheel", ((), WHEEL_DELTA), "PgUp → 滚轮向上"),
    VK_NEXT: ("wheel", ((), -WHEEL_DELTA), "PgDn → 滚轮向下"),
    VK_UP: ("mouse_move", "up", "方向键上 → 鼠标向上"),
    VK_DOWN: ("mouse_move", "down", "方向键下 → 鼠标向下"),
    VK_LEFT: ("mouse_move", "left", "方向键左 → 鼠标向左"),
    VK_RIGHT: ("mouse_move", "right", "方向键右 → 鼠标向右"),
    VK_APPS: ("key", VK_RETURN, "灯泡键 → 回车"),
}
# 常量表，进来就装好：不需要等 main()（否则任何在 main 之前读映射表的地方——
# 比如自测脚本、复制到本页——看到的都是空表）。
KEY_ACTIONS_BY_MODE["precise"].update(PRESET_PRECISE_KEYS)

# 只吃掉原生行为、动作另走一条路的源键。
# 静音键归此类：它的切换动作改由消费者页报文（0x00E2）触发。
# 这样即使键盘钩子被系统摘除，模式切换依然可用 —— 钩子和 Raw Input 是两条独立通道，
# 让「切换模式」这条活路不要吊死在钩子上（钩子失效过一次就很难自己发现）。
INTERCEPT_ONLY = set()


# ---------------- 语音键状态 ----------------
class Voice:
    """管理语音快捷键的按下/松开（默认 Ctrl+Win），保证任何路径退出时都会释放。

    v0.0.6 起目标由配置决定（动作类型「语音输入」），不再写死 Ctrl+Win：
    按下时依次按修饰键、最后按主键；松开时严格反序（主键先松、修饰键后松）。
    """

    def __init__(self):
        self.held = False
        self.since = 0.0
        self.mods = ()
        self.vk = VK_LWIN
        self.lock = threading.Lock()

    def press(self, mods=None, vk=None):
        if not self.lock.acquire(timeout=1.0):
            log("[voice] press 拿不到锁，跳过")
            return False
        try:
            if self.held:
                return False
            mods = tuple(mods) if mods is not None else (VK_CONTROL,)
            vk = VK_LWIN if vk is None else int(vk)
            # 先把目标记下来再发键：万一发到一半抛异常，_force_release 才知道该松谁。
            self.mods, self.vk = mods, vk
            # 这里刻意「不」带 MAGIC_EXTRA：微信输入法对注入事件是否按
            # dwExtraInfo 过滤未知，带上标记有让它不认的风险，而省掉它是安全的——
            # mic 键走 Raw Input、在主线程处理，SendInput 会同步回调钩子，
            # 这些按下事件到达钩子时 held 仍是 False，所以不会自我打断。
            try:
                for m in mods:
                    _send(m, ext=m in MOD_EXTENDED_VKS)
                    time.sleep(0.02)
                _send(vk, ext=vk in EXTENDED_VKS)
            except Exception as e:
                log("注入语音快捷键失败(%r)，强制松开" % (e,))
                self._force_release("注入失败")
                return False
            self.held = True
            self.since = time.time()
            log("语音输入开始：已注入 %s 按下（再按一次结束）" % _combo_label(mods, vk))
            return True
        finally:
            self.lock.release()

    def release(self, reason=""):
        # 用带超时的加锁：万一另一条路径卡在锁上，也不能让「松开修饰键」这件事永远做不成
        if not self.lock.acquire(timeout=0.8):
            log("[voice] release 拿不到锁，跳过（%s）" % reason)
            return False
        try:
            if not self.held:
                log("[voice] release 时 held 已是 False（%s）" % reason)
                return False
            held_s = time.time() - self.since
            # 先置位、再松键，顺序不能反。
            # 松主键的那一瞬间微信输入法就开始把识别结果上屏，那些字符会逐个
            # 经过我们的低级钩子进入 preempt_stages；若此时 held 仍为 True，
            # 钩子里会再走一次释放并等待这把锁（最长 0.8s），回调一旦超过 300ms
            # 就会被 Windows 静默摘除 —— 之后播放/静音/菜单键全部失效，
            # 而语音键因为走 Raw Input 仍然可用，表现为「一半好一半坏」。
            self.held = False
            try:
                _release_combo(self.mods, self.vk, "[voice] release")
            except Exception as e:
                # held 已置 False，不能让修饰键就此卡住，必须硬松开
                log("释放修饰键失败(%r)，强制松开" % (e,))
                self._force_release(reason)
                return True
            log("语音输入结束%s，共持续 %.1f 秒"
                % ("（%s）" % reason if reason else "", held_s))
            return True
        finally:
            try:
                self.lock.release()
            except RuntimeError:
                pass

    def release_fast(self, reason=""):
        """低级钩子专用：不加锁，但按键序列与 release() 完全一致。

        钩子回调必须在 300ms 内返回，超时会被系统静默摘除且不报任何错，
        所以这里绝不能去抢 lock（release() 最长等 0.8s）。
        但「松主键 → 等 20ms → 松修饰键」这个间隔必须保留：
        微信输入法靠它识别组合键的结束，两条 keyup 紧贴着发会识别不到，
        表现为「程序认为语音结束了，输入法还在录音」（2026-11-18 实测）。
        20ms 远低于 300ms 预算，留在钩子里是安全的。
        这些 keyup 本身幂等，即使和主路径重复也不会有副作用。
        """
        if not self.held:
            return False
        self.held = False
        try:
            _release_combo(self.mods, self.vk, "[voice] 打断释放")
        except Exception:
            pass
        log("语音输入结束（%s）" % reason)
        return True

    def _force_release(self, reason=""):
        """不走锁的兜底松开，异常也吞掉。"""
        self.held = False
        keys = [(self.vk, self.vk in EXTENDED_VKS)]
        keys += [(m, m in MOD_EXTENDED_VKS) for m in reversed(self.mods)]
        for key, ext in keys:
            try:
                _send(key, up=True, ext=ext)
                time.sleep(0.01)
            except Exception:
                pass
        log("语音输入已强制结束（%s）" % reason)

    def watchdog(self):
        if self.held and time.time() - self.since > VOICE_WATCHDOG_SECS:
            self.release("超时保护")


def _combo_label(mods, vk):
    return custom_mode.format_combo(list(mods), int(vk))


def _release_combo(mods, vk, tag):
    """松语音快捷键：主键先松，再按逆序松修饰键。

    主键与修饰键之间那 20ms 是输入法识别「组合键结束」的窗口，不能省。
    """
    log("%s 步骤1 松 %s" % (tag, custom_mode.VK_NAME.get(vk, "0x%02X" % vk)))
    _send(vk, up=True, ext=vk in EXTENDED_VKS)
    time.sleep(0.02)
    for m in reversed(mods):
        log("%s 步骤2 松 %s" % (tag, custom_mode.VK_NAME.get(m, "0x%02X" % m)))
        _send(m, up=True, ext=m in MOD_EXTENDED_VKS)
        time.sleep(0.008)


VOICE = Voice()

# ---------------- 麦克风键：先录音，再回头把光标放进输入框 ----------------
# 为什么必须开线程：麦克风键走 Raw Input，处理代码在主线程，而主线程要随时能回应
# 低级钩子的回调（回调超过 300ms 会被系统静默摘钩，整个键盘从此失灵）。
# UIA 是跨进程调用，几十到几百毫秒，就地做等于把钩子拖死。
_FOCUS_BUSY = threading.Event()     # 置入进行中（只用于后台补光标，不再吞按键）

# 光标置入开关：main() 启动时按 config.json 的 voice_focus 赋值（改完要重启）。
# 这是逃生阀而不是功能开关 —— 只在置入判错、字进了错框时用来一键退回旧行为，
# 所以「重启才生效」是可接受的代价，换来的是运行期行为绝不会自己变。
VOICE_FOCUS = True


def voice_start(mods=None, vk=None):
    """麦克风键「开始说话」的唯一入口：先开始录音，再补光标。

    顺序是「先录音、后置入」。理由是微信输入法在松开 Win 的那一刻才上屏，
    置入只要在那之前完成就行 —— 用户按完立刻开口，一个字都不会丢。
    （2026-12-03 实测：录音进行中 SetFocus 有效，焦点能切进输入框并留住。）

    mods / vk 来自配置里的「语音输入」动作；对话/观看模式不读配置，走默认 Ctrl+Win。
    """
    if not VOICE.press(mods, vk):
        return
    # voice_focus=false 或 UIA 模块缺失：只录音，不起置入线程（v0.0.4 行为）。
    if uia_focus is None or not VOICE_FOCUS:
        return
    if _FOCUS_BUSY.is_set():
        # 上一次置入还在跑（连按两下时会出现）。这一次不必再补一遍，
        # 但录音已经开始了，不能像以前那样把这次按键整个丢掉。
        log("[focus] 上一次置入尚未结束，本次跳过判定")
        return
    _FOCUS_BUSY.set()
    threading.Thread(target=_focus_worker, name="voice-focus", daemon=True).start()


def _focus_worker():
    """后台补贴：录音已经在进行，这里只负责把光标挪进输入框。

    不提示、不影响录音。置入失败就失败 —— 字会进剪贴板，
    微信输入法自己会提示，用户按 Ctrl+V 补上。
    """
    try:
        t0 = time.time()
        try:
            state, why = uia_focus.check_focus()
        except Exception as e:
            log("[focus] 判定出错 %r，不处理" % (e,))
            return
        log("[focus] 判定 %s（%s）%.0f ms" % (state, why, (time.time() - t0) * 1000))
        if state != uia_focus.FocusState.OUT:
            return
        if not VOICE.held:
            # 判定还没做完就松手了：这句话的字已经按原焦点上屏，
            # 现在再挪光标只会影响下一次按键，不如不动。
            log("[focus] 已松手，跳过置入")
            return
        try:
            res, why = uia_focus.focus_input()
        except Exception as e:
            res, why = uia_focus.PlaceResult.FAIL, repr(e)
        label = {uia_focus.PlaceResult.OK: "成功",
                 uia_focus.PlaceResult.FAIL: "失败",
                 uia_focus.PlaceResult.UNSUPPORTED: "跳过"}.get(res, res)
        log("[focus] 置入 %s（%s）%.0f ms" % (label, why, (time.time() - t0) * 1000))

        if not VOICE.held:
            # 置入期间松手了。置入里的 Ctrl+End 可能和 release 的松键交叉，
            # 补一次 Ctrl 松开，保证不留下按住的修饰键（多松一次无害）。
            try:
                _send(VK_LCONTROL, up=True)
            except Exception:
                pass
            log("[focus] 置入期间已松手，补发 Ctrl 松开")
    finally:
        _FOCUS_BUSY.clear()


# ---------------- 「静音键只用来结束语音」的一次性抑制 ----------------
# 静音键有两条通道：钩子收到 VK 0xAD（能吞掉），Raw Input 收到消费者页
# 0x00E2（吞不到，会照常切模式）。于是语音中按它会「结束语音 + 顺手切模式」，
# 与返回键/播放键的「只结束语音」不一致。
# 这里留一个一次性标记：钩子判定这次静音键是拿来收尾的，就把它记下来，
# Raw Input 那边看到标记便跳过切模式。带 0.3 秒时效，避免标记残留后
# 误吞掉下一次真正的切模式。
_MUTE_SUPPRESS_AT = 0.0
MUTE_SUPPRESS_TTL = 0.3


def note_mute_used_for_voice():
    global _MUTE_SUPPRESS_AT
    _MUTE_SUPPRESS_AT = time.time()


def take_mute_suppression():
    """取用一次「本次静音键别切模式」的标记；取用即失效。"""
    global _MUTE_SUPPRESS_AT
    hit = _MUTE_SUPPRESS_AT and (time.time() - _MUTE_SUPPRESS_AT) < MUTE_SUPPRESS_TTL
    _MUTE_SUPPRESS_AT = 0.0
    return bool(hit)

# ---------------- 音频端点（读/写静音状态） ----------------
# 音量和静音的默认行为发生在 HID 驱动层，比键盘钩子更低一层：
# 钩子能收到它顺手生成的 VK 0xAD，却拦不住音量本身。
# 所以这里直接问音频端点，用来判断「这一次按键到底有没有真的静音」，
# 需要时用 API 直接复位 —— 不走按键事件，因此没有音量 OSD、也没有断音。
ole32 = ctypes.WinDLL("ole32", use_last_error=True)
ole32.CLSIDFromString.argtypes = (wintypes.LPCWSTR, ctypes.c_void_p)
ole32.CoCreateInstance.argtypes = (ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                                   ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
ole32.CoTaskMemFree.argtypes = (ctypes.c_void_p,)
COINIT_MULTITHREADED = 0x0
CLSCTX_ALL = 23


class _CA_GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_byte * 8)]


def _ca_guid(text):
    g = _CA_GUID()
    ole32.CLSIDFromString(text, ctypes.byref(g))
    return g


def _vt_call(obj, index, restype, argtypes, *args):
    """按 vtable 序号调用 COM 方法（QueryInterface 记为 0）。"""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])
    return fn(obj, *args)


_TLS = threading.local()      # 每个线程一个音频端点，见 audio_endpoint 的说明
EXPECTED_MUTE = None          # 我们认为系统当前应有的静音状态


def default_device_id():
    """当前默认输出设备的 ID。

    用来判断缓存的音频端点是否过期：插拔蓝牙/耳机后默认设备会换成另一个，
    而 audio_endpoint 缓存的是第一次拿到的那个设备的 COM 指针 —— 拿旧指针
    读音量，永远得到旧设备的状态，表现为「检测不到静音变化、于是不复位」。
    """
    p_enum = ctypes.c_void_p()
    try:
        clsid = _ca_guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
        iid_enum = _ca_guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, CLSCTX_ALL,
                                    ctypes.byref(iid_enum), ctypes.byref(p_enum))
        if hr != 0:
            return None
        p_dev = ctypes.c_void_p()
        hr = _vt_call(p_enum, 4, ctypes.c_long,
                      (ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)),
                      0, 0, ctypes.byref(p_dev))
        if hr != 0:
            return None
        try:
            buf = ctypes.c_wchar_p()
            # IMMDevice::GetId(LPWSTR*) —— vtable 第 5 项
            hr = _vt_call(p_dev, 5, ctypes.c_long,
                          (ctypes.POINTER(ctypes.c_wchar_p),), ctypes.byref(buf))
            if hr != 0:
                return None
            text = buf.value
            if buf:
                ole32.CoTaskMemFree(ctypes.cast(buf, ctypes.c_void_p))
            return text
        finally:
            _vt_call(p_dev, 2, ctypes.c_ulong, ())      # Release
    except Exception:
        return None
    finally:
        if p_enum.value:
            _vt_call(p_enum, 2, ctypes.c_ulong, ())


def default_device_enumerator():
    """默认输出设备的枚举器名：BTHENUM=蓝牙，HDAUDIO/USB=本地。

    蓝牙的静音走 AVRCP 异步链路，复位必须等一个来回；本地设备是同步的，
    两类设备不能用同一个等待时间，否则本地设备每次按键都白搭 0.6 秒断音。

    设备 ID 形如 {0.0.0.00000000}.{guid}，枚举器名在注册表的
    MMDevices\\Audio\\Render\\{guid}\\Properties 下，值名是固定的 PKEY GUID。
    """
    dev_id = default_device_id()
    if not dev_id:
        return None
    m = re.search(r"\{([0-9a-fA-F-]{36})\}\s*$", dev_id)
    if not m:
        return None
    key = (r"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render"
           r"\{%s}\Properties" % m.group(1))
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as k:
            val, _ = winreg.QueryValueEx(
                k, "{a45c254e-df1c-4efd-8020-67d146a850e0},24")
            return str(val)
    except OSError:
        return None


def is_bluetooth_output():
    name = (default_device_enumerator() or "").upper()
    return name.startswith("BTH")


def audio_endpoint():
    """按线程各建一个音频端点。

    绝不能跨线程共用一个：IAudioEndpointVolume 是 STA 对象，主线程建好后
    交给后台线程调用会返回 RPC_E_WRONG_THREAD（0x8001010E），表现为
    「SetMute 偶发失败、音量没复位」。所以用 threading.local 各存一份。
    失败只试一次，避免每次按键都白跑一趟 COM。
    """
    p = getattr(_TLS, "vol", None)
    if p is not None:
        return p
    if getattr(_TLS, "failed", False):
        return None
    try:
        # 必须用 MTA：后台工作线程没有消息泵，STA 的跨公寓调用会间歇性失败
        # （RPC_E_WRONG_THREAD / 超时），表现就是「SetMute 有时成功有时失败」。
        ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        clsid = _ca_guid("{BCDE0395-E52F-467C-8E3D-C4579291692E}")   # MMDeviceEnumerator
        iid_enum = _ca_guid("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        iid_vol = _ca_guid("{5CDF2C82-841E-4546-9722-0CF74078229A}")
        p_enum = ctypes.c_void_p()
        hr = ole32.CoCreateInstance(ctypes.byref(clsid), None, CLSCTX_ALL,
                                    ctypes.byref(iid_enum), ctypes.byref(p_enum))
        if hr != 0:
            raise OSError("CoCreateInstance hr=0x%08X" % (hr & 0xFFFFFFFF))
        p_dev = ctypes.c_void_p()
        hr = _vt_call(p_enum, 4, ctypes.c_long,        # GetDefaultAudioEndpoint(render, console)
                      (ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)),
                      0, 0, ctypes.byref(p_dev))
        if hr != 0:
            raise OSError("GetDefaultAudioEndpoint hr=0x%08X" % (hr & 0xFFFFFFFF))
        p_vol = ctypes.c_void_p()
        hr = _vt_call(p_dev, 3, ctypes.c_long,         # IMMDevice::Activate
                      (ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                       ctypes.POINTER(ctypes.c_void_p)),
                      ctypes.byref(iid_vol), CLSCTX_ALL, None, ctypes.byref(p_vol))
        if hr != 0:
            raise OSError("Activate hr=0x%08X" % (hr & 0xFFFFFFFF))
        for obj in (p_dev, p_enum):
            _vt_call(obj, 2, ctypes.c_ulong, ())       # Release
        _TLS.vol = p_vol
        _TLS.dev_id = default_device_id()
        log("音频端点已就绪（%s 线程）" % threading.current_thread().name)
    except Exception as e:
        _TLS.failed = True
        log("音频端点不可用（静音键不做恢复）：%r" % (e,))
    return getattr(_TLS, "vol", None)


def get_mute():
    p = audio_endpoint()
    if not p:
        return None
    m = wintypes.BOOL()
    hr = _vt_call(p, 15, ctypes.c_long, (ctypes.POINTER(wintypes.BOOL),), ctypes.byref(m))
    return bool(m.value) if hr == 0 else None


def set_mute(flag):
    p = audio_endpoint()
    if not p:
        return False
    # 注意签名是两个参数：SetMute(BOOL bMute, LPCGUID pguidEventContext)。
    # 早先只传了一个，第二个参数读到栈上的垃圾值，导致复位时好时坏。
    hr = _vt_call(p, 14, ctypes.c_long, (wintypes.BOOL, ctypes.c_void_p),
                  wintypes.BOOL(flag), None)
    if hr != 0:
        log("[audio] SetMute(%s) 失败 hr=0x%08X" % (flag, hr & 0xFFFFFFFF))
    return hr == 0


def get_volume():
    """主音量百分比（0–100）；取不到返回 None。

    用 GetMasterVolumeLevelScalar（vtable 9）而不是分贝值：
    遥控器一次按键固定改 2 个点，按百分比直接读写不用换算。
    """
    p = audio_endpoint()
    if not p:
        return None
    v = ctypes.c_float()
    hr = _vt_call(p, 9, ctypes.c_long, (ctypes.POINTER(ctypes.c_float),),
                  ctypes.byref(v))
    return v.value * 100.0 if hr == 0 else None


def set_volume(level):
    """写回主音量（百分比）。失败返回 False。"""
    p = audio_endpoint()
    if not p:
        return False
    # 签名两个参数：SetMasterVolumeLevelScalar(float, LPCGUID)，第二个必须显式传。
    hr = _vt_call(p, 7, ctypes.c_long, (ctypes.c_float, ctypes.c_void_p),
                  ctypes.c_float(max(0.0, min(100.0, level)) / 100.0), None)
    if hr != 0:
        log("[audio] SetMasterVolumeLevelScalar(%.0f) 失败 hr=0x%08X"
            % (level, hr & 0xFFFFFFFF))
    return hr == 0


def refresh_endpoint_if_changed(reset_baseline=True):
    """默认输出设备变了就重建端点。

    不检测会踩一个很隐蔽的坑：`audio_endpoint` 缓存的是「第一次拿到的那个设备」
    的 COM 指针。插拔蓝牙/耳机后默认设备换成另一个，旧指针读到的是旧设备的状态
    （通常一直是非静音），于是判断「音量没变」→ 不复位 → 新设备真的静音了，
    而且之后再按也不会恢复。

    reset_baseline=False 用于按键处理途中：此时设备可能刚换、状态已被按键改过，
    不能用当时读到的值当基线（应该由调用方按「toggle 取反」推导）。
    """
    global EXPECTED_MUTE
    cur = default_device_id()
    cached = getattr(_TLS, "dev_id", None)
    if cur is None or cur == cached:
        return False
    first_time = cached is None          # 该线程首次建端点，不算「设备变化」
    _TLS.vol = None
    _TLS.failed = False
    _TLS.dev_id = None
    m = get_mute()                       # 会触发按新设备重建
    if m is not None and reset_baseline:
        EXPECTED_MUTE = m
    if first_time:
        log("音频端点就绪，静音基线 %s" % m)
    else:
        log("默认输出设备已变化，重建音频端点%s"
            % ("，静音基线重置为 %s" % m if (reset_baseline and m is not None) else ""))
    return True


def refresh_expected_mute():
    """记录「按键前应有的静音状态」，只在启动时调用一次。

    运行期间**不做**轮询：任何在主线程上跑的阻塞调用（COM 尤其）都会让
    低级钩子的回调排队，超过系统阈值后这一次事件被跳过，VK 0xAD 直接漏给
    系统 —— 表现就是静音键偶尔真的静音并弹 OSD。

    代价是：用户运行期间用物理键盘/系统面板改过静音，这个基线会过期，
    下次按遥控器静音键时会恢复到过期的值（一次性偏差）。比起漏键让音量
    真的变化，这个代价可以接受。
    """
    global EXPECTED_MUTE
    if not audio_endpoint():
        return
    m = get_mute()
    if m is not None:
        EXPECTED_MUTE = m


CFG = None
HWND = None
TRAY_HWND = None
TRAY_NID = None
FLAG_QUIT = False
CLS_NAME = ctypes.c_wchar_p()


# ---------------- Raw Input ----------------
class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT),
                ("dwFlags", wintypes.DWORD), ("hwndTarget", wintypes.HWND)]


u32.GetRawInputData.argtypes = (wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
                                ctypes.POINTER(wintypes.UINT), wintypes.UINT)
u32.GetRawInputData.restype = wintypes.UINT
u32.GetRawInputDeviceInfoW.argtypes = (wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
                                       ctypes.POINTER(wintypes.UINT))
u32.GetRawInputDeviceInfoW.restype = wintypes.UINT
u32.RegisterRawInputDevices.argtypes = (ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT)
u32.RegisterRawInputDevices.restype = wintypes.BOOL

LABEL_CACHE = {}


def device_is_target(handle_int):
    """按设备路径判断是不是这支遥控器。句柄一律用普通 int（c_void_p 不可哈希）。"""
    if handle_int in LABEL_CACHE:
        return LABEL_CACHE[handle_int]
    n = wintypes.UINT(0)
    u32.GetRawInputDeviceInfoW(handle_int, RIDI_DEVICENAME, None, ctypes.byref(n))
    ok = False
    if n.value:
        buf = ctypes.create_unicode_buffer(n.value + 2)
        if u32.GetRawInputDeviceInfoW(handle_int, RIDI_DEVICENAME, ctypes.byref(buf),
                                      ctypes.byref(n)):
            path = buf.value.lower()
            ok = bool(re.search(r"vid_%s&pid_%s" % (CFG.vid, CFG.pid), path))
            if not ok:
                log("忽略非目标设备: ...%s" % path[-40:])
    LABEL_CACHE[handle_int] = ok
    return ok


def parse_consumer(data):
    """消费者页报文 → usage。带 Report ID 时是 [id, lo, hi]。"""
    if len(data) >= 3:
        return data[1] | (data[2] << 8)
    if len(data) >= 2:
        return data[0] | (data[1] << 8)
    return 0


# ---------------- 后台任务队列 ----------------
# 静音键的处理（COM 读音量 + 托盘刷新 + 气泡）不能留在主线程：
# 低级键盘钩子的回调跑在主线程上，主线程一忙，钩子回调就开始排队，
# 超过系统阈值（默认 300ms）后 Windows 会跳过这一次钩子，VK 0xAD 直接漏给
# 系统 —— 表现就是「静音键偶尔真的静音并弹 OSD」。实测连续快速按两下时，
# 第二次必漏。所以主线程只往队列里丢一个任务就返回。
_WORK_Q = queue.Queue()


def handle_mute_key(allow_toggle=True):
    """静音键的全部逻辑，跑在后台线程，绝不占用主线程。

    allow_toggle=False 用于「这次静音键只是用来结束语音」的情形：
    不切换模式，但音量复位照做 —— 驱动层那一下真静音已经发生了。
    """
    if CFG.silent_key != "mode":
        if CONSUMER_OWNED:
            tap_key(VK_MUTE, extra=MAGIC_EXTRA)
        log("静音键 → 原生静音")
        return
    if CFG.keep_mute_native:
        # 不拦 VK 0xAD：驱动层 toggle 一次（静音）、shell 处理键盘消息再 toggle 一次
        # （取消静音），正常会互相抵消、音量不动，只会闪一下 OSD。
        # 但系统偶尔忙，第二次没跟上就只剩一次 toggle、音量真的静音 —— 所以
        # 等两次都落地之后再兜底检查一遍，仍然是静音就补回来。
        before = EXPECTED_MUTE
        txt = toggle_mode() if allow_toggle else mode_text()
        log("静音键 → 切换上/下键模式：现在%s" % txt)
        time.sleep(0.15)                 # 等两次 toggle 都落地（间隔约 40ms）
        m = get_mute()
        if before is not None and m is not None and m != before:
            if set_mute(before):
                log("  兜底：两次 toggle 未抵消（现在=%s），已恢复为 %s" % (m, before))
            else:
                log("  兜底：音量停在 %s，复位失败" % m)
        return
    # 先确认端点还指向当前默认设备：插拔蓝牙/耳机后缓存会失效，
    # 旧指针读到的是旧设备状态，会导致「检测不到静音、于是不复位」
    device_changed = refresh_endpoint_if_changed(reset_baseline=False)
    before = EXPECTED_MUTE          # 按键前应有的状态
    actual = get_mute()             # 现在（驱动层通常已经改过了）
    if device_changed and actual is not None:
        # 设备刚换过，基线不可信。但静音键是 toggle：
        # 按键后的状态取反，就是按键前的状态。
        before = not actual
    elif before is not None and actual is not None and actual == before:
        # 驱动层可能还差几毫秒才落地，等一拍再复读，避免漏判
        time.sleep(0.03)
        actual = get_mute()
    # 先把音量救回来，再刷托盘 —— 托盘刷新要几十毫秒，放在前面会拉长静音窗口
    if not CONSUMER_OWNED and before is not None:
        # 蓝牙 AVRCP 是异步链路：驱动层发出的 Mute 要几十到几百毫秒才到音箱。
        # 立刻 Unmute 会和它在设备侧抢先后（实测：端点复位成功、声音仍是静的）。
        # 先等这条 Mute 落地，再发同步，设备侧才会最终停在「未静音」。
        if actual is not None and actual != before and is_bluetooth_output():
            # 只有蓝牙输出需要等 AVRCP 往返；板载/USB 是同步的，
            # 在这里等只会把本来几毫秒的断音拉成 0.6 秒。
            time.sleep(0.6)
        ok = set_mute(before)
        if not ok:
            time.sleep(0.03)
            ok = set_mute(before)      # 音频服务偶尔拒绝紧接着的第二次调用
        if actual is not None and actual != before:
            if ok:
                log("静音键：音量被驱动层改成 %s，已复位为 %s" % (actual, before))
            else:
                log("静音键：音量被驱动层改成 %s，复位失败" % actual)
        elif ok:
            log("静音键：端点状态未变，已主动同步 %s（蓝牙设备需要这一步）" % before)
        else:
            log("静音键：同步静音状态失败（蓝牙设备可能仍静音）")
    if allow_toggle:
        txt = toggle_mode()
        log("静音键 → 切换上/下键模式：现在%s" % txt)
    else:
        log("静音键：本次只结束语音，模式保持%s" % mode_text())


def work_loop():
    while True:
        try:
            item = _WORK_Q.get(timeout=1.0)
        except queue.Empty:
            # 空闲时检查默认设备有没有换过（插拔蓝牙/耳机）。
            # 放在后台线程，不占主线程，也就不会拖慢钩子回调。
            try:
                refresh_endpoint_if_changed()
            except Exception as e:
                log("设备检查出错: %r" % (e,))
            continue
        if item is None:
            return
        try:
            if item[0] == "mute":
                handle_mute_key(item[1] if len(item) > 1 else True)
        except Exception as e:
            log("后台任务出错: %r" % (e,))


# ---------------- 音量键改建：守住原音量 + 按住连发 ----------------
# 报文实测（tools/volhold_probe.py，6.5 秒长按）：按住期间设备只发 1 条「按下」，
# 松手才发 1 条 0x0000 —— 它不像键盘页那样每 30ms 连发。看到的音量一直在变，
# 是 Windows 自己在 HID 驱动层按约 15 步/秒改，设备一条都没有补发。
# 所以这两件事都得程序自己补：
#   1. 动作连发：按下时执行一次，之后按系统键盘的重复节奏补发，收到 0x0000 停；
#   2. 音量守住：改建后系统仍会先改音量，只能在按住期间反复写回。
VOL_GUARD_INTERVAL = 0.03    # 系统约 66ms 一步，必须比它快才盖得回去
VOL_SETTLE = 0.40            # 松手后再守一会儿，收掉系统队列里剩余的步
VOL_SESSION_MAX = 20.0       # 收不到归零时的兜底（丢报文、设备断开）
VOL_IDLE_POLL = 0.5          # 空闲时只读不写，跟随物理键盘/系统面板的改动

_VOL_LOCK = threading.Lock()
_VOL_SESSION = None          # {"target": 原值, "stop_at": 收尾时刻}
_VOL_BASELINE = [None]       # 最近一次稳定音量：空闲时刷新，按住期间冻结
_VOL_ENDED_AT = [0.0]        # 上一次守住结束的时刻（收尾后短时间内不信读数）
_VOL_WAKE = threading.Event()


def volume_baseline():
    return _VOL_BASELINE[0]


def start_volume_session():
    """按住音量键：开始守住基准音量，返回目标值（取不到返回 None）。

    目标取空闲时维护的基准，**不在这一刻现读**。0.0.6 首版每条报文都现读，
    读到的是「系统已经改下去的值」，于是 24%→14%→12% 一路棘轮下滑。
    """
    global _VOL_SESSION
    target = _VOL_BASELINE[0]
    if target is None:
        target = get_volume()            # 启动后还没轮询过，退一步现读
    if target is None:
        return None
    with _VOL_LOCK:
        _VOL_SESSION = {"target": target,
                        "stop_at": time.time() + VOL_SESSION_MAX}
    _VOL_WAKE.set()
    return target


def end_volume_session():
    """收到归零（松手）：再守 VOL_SETTLE 秒，然后写一次、读回校验。"""
    with _VOL_LOCK:
        if _VOL_SESSION is None:
            return
        _VOL_SESSION["stop_at"] = min(_VOL_SESSION["stop_at"],
                                      time.time() + VOL_SETTLE)
    _VOL_WAKE.set()


def volume_guard_loop():
    """常驻线程：按住期间反复写回基准；空闲时只读、跟随外部改动。

    不放在主线程 —— COM 调用会拖住低级钩子回调（超 300ms 会被系统摘钩）；
    也不每次按键新建线程 —— 那样每按一下都要重建一次 COM 端点。
    """
    global _VOL_SESSION
    last_dev_check = 0.0
    while True:
        try:
            with _VOL_LOCK:
                s = _VOL_SESSION
            if s is None:
                _VOL_WAKE.wait(VOL_IDLE_POLL)
                _VOL_WAKE.clear()
                now = time.time()
                # 插拔耳机/蓝牙后缓存的端点会指向旧设备，定期重建一次
                # （静音键那边也有同样的检查，各线程各一份端点）
                if now - last_dev_check > 2.0:
                    last_dev_check = now
                    refresh_endpoint_if_changed(reset_baseline=False)
                # 空闲只读不写：用户用物理键盘调音量时基准要跟着走，
                # 否则下一次按音量键会把他自己调的数值顶回去。
                # 刚收尾的 1.5 秒内先不跟：系统队列里若还有迟到的步，
                # 跟上去就等于把漏掉的那一格固化成了新基准。
                v = get_volume()
                if v is not None and now - _VOL_ENDED_AT[0] > 1.5:
                    _VOL_BASELINE[0] = v
                continue
            if time.time() < s["stop_at"]:
                set_volume(s["target"])      # 无条件写回，不依赖「读到偏离」
                _VOL_WAKE.wait(VOL_GUARD_INTERVAL)
                _VOL_WAKE.clear()
                continue
            # 收尾：写回 + 读回校验，把系统队列里剩下的步也盖掉
            ok = False
            for _ in range(6):
                set_volume(s["target"])
                v = get_volume()
                if v is not None and abs(v - s["target"]) <= 0.6:
                    ok = True
                    break
                time.sleep(0.05)
            with _VOL_LOCK:
                if _VOL_SESSION is s:
                    _VOL_SESSION = None
            if ok:
                _VOL_BASELINE[0] = s["target"]
            _VOL_ENDED_AT[0] = time.time()
            log("音量守住：回到 %.0f%%%s"
                % (s["target"], "" if ok else "（校验未通过，可能被外部改动）"))
        except Exception as e:
            log("[volume] 回拨线程出错: %r" % (e,))
            time.sleep(0.2)


# ---------------- 音量键按住连发 ----------------
# 设备不会连发，所以按住时由程序按系统键盘的重复节奏补发。
# 延迟与间隔直接读系统设置（控制面板 → 键盘 → 重复延迟 / 重复速度），
# 用户改了系统节奏，遥控器跟着变。
SPI_GETKEYBOARDDELAY = 0x0016
SPI_GETKEYBOARDSPEED = 0x000A

REPEAT_SKIP_KINDS = {"voice", "toggle_mode"}   # 连发会把它们点成开关，来回切换


def keyboard_repeat_params():
    """(首次延迟 ms, 重复间隔 ms)，取自系统键盘设置。"""
    delay_idx = wintypes.UINT()
    speed = wintypes.UINT()
    delay_ms, interval = 500.0, 33.3
    try:
        if u32.SystemParametersInfoW(SPI_GETKEYBOARDDELAY, 0,
                                     ctypes.byref(delay_idx), 0):
            delay_ms = (delay_idx.value + 1) * 250.0     # 0~3 → 250/500/750/1000ms
        if u32.SystemParametersInfoW(SPI_GETKEYBOARDSPEED, 0,
                                     ctypes.byref(speed), 0):
            rate = 2.5 + speed.value * 27.5 / 31.0       # 2.5~30 次/秒
            interval = 1000.0 / rate
    except Exception as e:
        log("[repeat] 读系统键盘设置失败，用默认 500ms/33ms: %r" % (e,))
    return delay_ms, interval


_REPEAT_LOCK = threading.Lock()
_REPEAT = {"act": None, "next": 0.0, "interval": 0.033, "until": 0.0, "count": 0}
# [待打印的补发次数, 停止原因]。停止可能发生在钩子回调里（其他按键打断），
# 那里不能写日志（会拖住钩子），所以只记数，交给连发线程自己打。
_REPEAT_REPORT = [0, ""]
_REPEAT_WAKE = threading.Event()


def repeatable(act):
    kind, target, _ = act
    if kind in REPEAT_SKIP_KINDS:
        return False
    if kind == "multi":
        return all(repeatable(sub) for sub in target)
    return True


def start_volume_repeat(act):
    """按下音量键后挂上连发；不可连发的类型（语音/切模式）只执行一次。"""
    if not repeatable(act):
        return
    delay_ms, interval_ms = keyboard_repeat_params()
    now = time.time()
    with _REPEAT_LOCK:
        _REPEAT.update({"act": act, "count": 0,
                        "next": now + delay_ms / 1000.0,
                        "interval": interval_ms / 1000.0,
                        "until": now + VOL_SESSION_MAX})
    _REPEAT_WAKE.set()


def stop_volume_repeat(reason=""):
    with _REPEAT_LOCK:
        if _REPEAT["act"] is None:
            return
        _REPEAT["act"] = None
        if _REPEAT["count"]:
            _REPEAT_REPORT[0] = _REPEAT["count"]
            _REPEAT_REPORT[1] = reason or "松手"
        _REPEAT["count"] = 0
    _REPEAT_WAKE.set()


def volume_repeat_loop():
    """常驻线程：按住音量键期间按系统节奏补发动作。

    注入一轮约 18ms（fast 版组合键），所以间隔取系统设置值；
    注入耗时超过间隔时会自然退化成「接着发」，不会堆积。

    停止原因与补发次数在这里打日志 —— stop_volume_repeat 可能被钩子回调调用，
    那里绝不能写日志（会拖住回调，超 300ms 钩子会被系统摘掉）。
    """
    while True:
        try:
            n_report, why = _REPEAT_REPORT[0], _REPEAT_REPORT[1]
            if n_report:
                _REPEAT_REPORT[0] = 0
                log("按住连发：共补发 %d 次（%s）" % (n_report, why))
            with _REPEAT_LOCK:
                act = _REPEAT["act"]
                nxt = _REPEAT["next"]
                interval = _REPEAT["interval"]
                until = _REPEAT["until"]
            if act is None:
                _REPEAT_WAKE.wait(0.5)
                _REPEAT_WAKE.clear()
                continue
            now = time.time()
            if now >= until:
                stop_volume_repeat("超时")
                continue
            if now >= nxt:
                run_action(act, quiet=True, fast=True)
                with _REPEAT_LOCK:
                    if _REPEAT["act"] is act:      # 期间没被别的按键停掉
                        # 用 nxt 累加而不是 now 重设：Windows 的等待粒度约 15ms，
                        # 重设会把这一抖动画进节拍，实际掉到 20 次/秒（实测 46ms）。
                        # 累加则抖动在下一轮被吸收，平均节拍贴着系统设置走。
                        # 但如果落后超过两拍（注入被卡住），不追赶，直接重新对齐 ——
                        # 否则会一口气补发一串，表现为「瞬间撤销好几步」。
                        late = nxt + interval
                        if now - late > interval * 2:
                            late = now + interval
                        _REPEAT["next"] = late
                        _REPEAT["count"] += 1
                continue
            _REPEAT_WAKE.wait(min(0.008, nxt - now))
            _REPEAT_WAKE.clear()
        except Exception as e:
            log("[repeat] 连发线程出错: %r" % (e,))
            stop_volume_repeat("出错")
            time.sleep(0.05)


def handle_volume_key(usage):
    """遥控器音量 + / -：改建动作 + 按住连发 + 守住原音量。

    这颗键按住时设备只发一条报文（实测 6.5 秒长按也只有 1 条），所以：
      · 动作只执行一次不够 → 交给 volume_repeat_loop 按系统键盘节奏补发；
      · 系统仍会按自己的节奏改音量 → 交给 volume_guard_loop 按住期间守回基准。

    两条规则不变（0.0.6 方案 5.4）：
    1. 只对「改建过」的音量键介入；没配动作就一个字节都不碰。
    2. 语音进行中按它 → 结束语音，改建的动作不执行（和所有键一致）。
    """
    global _last_vol_log
    sign = "+" if usage == USAGE_VOL_UP else "-"
    act = page_actions(CUSTOM_CONSUMER_ACTIONS).get(usage)
    cut_voice = False
    if VOICE.held:
        VOICE.release("被音量键打断")
        cut_voice = True
    if act is None:
        stop_volume_repeat("未改建")
        if CONSUMER_OWNED:
            # --own 把系统默认行为一起关掉了，补发等价的原生 VK 才听得到音量变化
            tap_key(VK_VOLUME_UP if usage == USAGE_VOL_UP else VK_VOLUME_DOWN,
                    extra=MAGIC_EXTRA)
        now = time.time()
        if now - _last_vol_log > 1.0:
            _last_vol_log = now
            log("音量%s（未改建，原样交给系统）" % sign)
        return
    target = start_volume_session()
    if not cut_voice:
        run_action(act)
        start_volume_repeat(act)
    now = time.time()
    if now - _last_vol_log > 1.0:
        _last_vol_log = now
        held_text = "" if cut_voice or not repeatable(act) else "，按住连发"
        log("%s%s；音量守回 %s"
            % (act[2] if not cut_voice else "音量%s 只用于结束语音" % sign,
               held_text,
               "%.0f%%" % target if target is not None else "失败"))


def on_raw_input(lparam):
    global _last_vol_log, _RC_RB_TS, _RC_RB_FRESH
    size = wintypes.UINT(SIZEOF_RAWINPUTHEADER)
    u32.GetRawInputData(lparam, RID_INPUT, None, ctypes.byref(size), SIZEOF_RAWINPUTHEADER)
    if not size.value:
        return
    buf = ctypes.create_string_buffer(size.value)
    got = u32.GetRawInputData(lparam, RID_INPUT, ctypes.byref(buf),
                              ctypes.byref(size), SIZEOF_RAWINPUTHEADER)
    if got == 0 or got == 0xFFFFFFFF:
        return
    raw = bytes(bytearray(buf[:got]))
    if len(raw) < SIZEOF_RAWINPUTHEADER + 8:
        return

    dw_type = int.from_bytes(raw[0:4], "little")
    if dw_type == RIM_TYPEMOUSE:
        # 飞鼠开启时 OK 不发消费者页报文，而是这颗遥控器发出的鼠标左键。
        # 只认目标设备的左键按下，松开不触发，避免一次点击执行两次。
        handle = int.from_bytes(raw[8:16], "little")
        if not device_is_target(handle):
            return
        off = SIZEOF_RAWINPUTHEADER
        if len(raw) < off + 8:
            return
        flags = int.from_bytes(raw[off + 4:off + 6], "little")
        # 飞鼠开着时返回键短按改发鼠标页右键 —— 这条通道只有 Raw Input 看得到。
        # 记下时刻给主线程判定用：钩子比这条报文早约 0.4ms，只能事后对照。
        if flags & RI_MOUSE_RIGHT_BUTTON_DOWN:
            _RC_RB_TS = time.perf_counter()
            _RC_RB_FRESH = True
        if KEY_MODE in custom_mode.PAGE_MODES and (flags & RI_MOUSE_LEFT_BUTTON_DOWN):
            stop_volume_repeat("OK 键")
            if VOICE.held:
                VOICE.release("被 OK 键打断")
                return
            act = page_actions(CUSTOM_MOUSE_ACTIONS).get(1)
            if act is not None:
                run_action(act)
        return
    if dw_type != RIM_TYPEHID:
        return
    handle = int.from_bytes(raw[8:16], "little")
    if not device_is_target(handle):
        return

    n = int.from_bytes(raw[24:28], "little")      # dwSizeHid
    if n <= 0:
        return
    off = SIZEOF_RAWINPUTHEADER + 8
    if len(raw) < off + n:
        return
    data = raw[off:off + n]

    usage = parse_consumer(data)
    if CFG.debug:
        log("  收到报文 len=%d  %s  → usage=0x%04X" % (len(data), data.hex(" "), usage))
    if len(data) != 3:
        # 非消费者页格式（例如 17 字节的厂商私有报文），调试模式下只记录不处理
        return
    # 音量加减：变化发生在 HID 驱动/系统那一层，钩子拦不住，只能事后回拨。
    # 只在这个键被改建过时介入；没改建就一个字节都不碰（见 0.0.6 方案 5.4）。
    if usage in (USAGE_VOL_UP, USAGE_VOL_DOWN):
        handle_volume_key(usage)
        return
    # 按了别的键：音量键的按住连发到此为止（连发只在「正按着它」时有效）
    stop_volume_repeat("其他按键")
    # 自定义页：OK/麦克风优先走用户配置；没配就保持原生（系统本来就丢弃）。
    if KEY_MODE in custom_mode.PAGE_MODES:
        act = page_actions(CUSTOM_CONSUMER_ACTIONS).get(usage)
        if act is not None:
            run_action(act)
            return
        if usage in (USAGE_VOICE, USAGE_OK):
            return
    if usage == USAGE_VOICE:
        if CFG.voice:
            # 这支遥控器不会报告松手（按下后 100ms 就归零，之后静默），
            # 所以两种模式都靠两次按键划定起止：第一次开始，第二次结束。
            # 「开始」这一侧不再直接注入，先让 voice_start 确认光标在输入框里。
            if VOICE.held:
                VOICE.release("再次按下")
            else:
                voice_start()
    elif usage == 0:
        # 归零报文就是消费者页的「松手」：语音 hold 模式在这里收尾，
        # 音量键的按住连发到这里停，音量守卫再守 VOL_SETTLE 秒收尾。
        if CFG.voice_mode == "hold":
            VOICE.release()
        stop_volume_repeat("松手")
        end_volume_session()
    elif usage == USAGE_MUTE:
        # 语音进行中：这个键只用来结束语音，不切换模式。
        # 两条通道谁先到不确定，两边都覆盖：
        #   · 报文先到（held 仍是 True）→ 这里直接结束语音
        #   · 钩子先到 → 它已经结束语音并留了抑制标记，这里取用
        # 但「复位音量」必须照做：驱动层那一下真静音已经发生了，
        # 跳过整个处理会让音量卡在静音状态。
        allow_toggle = True
        if VOICE.held:
            VOICE.release("被静音键打断")
            allow_toggle = False
        elif take_mute_suppression():
            log("静音键：本次只用于结束语音，不切换模式")
            allow_toggle = False
        # 只投递任务、立刻返回。这里跑在主线程上，任何耗时操作（COM、托盘、
        # 气泡）都会牵连正在排队的钩子回调，进而让下一次 VK 0xAD 漏给系统。
        _WORK_Q.put(("mute", allow_toggle))
    elif usage == USAGE_BACK:
        # 返回键的动作由键盘钩子（VK 0xA6）负责，这条只作调试记录
        if CFG.debug:
            log("返回键消费者页报文（由钩子处理）")
    elif usage == USAGE_OK:
        # 只会在飞鼠关闭时出现；飞鼠开启时这个键直接变成鼠标左键，走不到这里
        if VOICE.held:
            # OK 键不产生任何键盘事件（系统直接丢弃），钩子那条通路看不到它，
            # 所以「说话时按任何键都算松手」这条规则要在这里单独补一次。
            # 与钩子里的收尾保持一致：只结束语音，OK 本身的动作不执行。
            VOICE.release("被 OK 键打断")
            return
        if KEY_MODE == "precise":
            # 精准鼠标：飞鼠关时 OK 就是左键 —— 这个模式下用户要的是「不离开
            # 遥控器也能点」，Alt+Tab 与回车在别的模式里已经有了。
            tap_mouse("left")
            log("OK 键 → 鼠标左键（精准鼠标模式）")
        elif CFG.ok_mode == "alt-tab":
            if ALT_TAB_ARMED:
                alt_tab_commit("再次按下")
            else:
                alt_tab_open()
        elif CFG.ok_mode == "enter":
            tap_key(VK_RETURN)
            log("OK 键 → 回车")
    elif usage == USAGE_PLAY_PAUSE:
        # 播放键的动作由键盘钩子（VK 0xB3）负责，这条只作调试记录。
        # 但「说话时按任何键都算松手」这条规则要在这里补：播放键在飞鼠某些
        # 状态下只发消费者页报文，钩子看不到它，不补就会「语音继续录 + 触发播放」。
        if VOICE.held:
            VOICE.release("被播放键打断")
            return
        if CFG.debug:
            log("播放键消费者页报文（由钩子处理）")
    else:
        # 其余消费者码原样交给系统，只在调试时记录
        if CFG.debug:
            log("其他消费者码 0x%04X（未处理）" % usage)


# ---------------- 低级键盘钩子 ----------------
class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                ("dwExtraInfo", _ULONG_PTR)]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
_hook_ref = None      # 必须留全局引用，否则被 GC 后钩子失效


def low_level_proc(n_code, w_param, l_param):
    if n_code == 0:
        kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
        # 自己注入的事件带着 MAGIC_EXTRA 标记，一律原样放行。
        # 不加这一步会自噬：观看模式想「放行原生播放键」，注入的 0xB3 会被本钩子
        # 再拦一次变成回车；静音回拨注入的 0xAD 也会被自己吃掉。
        if kb.dwExtraInfo == MAGIC_EXTRA:
            return u32.CallNextHookEx(None, n_code, w_param, l_param)
        # 说明页正在采集快捷键：把所有键盘事件吞掉，只把按键内容交给捕获状态。
        # 必须放在 preempt_stages 之前，否则语音/Alt+Tab 收尾会抢走这次按键。
        if CONTROL is not None and CONTROL.state.active:
            vk = kb.vkCode
            canon_mod = custom_mode.normalize_mod(vk)
            if canon_mod:
                vk = canon_mod   # 0xA0/0xA1/0xFC 等变体统一成规范修饰键
            if w_param in (0x0100, 0x0104):        # 按下（含系统键）
                if vk in custom_mode.MOD_VKS:
                    # 修饰键按下只累积，不在这里收尾；否则 Ctrl+Shift+Z 会在 Shift 处提前结束。
                    # 单个修饰键或 Ctrl+Shift 这样的组合，在松开修饰键时收尾（见下面 key up）。
                    CONTROL.state.mod_down(vk)
                else:
                    CONTROL.state.key(vk)
            else:
                # 捕获中松开修饰键：若组合还没结束，就把它作为单个/末尾键收尾。
                if vk in custom_mode.MOD_VKS and CONTROL.state.mods:
                    CONTROL.state.key(vk)
                else:
                    CONTROL.state.mod_up(vk)
            return 1
        if w_param in (0x0100, 0x0104):        # 只在按下时判断，松开不重复触发
            if CFG.debug_keys:
                log("钩子看到按键 VK=0x%02X（录音中=%s，AltTab=%s）"
                    % (kb.vkCode, VOICE.held, ALT_TAB_ARMED))
            try:
                if preempt_stages(kb.vkCode):
                    # 这个键被用来收尾了，动作不再执行（否则语音刚上屏时
                    # 一个方向键/退格就会改掉刚说出来的那句话）
                    return 1
            except Exception as e:
                log("抢占逻辑出错: %r" % (e,))
        # 观看模式下，上/下键不发给系统，改成滚轮（这条是特殊行为，不进映射表）
        if KEY_MODE == "watch" and kb.vkCode in (VK_UP, VK_DOWN):
            if w_param in (0x0100, 0x0104) and HWND:
                u32.PostMessageW(HWND, WM_APP_KEYMAP, kb.vkCode, 0)
            return 1
        # 只吃掉原键、动作走另一条通道（静音键的切换由消费者页 0x00E2 触发）
        if kb.vkCode in INTERCEPT_ONLY:
            if CFG.debug_keys and w_param in (0x0100, 0x0104):
                # 钩子回调里写日志本身就是阻塞源，只在显式诊断时开
                log("钩子拦截 0x%02X（dwExtraInfo=0x%X）" % (kb.vkCode, kb.dwExtraInfo))
            return 1
        act = KEY_ACTIONS_BY_MODE.get(KEY_MODE, {}).get(kb.vkCode)
        if act is not None:
            if act[0] == "mouse_move":
                # 鼠标移动要知道「现在哪几颗键还按着」，所以按下与松开都在钩子里
                # 登记；不注入、也不转给消息循环 —— 每一步由定时器发。
                if w_param in (0x0100, 0x0104):
                    pointer_press(kb.vkCode, act[1])
                else:
                    pointer_release(kb.vkCode)
                return 1
            # 不在这里做注入：钩子回调有 300ms 超时限制（超时会被系统静默摘除），
            # 转给消息循环处理，回调立刻返回。
            if w_param in (0x0100, 0x0104):        # WM_KEYDOWN / WM_SYSKEYDOWN
                if HWND:
                    u32.PostMessageW(HWND, WM_APP_KEYMAP, kb.vkCode, 0)
            return 1        # 表里有的键一律吃掉原功能
    return u32.CallNextHookEx(None, n_code, w_param, l_param)


# ---------------- 窗口与消息循环 ----------------
WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)
u32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
u32.DefWindowProcW.restype = ctypes.c_ssize_t
# 完整声明签名：句柄类参数若走默认的 c_int，x64 下会被判成「int too long to convert」
u32.SetTimer.argtypes = (wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p)
u32.SetTimer.restype = ctypes.c_size_t
u32.SystemParametersInfoW.argtypes = (wintypes.UINT, wintypes.UINT,
                                      ctypes.c_void_p, wintypes.UINT)
u32.SystemParametersInfoW.restype = wintypes.BOOL
u32.KillTimer.argtypes = (wintypes.HWND, ctypes.c_size_t)
u32.KillTimer.restype = wintypes.BOOL
u32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                wintypes.DWORD, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p)
u32.CreateWindowExW.restype = wintypes.HWND
u32.RegisterClassW.argtypes = (ctypes.c_void_p,)
u32.RegisterClassW.restype = wintypes.ATOM
# 必须声明 argtypes：c_int 装不下 64 位的 LPARAM，否则每个非 0xB3 的按键都会
# 在钩子里抛 OverflowError（异常返回 0，等于放行，表现为「能用但一直报错」）。
u32.CallNextHookEx.argtypes = (ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
u32.CallNextHookEx.restype = ctypes.c_ssize_t
u32.SetWindowsHookExW.restype = ctypes.c_void_p

# 找浏览器里的说明页窗口（托盘双击时不重复开标签，改为把已有窗口带到前台）
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
u32.EnumWindows.argtypes = (WNDENUMPROC, wintypes.LPARAM)
u32.EnumWindows.restype = wintypes.BOOL
u32.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
u32.GetWindowTextW.restype = ctypes.c_int
u32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
u32.ShowWindow.restype = wintypes.BOOL
u32.SetForegroundWindow.argtypes = (wintypes.HWND,)
u32.SetForegroundWindow.restype = wintypes.BOOL
u32.IsIconic.argtypes = (wintypes.HWND,)
u32.IsIconic.restype = wintypes.BOOL
SW_RESTORE = 9


def wndproc(hwnd, msg, wparam, lparam):
    global _last_wheel_log
    if msg == WM_TRAYICON:
        global _PENDING_CLICK
        ev = lparam & 0xFFFF
        if ev == 0x0202:                 # WM_LBUTTONUP：单击切模式 / 双击看说明
            if _PENDING_CLICK:
                _PENDING_CLICK = False
                u32.KillTimer(hwnd, TIMER_SINGLE_CLICK)
                open_help()
            else:
                _PENDING_CLICK = True
                u32.SetTimer(hwnd, TIMER_SINGLE_CLICK, 350, None)
        elif ev == 0x0205:               # WM_RBUTTONUP：右键菜单
            show_tray_menu(hwnd)
        return 0

    if msg == WM_TIMER and wparam == TIMER_SINGLE_CLICK:
        u32.KillTimer(hwnd, TIMER_SINGLE_CLICK)
        if _PENDING_CLICK:
            _PENDING_CLICK = False
            toggle_mode()
        return 0
    if msg == WM_TIMER and wparam == TIMER_POINTER:
        try:
            pointer_tick()
        except Exception as e:
            # 出错就整个停下：留着定时器会一直报错，而鼠标可能已经卡在半路。
            log("鼠标移动出错，已停止: %r" % (e,))
            pointer_stop_all()
        return 0
    if msg == WM_APP_RC_RBTN:
        # 鼠标钩子吞下了一次右键，主线程在这里等报文到齐（约 1-3ms）再判来源
        if wparam == 1:
            rc_rb_resolve(hwnd)
        return 0
    if msg == WM_COMMAND_:               # 菜单项也可走 WM_COMMAND 投递
        handle_menu(wparam & 0xFFFF)
        return 0
    if msg == WM_INPUT:
        try:
            on_raw_input(lparam)
        except Exception as e:
            log("解析出错: %r" % (e,))
        return 0
    if msg == WM_APP_KEYMAP:
        if wparam in (VK_UP, VK_DOWN) and KEY_MODE == "watch":
            try:
                moved = tap_wheel(WHEEL_DELTA if wparam == VK_UP else -WHEEL_DELTA)
                if moved and time.time() - _last_wheel_log > 1.0:
                    _last_wheel_log = time.time()
                    log("上/下键 → 滚轮（观看模式）")
            except Exception as e:
                log("注入滚轮失败: %r" % (e,))
            return 0
        # 按下时的模式快照：消息排队期间用户可能又切了模式
        act = KEY_ACTIONS_BY_MODE.get(KEY_MODE, {}).get(wparam)
        if act is not None:
            try:
                run_action(act)
            except Exception as e:
                log("注入失败（%s）: %r" % (act[2], e))
        return 0
    return u32.DefWindowProcW(hwnd, msg, wparam, lparam)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


def make_message_window():
    """注册普通窗口类，再创建一个 message-only 窗口（父窗口 HWND_MESSAGE=-3）。"""
    global _wndproc_ref
    _wndproc_ref = WNDPROC(wndproc)
    hinst = k32.GetModuleHandleW(None)
    cls = "G10SBridgeWnd_%d" % os.getpid()

    wc = WNDCLASSW()
    wc.style = 0
    wc.lpfnWndProc = _wndproc_ref
    wc.hInstance = hinst
    wc.lpszClassName = cls
    if not u32.RegisterClassW(ctypes.byref(wc)):
        raise OSError(ctypes.get_last_error(), "RegisterClassW 失败")
    CLS_NAME.value = cls

    HWND_MESSAGE = wintypes.HWND(-3)
    hwnd = u32.CreateWindowExW(0, cls, "bridge", 0, 0, 0, 0, 0,
                               HWND_MESSAGE, None, hinst, None)
    if not hwnd:
        raise OSError(ctypes.get_last_error(), "创建消息窗口失败")
    return hwnd


# ---------------- 托盘图标 ----------------
class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_byte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
                ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
                ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
                ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD),
                ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
                ("uVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
                ("dwInfoFlags", wintypes.DWORD), ("guidItem", _GUID),
                ("hBalloonIcon", wintypes.HICON)]


shell32 = ctypes.WinDLL("shell32", use_last_error=True)
shell32.Shell_NotifyIconW.argtypes = (wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
shell32.Shell_NotifyIconW.restype = wintypes.BOOL
u32.LoadIconW.restype = ctypes.c_void_p
u32.LoadIconW.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
u32.LoadImageW.restype = ctypes.c_void_p
u32.LoadImageW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR, wintypes.UINT,
                           ctypes.c_int, ctypes.c_int, wintypes.UINT)
u32.CreatePopupMenu.restype = ctypes.c_void_p
u32.AppendMenuW.argtypes = (ctypes.c_void_p, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR)
u32.TrackPopupMenu.argtypes = (ctypes.c_void_p, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, wintypes.HWND, ctypes.c_void_p)
u32.DestroyMenu.argtypes = (ctypes.c_void_p,)
u32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)


def make_tray_window():
    """托盘需要一个「普通」窗口（消息专用窗口收不到托盘回调）。

    建成隐藏的 WS_POPUP，从不 ShowWindow，因此不可见也不占任务栏。
    """
    hinst = k32.GetModuleHandleW(None)
    WS_POPUP = 0x80000000
    hwnd = u32.CreateWindowExW(0, CLS_NAME.value, "bridge-tray", WS_POPUP,
                               0, 0, 0, 0, None, None, hinst, None)
    if not hwnd:
        raise OSError(ctypes.get_last_error(), "创建托盘窗口失败")
    return hwnd


_TRAY_ICONS = {}      # 缓存键 -> HICON，避免每次切模式都从磁盘读图标
_TRAY_CUSTOM_BUILTIN = ("app-custom-1.ico", "app-custom-2.ico")


# ---------------- 用户上传的托盘图标（png/jpg -> HICON）----------------
# 系统自带 GDI+ 就能解码 png/jpg 并转成 HICON，不必为这个功能引入 Pillow
# （exe 会大十几 MB）。GDI+ 是系统组件，PyInstaller 不需要打包它。
_gdiplus = None          # None=没试过；False=不可用；否则是 CDLL
_gdiplus_token = None


class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [("GdiplusVersion", wintypes.UINT),
                ("DebugEventCallback", ctypes.c_void_p),
                ("SuppressBackgroundThread", wintypes.BOOL),
                ("SuppressExternalCodecs", wintypes.BOOL)]


def _gdiplus_start():
    """初始化 GDI+；任何一步失败都返回 False，绝不让异常冒到托盘刷新路径上。"""
    global _gdiplus, _gdiplus_token
    if _gdiplus is not None:
        return _gdiplus
    try:
        lib = ctypes.WinDLL("gdiplus")
        lib.GdipCreateBitmapFromFile.argtypes = (ctypes.c_wchar_p,
                                                 ctypes.POINTER(ctypes.c_void_p))
        lib.GdipGetImageWidth.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.UINT))
        lib.GdipGetImageHeight.argtypes = (ctypes.c_void_p, ctypes.POINTER(wintypes.UINT))
        lib.GdipCreateBitmapFromScan0.argtypes = (
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        lib.GdipGetImageGraphicsContext.argtypes = (ctypes.c_void_p,
                                                    ctypes.POINTER(ctypes.c_void_p))
        lib.GdipSetCompositingMode.argtypes = (ctypes.c_void_p, ctypes.c_int)
        lib.GdipSetInterpolationMode.argtypes = (ctypes.c_void_p, ctypes.c_int)
        lib.GdipSetPixelOffsetMode.argtypes = (ctypes.c_void_p, ctypes.c_int)
        lib.GdipDrawImageRectRectI.argtypes = (
            ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,   # 目标矩形
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,   # 源矩形
            ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        lib.GdipCreateHICONFromBitmap.argtypes = (ctypes.c_void_p,
                                                  ctypes.POINTER(ctypes.c_void_p))
        lib.GdipDeleteGraphics.argtypes = (ctypes.c_void_p,)
        # GDI+ 里没有 GdipDeleteBitmap：Bitmap 也是 Image，统一用 GdipDisposeImage 释放
        lib.GdipDisposeImage.argtypes = (ctypes.c_void_p,)
        token = ctypes.c_void_p()
        inp = _GdiplusStartupInput(1, None, False, False)
        if lib.GdiplusStartup(ctypes.byref(token), ctypes.byref(inp), None) != 0:
            raise OSError("GdiplusStartup 返回非 0")
    except (OSError, AttributeError) as e:
        log("GDI+ 初始化失败（%r），上传的图标只能用 .ico" % (e,))
        _gdiplus = False
        return False
    _gdiplus, _gdiplus_token = lib, token
    return lib


def image_to_hicon(path, size=32):
    """png/jpg -> HICON：按原图中心正方形裁切，缩放到 size×size，保留透明。

    失败一律返回 None，调用方回退到内置图标 —— 换图标失败不该让程序看起来坏掉。
    """
    lib = _gdiplus_start()
    if not lib:
        return None
    src = ctypes.c_void_p()
    if lib.GdipCreateBitmapFromFile(ctypes.c_wchar_p(path), ctypes.byref(src)) != 0:
        return None
    try:
        w, h = wintypes.UINT(), wintypes.UINT()
        if (lib.GdipGetImageWidth(src, ctypes.byref(w)) != 0
                or lib.GdipGetImageHeight(src, ctypes.byref(h)) != 0
                or not w.value or not h.value):
            return None
        side = min(w.value, h.value)
        sx = (w.value - side) // 2
        sy = (h.value - side) // 2
        dst = ctypes.c_void_p()
        # PixelFormat32bppPARGB：带 alpha，托盘图标才不会出现黑底
        if lib.GdipCreateBitmapFromScan0(size, size, 0, 0x000E200B, None,
                                         ctypes.byref(dst)) != 0:
            return None
        try:
            gfx = ctypes.c_void_p()
            if lib.GdipGetImageGraphicsContext(dst, ctypes.byref(gfx)) != 0:
                return None
            try:
                lib.GdipSetCompositingMode(gfx, 1)      # SourceCopy：先清成透明
                lib.GdipSetInterpolationMode(gfx, 7)    # HighQualityBicubic
                lib.GdipSetPixelOffsetMode(gfx, 2)      # HighQuality
                lib.GdipDrawImageRectRectI(gfx, src, 0, 0, size, size,
                                           sx, sy, side, side, 2,
                                           None, None, None)   # UnitPixel
            finally:
                lib.GdipDeleteGraphics(gfx)
            hicon = ctypes.c_void_p()
            if lib.GdipCreateHICONFromBitmap(dst, ctypes.byref(hicon)) != 0:
                return None
            return hicon.value
        finally:
            lib.GdipDisposeImage(dst)
    finally:
        lib.GdipDisposeImage(src)


def page_icon_file(i):
    """该页上传的图标文件绝对路径；没上传或文件不在返回空串。"""
    name = custom_mode.page_entry(CUSTOM_CFG, i).get("icon") or ""
    if not name:
        return ""
    path = custom_mode.icon_path(name)
    return path if os.path.exists(path) else ""


def _icon_cache_key(path):
    """带修改时间：换图标立刻生效，不用重启程序，也不会每次重读。"""
    try:
        st = os.stat(path)
        return (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return (path, 0, 0)


def _load_builtin_icon(name):
    key = ("builtin", name)
    if key in _TRAY_ICONS:
        return _TRAY_ICONS[key]
    h = None
    bases = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bases.append(meipass)
    bases.append(BASE_DIR)
    for base in bases:
        path = os.path.join(base, name)
        if os.path.exists(path):
            h = u32.LoadImageW(None, path, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
            if h:
                break
    if not h:
        h = u32.LoadIconW(None, ctypes.c_void_p(32512))   # IDI_APPLICATION
    _TRAY_ICONS[key] = h
    return h


def _load_icon_file(path):
    key = _icon_cache_key(path)
    if key in _TRAY_ICONS:
        return _TRAY_ICONS[key]
    h = None
    if path.lower().endswith(".ico"):
        h = u32.LoadImageW(None, path, IMAGE_ICON, 32, 32, LR_LOADFROMFILE)
    if not h:
        h = image_to_hicon(path)
    if not h:
        return _load_builtin_icon("app-dialog.ico")
    _TRAY_ICONS[key] = h
    return h


def tray_icon_handle(icon_name=None):
    """按当前模式选图标：对话=绿、观看=蓝、自定义页=紫底带 1/2。

    自定义页上传过图标就用上传的，加载不出来退回内置 —— 不影响功能。
    """
    if icon_name is not None:
        return _load_builtin_icon(icon_name)
    i = custom_page_of()
    if i is not None:
        uploaded = page_icon_file(i)
        if uploaded:
            return _load_icon_file(uploaded)
        return _load_builtin_icon(_TRAY_CUSTOM_BUILTIN[i])
    return _load_builtin_icon({"edit": "app-dialog.ico",
                               "watch": "app-watch.ico",
                               "precise": "app-precise.ico"}.get(KEY_MODE, "app-dialog.ico"))


def add_tray(hwnd):
    global TRAY_NID
    nid = NOTIFYICONDATAW()
    nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    nid.hWnd = hwnd
    nid.uID = 1
    nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    nid.uCallbackMessage = WM_TRAYICON
    nid.hIcon = tray_icon_handle()
    nid.szTip = TRAY_TIP
    if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
        raise OSError(ctypes.get_last_error(), "添加托盘图标失败")
    TRAY_NID = nid


def promote_tray_icon(tip):
    """把「我们自己这个」托盘图标设为始终显示。

    Windows 11 默认把新出现的图标塞进溢出区（^），用户看不到就等于没有。
    开关在 HKCU\\Control Panel\\NotifyIconSettings\\<条目>\\IsPromoted。

    匹配优先用 ExecutablePath（精确到我们这个 exe / pythonw），
    只有拿不到路径时才退回 tooltip —— 否则会命中同名的历史条目
    （比如以前 python 版的残留），改完仍然不显示。
    """
    try:
        import winreg
        base = r"Control Panel\NotifyIconSettings"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as root:
            count = winreg.QueryInfoKey(root)[0]
            names = [winreg.EnumKey(root, i) for i in range(count)]
    except OSError:
        return False

    me = os.path.abspath(sys.executable).lower()
    by_exe = None
    by_tip = None
    for name in names:
        path = base + "\\" + name
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as sub:
                exe = None
                t = None
                try:
                    exe = str(winreg.QueryValueEx(sub, "ExecutablePath")[0]).lower()
                except OSError:
                    pass
                try:
                    t = str(winreg.QueryValueEx(sub, "InitialTooltip")[0])
                except OSError:
                    pass
                if exe and exe == me and by_exe is None:
                    by_exe = path
                elif t == tip and by_tip is None:
                    by_tip = path
        except OSError:
            continue

    target = by_exe or by_tip
    if target is None:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, target) as sub:
            try:
                if winreg.QueryValueEx(sub, "IsPromoted")[0] == 1:
                    return True
            except OSError:
                pass
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, target, 0, winreg.KEY_SET_VALUE) as w:
            winreg.SetValueEx(w, "IsPromoted", 0, winreg.REG_DWORD, 1)
        return True
    except OSError:
        return False


def promote_tray_async(hwnd):
    """图标刚加上时系统还没建注册表条目，后台重试几次再刷新生效。"""
    def worker():
        for _ in range(12):
            time.sleep(0.4)
            if promote_tray_icon(TRAY_TIP):
                # 让资源管理器重新读一次，否则要等下次启动才挪出溢出区
                try:
                    remove_tray()
                    time.sleep(0.15)
                    add_tray(hwnd)
                except Exception:
                    pass
                log("托盘图标已设为常驻显示（不在溢出区）")
                return
        log("托盘图标常驻设置未生效，可在「任务栏设置」里手动拖出")

    threading.Thread(target=worker, daemon=True).start()


def remove_tray():
    if TRAY_NID is not None:
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(TRAY_NID))


def open_log():
    try:
        os.startfile(LOG_PATH)
    except Exception as e:
        log("打开日志失败: %r" % (e,))


def set_mode_from_help(mode):
    """说明页里的切模式按钮走这里：自定义页必须先打开允许切换。"""
    i = custom_mode.page_index(mode)
    if i is not None and not custom_mode.page_enabled(CUSTOM_CFG, i):
        log("说明页请求切到%s被拒绝：开关未开启"
            % custom_mode.page_name(CUSTOM_CFG, i))
        return False
    return set_mode(mode)


# ---------------- 说明页：固定端口 + 单页 ----------------
# 端口固定后，浏览器里那个页面在程序重启后地址仍然有效（token 也因此要持久化）；
# 更重要的是「双击托盘看说明」可以据此判断页面是不是已经开着，不再弹第二个标签。
# 随机端口做不到：每次重启地址都变，浏览器只能新开一个。
HELP_PORT = 48733
HELP_ALIVE_WINDOW = 90.0        # 页面心跳有效窗口（后台标签节流到 1 分钟一次）
HELP_TITLE = "G10S 遥控器按键说明"


def help_token():
    """说明页凭据：持久化到 %APPDATA%，重启前后共用一份。"""
    path = os.path.join(custom_mode.CONFIG_DIR, "help.token")
    try:
        with open(path, encoding="utf-8") as f:
            tok = f.read().strip()
        if len(tok) == 32:
            return tok
    except OSError:
        pass
    tok = secrets.token_hex(16)
    try:
        os.makedirs(custom_mode.CONFIG_DIR, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(tok)
    except OSError as e:
        log("写说明页凭据失败（重启后旧页面会失效）: %r" % (e,))
    return tok


def focus_help_window():
    """把已经开着的说明页窗口带到前台；没找到返回 False。

    页面在浏览器后台标签里时窗口标题不是说明页标题，这里找不到 ——
    那种情况只记日志，不再新开标签（宁可让用户自己去浏览器找）。
    """
    hit = []
    buf = ctypes.create_unicode_buffer(512)

    def cb(hwnd, _):
        u32.GetWindowTextW(hwnd, buf, 512)
        if HELP_TITLE in buf.value:
            hit.append(hwnd)
            return False
        return True

    try:
        u32.EnumWindows(WNDENUMPROC(cb), 0)
    except Exception as e:
        log("枚举窗口失败: %r" % (e,))
        return False
    for hwnd in hit:
        if u32.IsIconic(hwnd):
            u32.ShowWindow(hwnd, SW_RESTORE)
        u32.SetForegroundWindow(hwnd)
        return True
    return False


def ensure_help_server():
    """启动说明页的本机服务；已在跑就直接返回它。

    0.0.6 起改成**随程序启动就起**，不再等用户打开说明页。原因：程序退出后
    说明页会挂一层「桥接程序已退出」的遮罩，页面靠每 1.5 秒轮询 /api/alive
    自己发现服务回来了再 location.reload()；服务若懒启动，用户重启程序后
    这一页会一直挂着遮罩（12-06 实测，用户以为「自动恢复」没用）。
    端口固定 48733，被占用时 ControlServer 内部会退回随机端口并在日志说明。
    """
    global CONTROL
    if CONTROL is not None:
        return CONTROL
    base = getattr(sys, "_MEIPASS", BASE_DIR)
    help_path = os.path.join(base, "help.html")
    if not os.path.exists(help_path):
        log("找不到按键说明 help.html（打包时漏了 --add-data？）")
        return None
    CONTROL = custom_mode.ControlServer(
        help_path, on_config_saved=apply_custom_config, on_event=log,
        on_set_mode=set_mode_from_help, on_get_mode=lambda: KEY_MODE,
        on_preset_copy=preset_copy_bindings,
        port=HELP_PORT, token=help_token())
    CONTROL.start()
    if CONTROL.port_note:
        log(CONTROL.port_note)
    log("说明页本机服务已启动：127.0.0.1:%d" % CONTROL.port)
    return CONTROL


def open_help():
    """打开按键说明页；已经开着就不再新开，改为切到那个窗口。

    改键页需要回写配置、还要桥接程序代为捕获快捷键，所以说明页由本机
    127.0.0.1 提供（同源访问，不会有 file:// 的跨域问题），不对公网监听。
    """
    try:
        if ensure_help_server() is None:
            return
        if CONTROL.page_alive(HELP_ALIVE_WINDOW):
            if focus_help_window():
                log("说明页已开着，已切到该窗口（未新开标签）")
            else:
                log("说明页已开着（在浏览器标签里，未新开）")
            return
        # 刚重启：内存里的标记是空的，但上个进程几秒前还有页面在。
        # 直接开新标签就会多出一个（0.0.6 测试时踩到过），先给旧页面
        # 一点时间把心跳打上来，等不到才真的开。
        if CONTROL.persisted_seen() > time.time() - HELP_ALIVE_WINDOW:
            start_help_late_open()
            return
        os.startfile("http://127.0.0.1:%d/" % CONTROL.port)
        log("已打开按键说明")
    except Exception as e:
        log("打开按键说明失败: %r" % (e,))


HELP_LATE_WAIT = 3.0        # 等旧页面上报的时间（页面每 1.5 秒报一次）
_HELP_OPENING = [False]


def start_help_late_open():
    """重启后先等一下旧页面的心跳，再决定要不要新开标签。"""
    if _HELP_OPENING[0]:
        return
    _HELP_OPENING[0] = True
    threading.Thread(target=_help_late_open, name="help-late", daemon=True).start()


def _help_late_open():
    try:
        time.sleep(HELP_LATE_WAIT)
        if CONTROL is None:
            return
        if CONTROL.page_alive(HELP_LATE_WAIT * 2):
            if focus_help_window():
                log("说明页已连着，已切到该窗口（未新开标签）")
            else:
                log("说明页已连着（可能在后台标签里，未新开）")
            return
        os.startfile("http://127.0.0.1:%d/" % CONTROL.port)
        log("已打开按键说明")
    except Exception as e:
        log("打开按键说明失败: %r" % (e,))
    finally:
        _HELP_OPENING[0] = False


def autostart_command():
    """写进 Run 键的命令行。打包后就是 exe 自己；源码模式用 pythonw 跑桥接。"""
    if getattr(sys, "frozen", False):
        return '"%s"' % sys.executable
    pyw = sys.executable
    if pyw.lower().endswith("python.exe"):
        cand = pyw[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(cand):
            pyw = cand
    return '"%s" "%s"' % (pyw, os.path.join(BASE_DIR, "bridge.py"))


def autostart_enabled():
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as k:
            val = winreg.QueryValueEx(k, AUTOSTART_NAME)[0]
        return bool(str(val).strip())
    except OSError:
        return False


def set_autostart(on):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY, 0,
                            winreg.KEY_SET_VALUE) as k:
            if on:
                winreg.SetValueEx(k, AUTOSTART_NAME, 0, winreg.REG_SZ, autostart_command())
            else:
                try:
                    winreg.DeleteValue(k, AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError as e:
        log("设置开机自启动失败: %r" % (e,))
        return False


def heal_autostart():
    """启动时校准自启项。

    Run 键里存的是**绝对路径**，而包名带版本号（G10S-Remote-v0.0.3.exe）后
    每次升级都是新文件名 —— 系统照旧去拉旧文件，旧的 exe 又还在原地，
    结果就是「明明装了新版，开机跑的还是几个月前那版」。
    只有用户手动关开一次自启动才会重写，所以这里每次启动对一下，不一致就改。
    """
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as k:
            old = winreg.QueryValueEx(k, AUTOSTART_NAME)[0]
    except OSError:
        return                      # 没开自启，没什么可校准的
    old = str(old).strip()
    if not getattr(sys, "frozen", False):
        # 源码运行时 autostart_command() 是 pythonw + bridge.py，不该覆盖正式包的自启项
        if old != autostart_command():
            log("自启动项当前为 %s（源码模式不校准）" % old)
        return
    if AUTOSTART_NAME.lower() not in old.lower():
        # 指向的不是本程序的包，别乱改
        log("自启动项指向 %s，不是本程序的包，跳过校准" % old)
        return
    want = autostart_command()
    if old == want:
        return
    if set_autostart(True):
        log("自启动项指向已过期，已校准：%s → %s" % (old, want))


def show_tray_menu(hwnd):
    menu = u32.CreatePopupMenu()
    if not menu:
        return
    try:
        u32.AppendMenuW(menu, MF_STRING, MENU_OPEN_LOG, "打开日志")
        u32.AppendMenuW(menu, MF_STRING, MENU_HELP, "按键说明…")

        # 模式做成子菜单里的互斥项：外面只写「模式」，进去再选
        sub = u32.CreatePopupMenu()
        if sub:
            edit_flags = MF_STRING | (MF_CHECKED if KEY_MODE == "edit" else 0)
            watch_flags = MF_STRING | (MF_CHECKED if KEY_MODE == "watch" else 0)
            precise_flags = MF_STRING | (MF_CHECKED if KEY_MODE == "precise" else 0)
            u32.AppendMenuW(sub, edit_flags, MENU_MODE_EDIT, "对话模式")
            u32.AppendMenuW(sub, watch_flags, MENU_MODE_WATCH, "观看模式")
            u32.AppendMenuW(sub, precise_flags, MENU_MODE_PRECISE, "精准鼠标模式")
            # 每次弹菜单都现读页名：改名后不需要重启，下一次右键就是新名字
            for i, (pid, menu_id) in enumerate(zip(custom_mode.PAGE_IDS,
                                                   (MENU_MODE_CUSTOM1, MENU_MODE_CUSTOM2))):
                flags = MF_STRING | (MF_CHECKED if KEY_MODE == pid else 0)
                if not custom_mode.page_enabled(CUSTOM_CFG, i):
                    flags |= MF_GRAYED   # 没开启允许切换的页不可点
                u32.AppendMenuW(sub, flags, menu_id,
                                custom_mode.page_name(CUSTOM_CFG, i))
            # CreatePopupMenu 的 restype 是 c_void_p，ctypes 返回的是普通整数
            # （不是 c_void_p 实例），所以这里直接传，不能写 sub.value
            u32.AppendMenuW(menu, MF_POPUP, sub, "模式")
        else:
            log("创建模式子菜单失败，本次菜单不含模式项")

        flags = MF_STRING | (MF_CHECKED if autostart_enabled() else 0)
        u32.AppendMenuW(menu, flags, MENU_AUTOSTART, "开机自启动")
        u32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        u32.AppendMenuW(menu, MF_STRING, MENU_EXIT, "退出")
        pt = wintypes.POINT()
        u32.GetCursorPos(ctypes.byref(pt))
        # 不先置前台，菜单点外面不会消失
        u32.SetForegroundWindow(hwnd)
        TPM_RIGHTBUTTON, TPM_NONOTIFY, TPM_RETURNCMD = 0x0002, 0x0080, 0x0100
        cmd = u32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_NONOTIFY | TPM_RETURNCMD,
                                 pt.x, pt.y, 0, hwnd, None)
        u32.PostMessageW(hwnd, 0, 0, 0)     # WM_NULL，让菜单正常关闭
        if cmd:
            handle_menu(cmd)
    finally:
        # 父菜单销毁时会连带销毁子菜单，不需要单独 DestroyMenu(sub)
        u32.DestroyMenu(menu)


def handle_menu(cmd):
    global FLAG_QUIT
    if cmd == MENU_OPEN_LOG:
        open_log()
    elif cmd == MENU_HELP:
        open_help()
    elif cmd == MENU_MODE_EDIT:
        set_mode("edit")
    elif cmd == MENU_MODE_WATCH:
        set_mode("watch")
    elif cmd == MENU_MODE_PRECISE:
        set_mode("precise")
    elif cmd == MENU_MODE_CUSTOM1:
        set_mode("custom1")
    elif cmd == MENU_MODE_CUSTOM2:
        set_mode("custom2")
    elif cmd == MENU_AUTOSTART:
        want = not autostart_enabled()
        if set_autostart(want):
            log("开机自启动：%s" % ("已开启" if want else "已关闭"))
            refresh_tray()
    elif cmd == MENU_EXIT:
        log("从托盘菜单退出")
        FLAG_QUIT = True


def register_raw_input(hwnd, pages=None, nolegacy_pages=()):
    """逐个注册，单个页面失败不影响其他页面。

    nolegacy_pages 里的集合会加 RIDEV_NOLEGACY：系统不再为它生成任何传统键鼠事件 ——
    这是让「静音键不真的静音」的唯一办法。音量/静音的默认行为发生在 HID 驱动层，
    比键盘钩子更低一层，钩子只能拦到它顺手生成的 VK 0xAD，拦不住音量的实际变化。

    注意 NOLEGACY 是全局生效的（对所有进程），所以只给确定要独占的集合加：
    消费者页归我们，系统控制页/私有页只是调试旁听，绝不能加。

    返回：消费者页是否成功独占。
    """
    if pages is None:
        pages = [(0x0C, 0x01)]
    consumer_ok = True
    for page, usage in pages:
        dev = RAWINPUTDEVICE()
        dev.usUsagePage = page
        dev.usUsage = usage
        dev.dwFlags = RIDEV_INPUTSINK          # 后台接收，窗口不必在前台
        owned = (page, usage) in nolegacy_pages
        if owned:
            dev.dwFlags |= RIDEV_NOLEGACY
        dev.hwndTarget = hwnd
        ok = u32.RegisterRawInputDevices(ctypes.byref(dev), 1, ctypes.sizeof(RAWINPUTDEVICE))
        if ok:
            log("已注册监听 0x%04X/0x%04X%s"
                % (page, usage, "（NOLEGACY，原生行为由本程序接管）" if owned else ""))
        else:
            log("注册 0x%04X/0x%04X 失败（err=%d）" % (page, usage, ctypes.get_last_error()))
            if owned:
                consumer_ok = False
    return consumer_ok


# ---------------- 飞鼠开着时的返回键短按：右键 → 0xA6 ----------------
# 实测（2026-12-06）：飞鼠关时返回键短按发消费者页 0x0224（→ VK 0xA6），
# 飞鼠开时整条换成「鼠标页右键」（消费者页连松开报文都不发），长按则两种状态
# 都仍是 0x0223（→ VK 0xAC）。用户要求短/长语义不随飞鼠开关变化，所以这里把
# 那条鼠标右键接住，按 0xA6 走现有映射表。
#
# 两个硬约束：
#   1) 这条右键与真鼠标右键在报文层面完全一样，只能靠 Raw Input 的 hDevice 区分；
#   2) 低级鼠标钩子比 Raw Input 早约 0.4ms（实测 2174.115 vs 2174.545），
#      钩子执行时当次报文还没到 —— 所以只能先吞下，交给主线程判定。
# 判定流程：吞下 → 主线程排空 WM_INPUT 后复查 → 没判出来就 12ms 后再看一次 →
# 仍没有设备报文，说明是真鼠标，原样补发按下（松开同理）。


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT),
                ("mouseData", wintypes.DWORD),
                ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ctypes.c_size_t)]


class _RightButtonGate:
    """一次右键按下从「吞下」到「判定」的状态。跨线程读写，都是简单标量。"""

    def __init__(self):
        self.pending = False       # 吞了按下，还没判定完
        self.swallow_up = False    # 这一轮的松开也要吞
        self.up_seen = False       # 松开已经来了（可能比按下还早判定完）
        self.decided = False
        self.is_remote = None
        self.hook_ts = 0.0
        self.down_sent = False     # 按下已经补发出去（用于保证按下/松开的顺序）


RC_RB = _RightButtonGate()
_RC_RB_TS = 0.0            # 最近一次收到目标设备「右键按下」报文的时刻
_RC_RB_FRESH = False       # 上面那条报文还没被某次判定消费
_MOUSE_HOOK_REF = None
_MOUSE_HOOK = None
_MOUSE_HOOK_STOP = False
_MOUSE_HOOK_TID = 0        # 钩子所在线程（补发要在这个线程做，见 _hook_post）
_HOOK_JOBS = queue.Queue()
_HOOK_JOBS_LOCK = threading.Lock()


def send_mouse_flag(flag):
    """单独发一次鼠标按下/松开。带 MAGIC_EXTRA，钩子看到标记直接放行。"""
    i = INPUT()
    i.type = 0                              # INPUT_MOUSE
    i.u.mi.dx = 0
    i.u.mi.dy = 0
    i.u.mi.mouseData = 0
    i.u.mi.dwFlags = flag
    i.u.mi.time = 0
    i.u.mi.dwExtraInfo = MAGIC_EXTRA
    if sendinput(1, ctypes.byref(i), ctypes.sizeof(INPUT)) != 1:
        raise OSError(ctypes.get_last_error(), "SendInput 鼠标事件失败 flag=0x%X" % flag)


def run_back_short():
    """把「飞鼠开着时按了返回键」当成收到 VK 0xA6 来处理。

    表里有就执行（对话=Esc、自定义=用户配置），没有就注入原生后退（观看模式）。
    preempt_stages 也照走一遍：语音中按返回只收尾，不执行动作。
    """
    if preempt_stages(VK_BROWSER_BACK):
        return
    act = KEY_ACTIONS_BY_MODE.get(KEY_MODE, {}).get(VK_BROWSER_BACK)
    if act is not None:
        run_action(act)
    else:
        tap_key(VK_BROWSER_BACK, extra=MAGIC_EXTRA, ext=True)


def _hook_post(fn):
    """把一件小事交给钩子线程执行（补发鼠标事件必须如此）。

    SendInput 的注入事件会再次经过我们的钩子回调；若注入方是别的线程，
    系统要把回调调度到钩子线程，实测偶尔要等一个时钟周期（16-17ms），
    用户感知就是「右键点了半天才出菜单」。由钩子线程自己注入则只有 1ms。
    """
    if not _MOUSE_HOOK_TID:
        fn()                                       # 钩子线程没起来，退回原地执行
        return
    _HOOK_JOBS.put(fn)
    u32.PostThreadMessageW(_MOUSE_HOOK_TID, WM_APP_RC_RBTN, 0, 0)


def _run_hook_jobs():
    while True:
        try:
            fn = _HOOK_JOBS.get_nowait()
        except queue.Empty:
            return
        try:
            fn()
        except Exception as e:
            log("钩子线程补发事件失败: %r" % (e,))


def _rc_rb_send_down():
    """在钩子线程上补发按下。

    正常情况下松开是**不拦**的，会按原始时序自己过去，所以这里只需要补按下。
    只有一种例外：按下和松开几乎同时到（<2ms，人按不出来，但注入可以），
    那时松开已经先过去了，要在补完按下后补一个松开，别让应用以为键一直按着。
    """
    try:
        send_mouse_flag(MOUSEEVENTF_RIGHTDOWN)
    except OSError as e:
        log("补发鼠标右键失败：%s" % e)
        return
    RC_RB.down_sent = True
    if RC_RB.up_seen:
        RC_RB.up_seen = False
        try:
            send_mouse_flag(MOUSEEVENTF_RIGHTUP)
        except OSError as e:
            log("补发鼠标右键（松开）失败：%s" % e)


def _rc_rb_settle(remote):
    """判定落地。remote=True：遥控器，按下与松开都不补发；False：真鼠标，补发按下。"""
    RC_RB.decided = True
    RC_RB.is_remote = remote
    RC_RB.pending = False
    if remote:
        return
    _hook_post(_rc_rb_send_down)


def _drain_raw_input():
    """把队列里已经排好的 WM_INPUT 处理掉，让 Raw Input 时间戳先到位。

    主线程常规的消息循环会处理它们，但这里要把顺序提前：
    判定要用「刚才 0.4ms 内有没有设备右键报文」，晚一步就判不出来了。
    """
    msg = wintypes.MSG()
    while u32.PeekMessageW(ctypes.byref(msg), None, WM_INPUT, WM_INPUT, 1):
        try:
            on_raw_input(msg.lParam)
        except Exception as e:
            log("排空原始输入出错: %r" % (e,))


def rc_rb_resolve(hwnd):
    """主线程：判定这次被吞下的右键来自遥控器还是真鼠标。

    不能用计时器延后复查 —— SetTimer 最细只有系统时钟粒度（15.6ms），
    真鼠标右键要多等一个滴答，手感就是「点了半天才出菜单」。
    这里改成在主线程微等几百微秒一步、边等边排空原始输入：
    远控报文比钩子晚约 0.4ms（实测 +2174.115 钩子 / +2174.545 报文），
    正常第一次或第二次就能拿到；真鼠标只多花 2–3ms。
    """
    global _RC_RB_FRESH
    wake = time.perf_counter() - RC_RB.hook_ts      # 钩子回调到主线程收到消息的延迟
    drain_n = 0
    drain_s = 0.0
    settle_s = 0.0
    while True:
        t0 = time.perf_counter()
        _drain_raw_input()
        drain_s += time.perf_counter() - t0
        drain_n += 1
        now = time.perf_counter()
        if _RC_RB_FRESH and 0 <= now - _RC_RB_TS <= RC_RB_MATCH_SECS:
            _RC_RB_FRESH = False
            _rc_rb_settle(True)
            if CFG.debug:
                log("右键判定：遥控器（报文迟 %.1f ms）"
                    % ((_RC_RB_TS - RC_RB.hook_ts) * 1000.0))
            try:
                run_back_short()
            except Exception as e:
                log("返回键（飞鼠开）执行失败: %r" % (e,))
            return True
        # 钩子回调到现在已经超过「报文必到」的时刻，再等下去只是拖慢真鼠标
        if now - RC_RB.hook_ts >= RC_RB_SETTLE_SECS:
            break
        time.sleep(RC_RB_WAIT_STEP)
    _RC_RB_FRESH = False
    t0 = time.perf_counter()
    _rc_rb_settle(False)
    settle_s = time.perf_counter() - t0
    if CFG.debug:
        log("右键判定：真鼠标（唤醒 %.1f / 排空 %d 次共 %.1f / 补发 %.1f / 总计 %.1f ms）"
            % (wake * 1000.0, drain_n, drain_s * 1000.0, settle_s * 1000.0,
               (time.perf_counter() - RC_RB.hook_ts) * 1000.0))
    return True


def mouse_hook_proc(n_code, w_param, l_param):
    """钩子线程上的回调：只做状态记录和转发，绝不写日志、不碰 IO。"""
    try:
        if n_code != 0 or w_param not in (WM_RBUTTONDOWN, WM_RBUTTONUP):
            return u32.CallNextHookEx(None, n_code, w_param, l_param)
        ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
        if ms.dwExtraInfo == MAGIC_EXTRA:
            # 我们自己补发的事件，放行，否则会被吞成死循环
            return u32.CallNextHookEx(None, n_code, w_param, l_param)
        if w_param == WM_RBUTTONDOWN:
            if RC_RB.pending:
                # 上一次还没判定完（主线程正忙），这次直接放行，别叠状态
                return u32.CallNextHookEx(None, n_code, w_param, l_param)
            RC_RB.pending = True
            RC_RB.decided = False
            RC_RB.is_remote = None
            RC_RB.up_seen = False
            RC_RB.down_sent = False
            RC_RB.swallow_up = True
            RC_RB.hook_ts = time.perf_counter()
            if HWND:
                u32.PostMessageW(HWND, WM_APP_RC_RBTN, 1, 0)
            return 1
        # 松开要分情况，不能一律放行：
        # - 遥控器：必须吞掉。右键菜单（WM_CONTEXTMENU）是系统收到 WM_RBUTTONUP
        #   之后由 DefWindowProc 生成的，跟按下有没有被吞无关。松开一放行，菜单
        #   照样弹出来，「短按返回 = Esc」就等于白做。
        # - 真鼠标：按下已经补发出去了，松开原样放行，菜单按原始时序弹出，零延迟。
        # - 还没判定完（极快的点击）：先吞下记账，判定后连松开一起补。
        if RC_RB.swallow_up:
            RC_RB.swallow_up = False
            if not RC_RB.decided:
                RC_RB.up_seen = True
                return 1
            if RC_RB.is_remote:
                return 1
            if not RC_RB.down_sent:
                RC_RB.up_seen = True      # 松开抢在按下补发之前，补按下时补一个松开
                return 1
        return u32.CallNextHookEx(None, n_code, w_param, l_param)
    except Exception:
        return u32.CallNextHookEx(None, n_code, w_param, l_param)


def _mouse_hook_thread():
    """钩子必须由安装它的线程卸载，且该线程要有消息循环。

    单独起线程的另一个原因是主线程会做 UIA 置入（实测 20–60ms），
    钩子跟它挤一起会让鼠标明显卡顿，还有超时被系统摘除的风险。
    """
    global _MOUSE_HOOK, _MOUSE_HOOK_REF, _MOUSE_HOOK_TID
    try:
        _MOUSE_HOOK_TID = k32.GetCurrentThreadId()
        u32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT,
                                           wintypes.WPARAM, wintypes.LPARAM]
        u32.PostThreadMessageW.restype = wintypes.BOOL
        _MOUSE_HOOK_REF = HOOKPROC(mouse_hook_proc)
        # MsgWaitForMultipleObjects 由 user32 导出（kernel32 里没有这个符号）
        u32.MsgWaitForMultipleObjects.argtypes = [wintypes.DWORD, ctypes.c_void_p,
                                                  wintypes.BOOL, wintypes.DWORD,
                                                  wintypes.DWORD]
        u32.MsgWaitForMultipleObjects.restype = wintypes.DWORD
        _MOUSE_HOOK = u32.SetWindowsHookExW(WH_MOUSE_LL, _MOUSE_HOOK_REF, None, 0)
        if not _MOUSE_HOOK:
            log("鼠标钩子安装失败 err=%d（飞鼠开时返回键仍是鼠标右键）"
                % ctypes.get_last_error())
            return
        msg = wintypes.MSG()
        while not _MOUSE_HOOK_STOP:
            # 有事件立即唤醒；30 秒没动静就重装一次，防被系统静默摘除
            r = u32.MsgWaitForMultipleObjects(0, None, False, 30000, QS_ALLINPUT)
            if r == 0:
                while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    if msg.message == 0x0012:      # WM_QUIT
                        return
                    if msg.message == WM_APP_RC_RBTN:
                        _run_hook_jobs()           # 补发鼠标事件在本线程做
                        continue
                    u32.TranslateMessage(ctypes.byref(msg))
                    u32.DispatchMessageW(ctypes.byref(msg))
            else:
                u32.UnhookWindowsHookEx(_MOUSE_HOOK)
                _MOUSE_HOOK = u32.SetWindowsHookExW(WH_MOUSE_LL, _MOUSE_HOOK_REF, None, 0)
    except Exception as e:
        log("鼠标钩子线程异常: %r" % (e,))


def start_mouse_hook():
    """启动鼠标钩子线程并等它把钩子装上。"""
    global _MOUSE_HOOK_STOP
    _MOUSE_HOOK_STOP = False
    threading.Thread(target=_mouse_hook_thread, name="mouse-hook", daemon=True).start()
    for _ in range(20):
        if _MOUSE_HOOK:
            return True
        time.sleep(0.01)
    return bool(_MOUSE_HOOK)


def install_hook():
    global _hook_ref
    _hook_ref = HOOKPROC(low_level_proc)
    h = u32.SetWindowsHookExW(WH_KEYBOARD_LL, _hook_ref, None, 0)
    if not h:
        raise OSError(ctypes.get_last_error(), "SetWindowsHookEx 失败")
    return h


def main():
    global CFG, HWND, TRAY_HWND, FLAG_QUIT, _logf, CONSUMER_OWNED, _MOUSE_HOOK_STOP

    ap = argparse.ArgumentParser()
    ap.add_argument("--vid", default="1915")
    ap.add_argument("--pid", default="1025")
    ap.add_argument("--debug-keys", dest="debug_keys", action="store_true",
                    default=False, help="在日志里打印钩子看到的每个按键（排查用）")
    ap.add_argument("--silent-key", dest="silent_key", choices=["mode", "mute"],
                    default="mode",
                    help="静音键：mode=切换上/下键模式（默认）；mute=保留原生静音")
    ap.add_argument("--ok", dest="ok_mode", choices=["alt-tab", "enter", "off"],
                    default="alt-tab",
                    help="飞鼠关闭时的 OK 键：alt-tab=窗口切换；enter=回车；off=不处理")
    ap.add_argument("--voice", dest="voice", action="store_true", default=True)
    ap.add_argument("--no-voice", dest="voice", action="store_false")
    ap.add_argument("--voice-mode", choices=["toggle", "hold"], default="toggle",
                    help="toggle=按一下开始再按一下结束（本机唯一可靠方式）；hold=按住")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--debug", action="store_true", help="打印每一条消费者页报文")
    ap.add_argument("--allow-multi", action="store_true", help="跳过单实例检查（调试用）")
    ap.add_argument("--no-tray", action="store_true", help="不显示托盘图标")
    ap.add_argument("--own", action="store_true",
                    help="尝试独占消费者页（RIDEV_NOLEGACY）。实测这台复合设备会被系统拒绝"
                         "（err=1004），保留开关便于换设备时验证")
    ap.add_argument("--keep-mute-native", dest="keep_mute_native", action="store_true",
                    default=False,
                    help="不拦截 VK 0xAD（实测系统只会 toggle 一次，仍需兜底）。"
                         "默认拦截：只剩驱动层一次 toggle，随即用 API 复位")
    CFG = ap.parse_args()

    rotate_log()
    _logf = open(LOG_PATH, "a", encoding="utf-8")
    log("=" * 50)
    log("G10S-Remote v%s" % read_version())
    # 请求 1ms 系统时钟精度。默认精度是 15.6ms，补发右键时偶发会多等一个滴答
    # （实测落地从 2-4ms 变成 17ms），用户能感觉到。代价是系统定时器变细，
    # 功耗略升；对常驻的输入桥接程序是值得的。
    try:
        k32.timeBeginPeriod(1)
    except Exception as e:
        log("timeBeginPeriod 失败（右键补发可能偶发偏慢）: %r" % (e,))
    heal_autostart()
    log("启动：设备 %s:%s  OK键=%s  语音键=%s（%s）%s%s"
        % (CFG.vid.upper(), CFG.pid.upper(), CFG.ok_mode,
           "开" if CFG.voice else "关", CFG.voice_mode,
           "  [dry-run]" if CFG.dry_run else "",
           "  [own]" if CFG.own else ""))

    # 自定义页的配置存在 %APPDATA%，升级 exe 后仍然保留。
    raw_cfg = custom_mode.load_raw()
    install_custom_actions(raw_cfg)
    # 光标置入的逃生阀：说明页不暴露，只在 config.json 里留字段。
    global VOICE_FOCUS
    VOICE_FOCUS = custom_mode.voice_focus_enabled(CUSTOM_CFG)
    if not VOICE_FOCUS:
        log("光标置入已关闭（voice_focus=false）：按下麦克风只录音，不动光标")
    if raw_cfg and raw_cfg.get("schema") != 2:
        # 一次性迁移落盘：v0.0.7 的扁平配置进页面 1，页面 2 空白且关闭
        custom_mode.save_config(CUSTOM_CFG)
        log("配置已升级到两页：原键位与开关进入「%s」（%d 个按键），第二个自定义页空白"
            % (custom_mode.page_name(CUSTOM_CFG, 0),
               len(custom_mode.page_entry(CUSTOM_CFG, 0).get("bindings", {}))))
    elif raw_cfg and "voice_focus" not in raw_cfg:
        # 老配置里还没这个字段时补写一次，让人打开 config.json 就能看见它 ——
        # 逃生阀的价值在于「想关的人找得到」，藏在「文档说有个字段」里等于没有。
        custom_mode.save_config(CUSTOM_CFG)
        log("配置已补上 voice_focus 字段（默认 true：按下麦克风后补光标）")
    for _i in range(custom_mode.PAGE_COUNT):
        log("%s：快捷切换%s，已配置 %d 个按键"
            % (custom_mode.page_name(CUSTOM_CFG, _i),
               "开" if custom_mode.page_enabled(CUSTOM_CFG, _i) else "关",
               len(custom_mode.page_entry(CUSTOM_CFG, _i).get("bindings", {}))))
    # 来自更新版本的设置：本版本不认识、不执行，但已经原样留在配置里。
    # 记一行日志是有意的 —— 用户从新版本装回旧版时，得在日志里看到「东西还在」。
    _future = 0
    for _i in range(custom_mode.PAGE_COUNT):
        _u = custom_mode.page_entry(CUSTOM_CFG, _i).get("unrecognized") or {}
        _future += len(_u.get("bindings") or {}) + len(_u.get("page") or {})
        for _acts in (_u.get("actions") or {}).values():
            _future += len([1 for _a in (_acts or [])
                            if str((_a or {}).get("kind") or "key")
                            not in custom_mode.KNOWN_KINDS])
    if _future:
        log("有 %d 条设置来自更新版本的 G10S-Remote：本版本不认识，不会执行，"
            "已原样保留在 config.json 里" % _future)

    # 接着上次的模式启动：躺床上重启程序后不用再摸一轮静音键找回来。
    # 必须在 install_custom_actions 之后（要读页名与开关），托盘建起来之前
    # （图标与悬停文案都按 KEY_MODE 选）。
    restore_last_mode()

    # ---- 键位表：按模式区分，不在表里的键一律放行原生 ----
    edit = KEY_ACTIONS_BY_MODE["edit"]
    watch = KEY_ACTIONS_BY_MODE["watch"]

    # 对话模式：跟 AI 说话、发消息。灯泡键最好按，留给最高频的回车
    edit[VK_APPS] = ("key", VK_RETURN, "灯泡键 → 回车")
    edit[VK_MEDIA_PLAY_PAUSE] = ("chord", ((VK_CONTROL,), VK_N),
                                 "播放键 → Ctrl+N（新建对话）")
    edit[VK_BROWSER_BACK] = ("key", VK_ESCAPE, "返回键 → Esc")
    # 「返回」键按下后若停顿稍久，固件改发 AC Home(0x0223)，Windows 侧就是 VK 0xAC。
    # 这是设备自己给出的「按住」判定，软件拿不到时长（实测两者都是固定 ~120ms 脉冲：
    # 直读 HID 报告队列，每次按压恰好两帧 —— 一帧按下、一帧归零，按 0.1 秒和 2 秒一样）。
    # 所以短/长由固件决定，我们只负责把这两个键值分别改写。
    edit[VK_BROWSER_HOME] = ("right_click", None, "长按返回 → 鼠标右键")
    edit[VK_PRIOR] = ("chord", ((VK_CONTROL,), VK_OEM_4),
                      "PgUp → Ctrl+[（上一个对话）")
    edit[VK_NEXT] = ("chord", ((VK_CONTROL,), VK_OEM_6),
                     "PgDn → Ctrl+]（下一个对话）")

    # 观看模式：浏览 / 看视频。播放键、返回键不写进表 → 保持原生
    watch[VK_APPS] = ("key", VK_RETURN, "灯泡键 → 回车")
    watch[VK_BROWSER_HOME] = ("right_click", None, "长按返回 → 鼠标右键")
    watch[VK_PRIOR] = ("chord", ((VK_CONTROL,), VK_TAB),
                       "PgUp → Ctrl+Tab（下一个标签页）")
    watch[VK_NEXT] = ("chord", ((VK_CONTROL, VK_SHIFT), VK_TAB),
                      "PgDn → Ctrl+Shift+Tab（上一个标签页）")


    if CFG.silent_key == "mode" and not CFG.keep_mute_native:
        # 动作改由消费者页 0x00E2 触发（见 on_raw_input），钩子这边只负责吃掉原生 0xAD
        INTERCEPT_ONLY.add(VK_MUTE)

    # 单实例保护：两份进程同时跑会让每次按键被注入两次
    if not CFG.allow_multi:
        mutex = k32.CreateMutexW(None, False, "Global\\G10SBridgeMutex")
        if not mutex:
            log("创建互斥体失败（err=%d），继续启动" % ctypes.get_last_error())
        elif ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
            log("已有一个实例在运行，本次退出。要强制再起一个请加 --allow-multi")
            if _logf:
                _logf.close()
            return 0

    HWND = make_message_window()
    pages = [(0x0C, 0x01), (0x01, 0x02)]   # 消费者页 + 鼠标页（飞鼠开时的 OK）
    if CFG.debug:
        # 调试时顺带监听厂商私有页与系统控制页，看开麦期间有没有其他报文
        # （这两页只旁听，绝不加 NOLEGACY：那会连系统对电源键的处理一起关掉）
        pages += [(0xFF01, 0x01), (0x01, 0x80)]
    owned = [(0x0C, 0x01)] if CFG.own else []
    consumer_ok = register_raw_input(HWND, pages, owned)
    CONSUMER_OWNED = bool(owned) and consumer_ok
    if CONSUMER_OWNED:
        log("消费者页已独占：播放键、返回键、音量键、静音键都不再有系统默认行为")
        # 独占后遥控器的静音键不再产生 VK 0xAD，钩子这边没必要再拦；
        # 留着反而会把物理键盘的静音键吃掉。
        INTERCEPT_ONLY.discard(VK_MUTE)
    elif CFG.own:
        log("警告：消费者页独占未生效，已退回钩子模式（静音键靠事后回拨）")

    if not CFG.no_tray:
        try:
            TRAY_HWND = make_tray_window()
            add_tray(TRAY_HWND)
            log("托盘图标已显示（单击切模式，右键菜单）")
            refresh_tray_text()
            promote_tray_async(TRAY_HWND)
        except Exception as e:
            log("托盘图标创建失败（不影响按键功能）：%r" % (e,))

    # 建立静音状态基线：否则第一次按静音键时，没法和「按键前」比对
    audio_endpoint()
    refresh_expected_mute()

    # 静音键的处理放到后台线程：主线程必须随时能立刻响应钩子回调
    threading.Thread(target=work_loop, name="mute-worker", daemon=True).start()
    # 音量回拨也放后台：按住音量键期间要反复写回原值，不能占主线程
    threading.Thread(target=volume_guard_loop, name="volume-guard", daemon=True).start()
    # 按住连发同样是后台线程：注入一轮约 18ms，放主线程会拖住钩子回调
    threading.Thread(target=volume_repeat_loop, name="volume-repeat", daemon=True).start()
    _d, _i = keyboard_repeat_params()
    log("音量键按住连发：延迟 %.0fms、间隔 %.0fms（取自系统键盘设置）" % (_d, _i))

    # 麦克风键的焦点判定：日志接到同一个文件，失败原因才能查
    if uia_focus is not None:
        uia_focus.set_logger(log)
        log("麦克风键：已接入自动置入（先录音，后台把光标放进输入框）")
    else:
        log("警告：焦点判定模块不可用（%s），麦克风键按原样直接录音" % _UIA_IMPORT_ERR)

    hook = None
    if any(KEY_ACTIONS_BY_MODE.values()) or INTERCEPT_ONLY:
        hook = install_hook()
        for m, label in (("edit", "对话"), ("watch", "观看"), ("precise", "精准鼠标")):
            for src, (kind, target, text) in KEY_ACTIONS_BY_MODE[m].items():
                log("已映射[%s] 0x%02X → %s" % (label, src, text))
        for src in sorted(INTERCEPT_ONLY):
            log("已拦截 0x%02X（吃掉原生键，动作由消费者页报文触发）" % src)
        log("当前模式：%s" % mode_text())

    # 飞鼠开着时，返回键短按在设备侧被换成了鼠标页右键；这个钩子把它接回来，
    # 按 0xA6 走上面的映射表，让短/长语义不随飞鼠开关变化。
    if start_mouse_hook():
        log("飞鼠开着时的返回键短按：鼠标右键已接管（按 0xA6 处理）")
    else:
        log("警告：鼠标钩子不可用，飞鼠开着时短按返回仍是鼠标右键")

    # 说明页的本机服务：随程序启动就起。程序退出后页面会挂「已退出」遮罩，
    # 只有服务重新可连时它才会自己刷新恢复；服务懒启动的话，重启程序后
    # 那一页会一直挂着（12-06 实测）。端口固定，绑不上会自动换随机端口。
    ensure_help_server()

    if CFG.dry_run:
        log("dry-run：不注入任何按键，3 秒后退出")
        time.sleep(3)
    else:
        log("就绪。右键托盘图标可退出。")

        msg = wintypes.MSG()
        try:
            while True:
                if FLAG_QUIT:
                    break
                while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                    if msg.message == 0x0012:      # WM_QUIT
                        FLAG_QUIT = True
                        break
                    u32.TranslateMessage(ctypes.byref(msg))
                    u32.DispatchMessageW(ctypes.byref(msg))
                VOICE.watchdog()
                alt_tab_watchdog()
                if CONTROL is not None:
                    CONTROL.state.check_timeout()
                # 注意：这里绝不能放任何可能阻塞的调用（COM、IO、等待）。
                # 低级键盘钩子的回调跑在本线程上，主线程一阻塞，钩子回调就排队，
                # 超过系统阈值（默认 300ms）后这一次事件会被跳过，VK 0xAD 直接漏给
                # 系统 —— 表现就是「静音键偶尔真的静音并弹 OSD」。
                time.sleep(0.004)
        except KeyboardInterrupt:
            log("收到退出信号")

    # 收尾：一定要释放修饰键，否则 Win 会卡在按下状态
    _WORK_Q.put(None)
    alt_tab_commit("退出")
    VOICE.release("退出")
    pointer_stop_all()           # 正在走的移动先停，别让鼠标留在滑动状态
    remove_tray()
    if CONTROL is not None:
        CONTROL.stop()
    if hook:
        u32.UnhookWindowsHookEx(hook)
    _MOUSE_HOOK_STOP = True      # 钩子线程退出后钩子随进程释放
    for h in (TRAY_HWND, HWND):
        if h:
            u32.DestroyWindow(h)
    log("已退出")
    if _logf:
        _logf.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
