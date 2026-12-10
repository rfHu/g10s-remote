"""自定义模式：配置读写、快捷键捕获状态、说明页本机控制服务。

只被 bridge.py 使用。配置放在 %APPDATA%\\G10S-Remote\\config.json，
升级 exe 后不丢；说明页由本机 127.0.0.1 的随机端口提供，同源调用这些接口。
"""
import base64
import ctypes
import hashlib
import json
import os
import secrets
import struct
import sys
import tempfile
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

# ---------------- 源键定义 ----------------
# id 带通道前缀，避免 VK 与消费者页 usage 的数字撞车。
SOURCES = [
    {"id": "vk:0xB3",        "label": "播放",       "channel": "vk",       "code": 0xB3},
    {"id": "vk:0xA6",        "label": "返回（短按）", "channel": "vk",       "code": 0xA6},
    {"id": "vk:0xAC",        "label": "返回（长按）", "channel": "vk",       "code": 0xAC},
    {"id": "vk:0x5D",        "label": "灯泡",       "channel": "vk",       "code": 0x5D},
    {"id": "vk:0x21",        "label": "PgUp",       "channel": "vk",       "code": 0x21},
    {"id": "vk:0x22",        "label": "PgDn",       "channel": "vk",       "code": 0x22},
    {"id": "vk:0x26",        "label": "上",         "channel": "vk",       "code": 0x26},
    {"id": "vk:0x28",        "label": "下",         "channel": "vk",       "code": 0x28},
    {"id": "vk:0x25",        "label": "左",         "channel": "vk",       "code": 0x25},
    {"id": "vk:0x27",        "label": "右",         "channel": "vk",       "code": 0x27},
    # 键身丝印是 DEL，但设备实际发的是**键盘页 Backspace**（VK 0x08 / sc 0x0E，
    # 2026-12-11 用 Raw Input 抓到原始报文，不是 Delete 的 0x4C）。
    # id 仍写 vk:0x2E：改 id 会让用户已导出的方案文件立刻失效（规范 6.5）。
    {"id": "vk:0x2E",        "label": "DEL",        "channel": "vk",       "code": 0x08},
    {"id": "consumer:0x41",  "label": "OK（飞鼠关）", "channel": "consumer", "code": 0x41},
    {"id": "consumer:0xCF",  "label": "麦克风",     "channel": "consumer", "code": 0xCF},
    {"id": "consumer:0xE9",  "label": "音量+",      "channel": "consumer", "code": 0xE9},
    {"id": "consumer:0xEA",  "label": "音量-",      "channel": "consumer", "code": 0xEA},
    {"id": "mouse:left",     "label": "OK（飞鼠开）", "channel": "mouse",    "code": 0x01},
]
SOURCE_BY_ID = {s["id"]: s for s in SOURCES}

# 旧标识别名：导入时按「同一个 id」处理，导出时一律写规范 id。
# 现在只有一个：1.0.0~1.1.0 的 DEL 写错了底层码，若有人把 `vk:0x08` 写进方案文件，
# 也认成 DEL 这颗键（规范 6.5「把旧码也认成同一个 id」）。
SOURCE_ALIAS = {"vk:0x08": "vk:0x2E"}

# ---------------- 自定义页（固定两页）----------------
# 页数是写死的：不做增删，页序号同时就是「第几个自定义模式」。
# 模式 id 用 custom1/custom2，页 index 用 0/1，两者只在这里对一次。
PAGE_COUNT = 2
PAGE_IDS = ("custom1", "custom2")
PAGE_MODES = {pid: i for i, pid in enumerate(PAGE_IDS)}
DEFAULT_PAGE_NAMES = ("自定义 1", "自定义 2")
NAME_MAX = 8


def page_index(mode):
    """模式 id -> 页序号；不是自定义页返回 None。"""
    return PAGE_MODES.get(mode)


def default_page(i):
    # 默认关闭：里面还没有任何用户设定，不能悄悄接管快捷切换。
    return {"name": DEFAULT_PAGE_NAMES[i], "enabled": False, "icon": "", "bindings": {}}


def page_entry(cfg, i):
    """越界也安全：缺项按默认页返回，调用方不必自己判空。"""
    pages = cfg.get("pages") if isinstance(cfg, dict) else None
    if isinstance(pages, list) and 0 <= i < len(pages) and isinstance(pages[i], dict):
        return pages[i]
    return default_page(i)


def page_name(cfg, i):
    return page_entry(cfg, i).get("name") or DEFAULT_PAGE_NAMES[i]


def page_enabled(cfg, i):
    return bool(page_entry(cfg, i).get("enabled"))


def clean_page_name(raw):
    """配置层兜底：去掉控制字符与首尾空格，超长截断。接口层另有严格校验。"""
    if not isinstance(raw, str):
        return ""
    name = "".join(ch for ch in raw if ch.isprintable()).strip()
    return name[:NAME_MAX]


def validate_page_name(cfg, i, raw):
    """改名接口的校验。返回 (名字, 错误文案)；错误文案为 None 表示通过。"""
    if not isinstance(raw, str):
        return "", "名字不能为空"
    name = "".join(ch for ch in raw if ch.isprintable()).strip()
    if not name:
        return "", "名字不能为空"
    if len(name) > NAME_MAX:
        return "", "名字最多 %d 个字" % NAME_MAX
    if name == page_name(cfg, 1 - i):
        return "", "已经有同名页面"
    return name, None

VK_SHIFT, VK_CONTROL, VK_MENU = 0x10, 0x11, 0x12
VK_LWIN, VK_RWIN, VK_WIN_ALT = 0x5B, 0x5C, 0xFC  # 0xFC 是某些设备上报的 Win（VK_NONAME 保留值）
WIN_KEYS = {VK_LWIN, VK_RWIN, VK_WIN_ALT}
MOD_VKS = {VK_SHIFT, VK_CONTROL, VK_MENU, VK_LWIN,
           0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, VK_RWIN, VK_WIN_ALT}
CANONICAL_MODS = (VK_CONTROL, VK_SHIFT, VK_MENU, VK_LWIN)  # 输出顺序固定
MOD_LABEL = {VK_CONTROL: "Ctrl", VK_SHIFT: "Shift", VK_MENU: "Alt", VK_LWIN: "Win"}
MOUSE_BUTTONS = {"left": "鼠标左键", "right": "鼠标右键", "middle": "鼠标中键"}
# 静音、音量键可以作为「源键」改建（音量加减 v0.0.6 起放开），
# 但仍不能作为「目标键」：把动作配成音量 + 会和驱动程序自己的音量变化打架。
FORBIDDEN_TARGETS = {0xAD, 0xAE, 0xAF}
VOICE_KIND = "voice"
# 语音快捷键不能落在这些 VK 上：它们都是遥控器的源键，注入出去会被自己的钩子
# 再拦一次，形成自我触发（自定义模式的源键都在键盘页）。
SOURCE_VK_CODES = {s["code"] for s in SOURCES if s["channel"] == "vk"}

VK_NAME = {
    0x08: "Backspace", 0x09: "Tab", 0x0D: "Enter", 0x13: "Pause",
    0x14: "CapsLock", 0x1B: "Esc", 0x10: "Shift", 0x11: "Ctrl", 0x12: "Alt",
    0x20: "Space", 0x21: "PgUp", 0x22: "PgDn", 0x23: "End", 0x24: "Home",
    0x25: "←", 0x26: "↑", 0x27: "→", 0x28: "↓", 0x2C: "PrintScreen",
    0x2D: "Insert", 0x2E: "Delete", 0x2F: "Help",
    0x5B: "Win", 0x5C: "Win", 0xFC: "Win", 0x5D: "菜单", 0x5F: "Sleep",
    0x6A: "小键盘*", 0x6B: "小键盘+", 0x6C: "小键盘Enter",
    0x6D: "小键盘-", 0x6E: "小键盘.", 0x6F: "小键盘/",
    0x90: "NumLock", 0x91: "ScrollLock",
    0xA0: "左Shift", 0xA1: "右Shift", 0xA2: "左Ctrl", 0xA3: "右Ctrl",
    0xA4: "左Alt", 0xA5: "右Alt",
    0xA6: "返回", 0xA7: "前进", 0xA8: "刷新", 0xA9: "停止", 0xAA: "搜索",
    0xAB: "收藏", 0xAC: "Home", 0xAD: "静音", 0xAE: "音量-", 0xAF: "音量+",
    0xB0: "下一曲", 0xB1: "上一曲", 0xB2: "停止播放", 0xB3: "播放/暂停",
    0xB4: "邮件", 0xB5: "媒体选择", 0xB6: "应用1", 0xB7: "应用2",
    0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/",
    0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'", 0xE2: "\\",
}
for _k in range(0x30, 0x3A):
    VK_NAME[_k] = chr(_k)
for _k in range(0x41, 0x5B):
    VK_NAME[_k] = chr(_k)
for _k in range(0x60, 0x6A):
    VK_NAME[_k] = "小键盘%d" % (_k - 0x60)
for _k in range(0x70, 0x88):
    VK_NAME[_k] = "F%d" % (_k - 0x6F)


def normalize_mod(vk):
    """左右修饰键统一成规范 VK；非修饰键返回 None。"""
    if vk in (0xA0, 0xA1):
        return VK_SHIFT
    if vk in (0xA2, 0xA3):
        return VK_CONTROL
    if vk in (0xA4, 0xA5):
        return VK_MENU
    if vk in WIN_KEYS:
        return VK_LWIN
    if vk in CANONICAL_MODS:
        return vk
    return None


def format_combo(mods, vk):
    parts = [MOD_LABEL[m] for m in CANONICAL_MODS if m in mods]
    parts.append(VK_NAME.get(vk, "0x%02X" % vk))
    return "+".join(parts)


def normalize_mods(raw):
    return sorted({normalize_mod(int(m)) for m in (raw or [])} - {None},
                  key=CANONICAL_MODS.index)


def format_action(action):
    """动作 -> 给用户看的名字，配置和执行日志共用。"""
    mods = [MOD_LABEL[m] for m in CANONICAL_MODS if m in action.get("mods", [])]
    kind = action.get("kind")
    if kind == "voice":
        # 语音显示的永远是它要注入的那套组合，例如 Ctrl+Win
        return format_combo(list(action.get("mods") or []), int(action.get("vk", 0)))
    if kind == "key":
        vk = action.get("vk", 0)
        tail = VK_NAME.get(vk, "0x%02X" % vk)
    elif kind == "wheel":
        tail = "滚轮向上" if action.get("delta", 0) > 0 else "滚轮向下"
    elif kind == "button":
        tail = MOUSE_BUTTONS.get(action.get("button"), "鼠标按键")
    elif kind == "mouse_move":
        # 修饰键对移动没有意义，规整时已经清空，这里只显示方向。
        tail = MOUSE_DIR_LABEL.get(action.get("direction"), "鼠标移动")
    else:
        tail = "未知动作"
    return "+".join(mods + [tail])


def normalize_action(raw):
    """把一条动作规整成 kind 明确的字典；不合法返回 None。"""
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "key")
    try:
        mods = normalize_mods(raw.get("mods"))
        if kind == "key":
            vk = int(raw.get("vk", 0))
            canon = normalize_mod(vk)
            if canon:               # 0xA0/0xA1/0xA2/.../0xFC 统一成规范修饰键
                vk = canon
            if vk <= 0 or vk in FORBIDDEN_TARGETS:
                return None
            mods = [m for m in mods if m != vk]   # 修饰键作末键时不能同时留在修饰键里
            action = {"kind": "key", "mods": mods, "vk": vk}
        elif kind == "wheel":
            delta = int(raw.get("delta", 0))
            if delta == 0:
                return None
            action = {"kind": "wheel", "mods": mods,
                      "delta": 120 if delta > 0 else -120}
        elif kind == "button":
            button = str(raw.get("button") or "").lower()
            if button not in MOUSE_BUTTONS:
                return None
            action = {"kind": "button", "mods": mods, "button": button}
        elif kind == "voice":
            # 语音输入：目标就是输入法自己的语音快捷键，默认 Ctrl+Win。
            # 规则与快捷键捕获一致：0–2 个修饰键 + 1 个主键。
            vk = int(raw.get("vk", 0))
            canon = normalize_mod(vk)
            if canon:
                vk = canon
            if vk <= 0 or vk in FORBIDDEN_TARGETS:
                return None
            if vk in SOURCE_VK_CODES:
                # 注入了自己会拦的键，会形成「按一下→再触发一次」的死循环
                return None
            mods = [m for m in mods if m != vk]
            if len(mods) > 2:
                return None
            action = {"kind": "voice", "mods": mods, "vk": vk}
        elif kind == "mouse_move":
            # 精准鼠标：只认四个方向。修饰键一律清掉 —— 它靠「按住持续」工作，
            # 组合键没有「按住」这个语义，留着只会生成永远用不上的包裹。
            direction = str(raw.get("direction") or "").lower()
            if direction not in MOUSE_DIRS:
                return None
            action = {"kind": "mouse_move", "direction": direction}
        else:
            return None
    except (TypeError, ValueError):
        return None
    action["label"] = format_action(action)
    return action


# ---------------- 配置 ----------------
CONFIG_DIR = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"),
                          "G10S-Remote")
CONFIG_PATH = os.path.join(CONFIG_DIR, "config.json")
ICON_DIR = os.path.join(CONFIG_DIR, "icons")
ICON_MAX_BYTES = 2 * 1024 * 1024
ICON_MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
             "ico": "image/x-icon"}
ICON_EXTS = ("png", "jpg", "ico")


# 光标置入的逃生阀（说明页不暴露，只留配置字段）。
# 默认 True：按下麦克风后用 UIA 把光标补进输入框。改成 false 即退回 v0.0.4
# 行为 —— 只录音，不起后台置入线程、不碰光标。判据与取舍见
# docs/未来版本待办.md 第 3 条：不做成 UI 开关（没有正当的「想录音但不想光标动」
# 场景），但必须留一个用户自己能改的口子，因为置入判错时后果不可逆。
DEFAULT_VOICE_FOCUS = True


def default_config():
    return {"schema": 2, "voice_focus": DEFAULT_VOICE_FOCUS,
            "pages": [default_page(0), default_page(1)]}


def voice_focus_enabled(cfg=None):
    """读 voice_focus 字段：只有明确的 false 才关闭，缺字段/坏值一律按开。

    取「失败就当作开」是有意的：这个字段的用途是让用户能关掉置入，
    而不是让一个手写错的 null 悄悄把功能关掉。
    """
    src = cfg if isinstance(cfg, dict) else load_config()
    return src.get("voice_focus", DEFAULT_VOICE_FOCUS) is not False


def clean_icon_name(raw):
    """只接受 page-1.png 这种本程序自己写的文件名，挡住路径穿越。"""
    if not isinstance(raw, str):
        return ""
    base = os.path.basename(raw.strip())
    if "." not in base:
        return ""
    stem, ext = base.rsplit(".", 1)
    ext = ext.lower()
    if stem in ("page-1", "page-2") and ext in ICON_MIME:
        return "%s.%s" % (stem, ext)
    return ""


def icon_path(name):
    return os.path.join(ICON_DIR, name)


def detect_image(data):
    """按魔数判类型，不信扩展名。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data.startswith(b"\x00\x00\x01\x00"):
        return "ico"
    return None


def remove_page_icon_files(i):
    """删掉某一页所有可能后缀的旧图标，避免换格式后残留。"""
    for ext in ICON_MIME:
        try:
            os.remove(icon_path("page-%d.%s" % (i + 1, ext)))
        except OSError:
            pass


def save_page_icon(i, data):
    """写入图标文件，返回文件名（存进配置）。失败抛 ValueError，文案给用户看。"""
    if not data:
        raise ValueError("没有收到图片内容")
    if len(data) > ICON_MAX_BYTES:
        raise ValueError("图片不能超过 2 MB")
    kind = detect_image(data)
    if kind not in ICON_EXTS:
        raise ValueError("只支持 PNG / JPG / ICO")
    os.makedirs(ICON_DIR, exist_ok=True)
    remove_page_icon_files(i)
    name = "page-%d.%s" % (i + 1, kind)
    with open(icon_path(name), "wb") as f:
        f.write(data)
    return name


# ---------------- 方案导出 / 导入 ----------------
# 导出的文件里**不写页码**：导入端只认内容，在哪页点导入就进哪页，
# 所以「自定义 1 导出的方案」可以直接导入自定义 2，反之亦然。
SCHEME_FORMAT = "g10s-scheme"
SCHEME_VERSION = 1
SCHEME_MAX_BYTES = 8 * 1024 * 1024       # 导入接口单独放宽（其他 JSON 仍是 1 MB）
SCHEME_EMBED_RAW_MAX = 512 * 1024        # 小 PNG 原样带走；更大的缩成 256 再内嵌
SCHEME_ICON_SIDE = 256
SCHEME_ICON_BUDGET = 800 * 1024          # 导出文件的图标预算，超了就不带图标
BACKUP_PATH = os.path.join(CONFIG_DIR, "config.bak.json")
BAD_FILENAME_CHARS = '\\/:*?"<>|'

# 平台：文件里写规范名（不写 sys.platform 的原值），文件名里只用短后缀。
# 只记录、只提示，**不作为拒绝理由** —— 导入方案的意图是「恢复这份设置」，
# 平台不同也不该把转换责任推给用户。
PLATFORM_NAME = {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)
PLATFORM_TAG = {"windows": "win", "macos": "mac"}.get(PLATFORM_NAME, PLATFORM_NAME)

# 本版本认识的动作类型。加一种 kind 时改这一行就够，不用动版本号。
KNOWN_KINDS = ("key", "wheel", "button", "voice", "mouse_move")
# 页面里本版本认识的字段。新增页面级字段（例如将来的 page.pointer）必须加进这里，
# 否则旧版重建页面时会把它清掉 —— 认不出的字段会进 unrecognized.page 保住，
# 但「认得却忘了加」的那种没人能救。
KNOWN_PAGE_KEYS = {"name", "enabled", "icon", "bindings", "unrecognized", "pointer"}

# ---------------- 鼠标移动（精准鼠标） ----------------
# 四方向 -> 单位向量。斜向由「同时按住两颗键」自然合成，这里只存单方向。
MOUSE_DIRS = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}
MOUSE_DIR_LABEL = {"up": "鼠标向上", "down": "鼠标向下",
                   "left": "鼠标向左", "right": "鼠标向右"}
# 页面级手感参数。speed 是按住瞬间的慢速，speed_max 是加速到位后的快速，单位
# **屏宽百分比/秒**（100 = 一秒扫过一整个屏宽）；accel_ms 是走完这段加速用的时间。
# 为什么不用像素/秒：同一个像素速度在 1080p 与 4K 上是完全不同的观感，写死进固定
# 模式后换个屏幕就失灵（4K 不缩放比 1080p 慢 3 倍）。人判断快慢靠的是「按住几秒
# 能扫多大一屏」，所以基准取屏宽，运行时再乘当前逻辑屏宽换成像素。
# 正式版没有调速界面，用户选「鼠标移动」直接拿这一档：数值是实测调出来的。
# 自定义页的 page.pointer 缺省也走这里，与固定模式 `precise` 的常量保持一致 ——
# 两处不一样会出现「同样是鼠标移动，内置模式和自己配的那页手感不同」。
POINTER_DEFAULTS = {"speed": 10, "speed_max": 100, "accel_ms": 600}
POINTER_RANGE = {"speed": (1, 200), "speed_max": (1, 200), "accel_ms": (100, 3000)}


class SchemeError(ValueError):
    """文案直接展示给用户，不做二次包装。"""


def app_version():
    """VERSION 文件在 exe 里是打包进来的（--add-data VERSION），读不到就算了。"""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION"),
                  encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [("GdiplusVersion", ctypes.c_uint32),
                ("DebugEventCallback", ctypes.c_void_p),
                ("SuppressBackgroundThread", ctypes.c_int),
                ("SuppressExternalCodecs", ctypes.c_int)]


_gdiplus_lib = None
_gdiplus_token = None


def _gdiplus():
    """系统自带的 gdiplus.dll，把任意图片缩放编码成 PNG。

    拿不到 / 初始化失败就返回 None —— 导出退化成「不带图标」，不能整份失败。
    这里自己声明一遍原型，不去动 bridge.py 里托盘用的那套（改了要重验托盘）。
    """
    global _gdiplus_lib, _gdiplus_token
    if _gdiplus_lib is not None:
        return _gdiplus_lib or None
    try:
        lib = ctypes.WinDLL("gdiplus")
    except OSError:
        _gdiplus_lib = False
        return None
    P = ctypes.POINTER
    lib.GdipCreateBitmapFromFile.argtypes = (ctypes.c_wchar_p, P(ctypes.c_void_p))
    lib.GdipGetImageWidth.argtypes = (ctypes.c_void_p, P(ctypes.c_uint))
    lib.GdipGetImageHeight.argtypes = (ctypes.c_void_p, P(ctypes.c_uint))
    lib.GdipCreateBitmapFromScan0.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                              ctypes.c_int, ctypes.c_void_p,
                                              P(ctypes.c_void_p))
    lib.GdipGetImageGraphicsContext.argtypes = (ctypes.c_void_p, P(ctypes.c_void_p))
    lib.GdipGraphicsClear.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    lib.GdipSetInterpolationMode.argtypes = (ctypes.c_void_p, ctypes.c_int)
    lib.GdipSetPixelOffsetMode.argtypes = (ctypes.c_void_p, ctypes.c_int)
    lib.GdipDrawImageRectRectI.argtypes = (ctypes.c_void_p, ctypes.c_void_p,
                                           ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_int,
                                           ctypes.c_int, ctypes.c_void_p,
                                           ctypes.c_void_p, ctypes.c_void_p)
    lib.GdipSaveImageToFile.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p,
                                        ctypes.c_void_p, ctypes.c_void_p)
    lib.GdipDeleteGraphics.argtypes = (ctypes.c_void_p,)
    # GDI+ 没有 GdipDeleteBitmap：Bitmap 也是 Image，统一 GdipDisposeImage
    lib.GdipDisposeImage.argtypes = (ctypes.c_void_p,)
    token = ctypes.c_void_p()
    si = _GdiplusStartupInput(1, None, 0, 0)
    if lib.GdiplusStartup(ctypes.byref(token), ctypes.byref(si), None) != 0:
        _gdiplus_lib = False
        return None
    _gdiplus_token = token
    _gdiplus_lib = lib
    return lib


# PNG 编码器 CLSID，固定值 {557CF406-1A04-11D3-9A73-0000F81EF32E}。
# 不去枚举 GdipGetImageEncoders：省一段数组解析，也少一处出错的地方。
_PNG_CLSID = (ctypes.c_ubyte * 16)(0x06, 0xF4, 0x7C, 0x55, 0x04, 0x1A, 0xD3, 0x11,
                                   0x9A, 0x73, 0x00, 0x00, 0xF8, 0x1E, 0xF3, 0x2E)


def png_size(data):
    """从 PNG 头读宽高（不解码）。不是 PNG 返回 None。"""
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or len(data) < 24:
        return None
    try:
        return struct.unpack(">II", data[16:24])
    except struct.error:
        return None


def _scale_icon_png(data):
    """任意图片字节 -> 正方形 PNG 字节（长边不超过 256）；失败返回 None。

    非正方形补透明边居中，不裁切：用户上传的图可能是一张宽图，裁掉两边会缺内容。
    """
    lib = _gdiplus()
    if not lib:
        return None
    src = dst = gfx = None
    tmp_in = tmp_out = None
    try:
        fd, tmp_in = tempfile.mkstemp(suffix=".g10simg")
        os.close(fd)
        with open(tmp_in, "wb") as f:
            f.write(data)
        bmp = ctypes.c_void_p()
        if lib.GdipCreateBitmapFromFile(tmp_in, ctypes.byref(bmp)) != 0 or not bmp:
            return None
        src = bmp
        w, h = ctypes.c_uint(), ctypes.c_uint()
        if (lib.GdipGetImageWidth(src, ctypes.byref(w)) != 0
                or lib.GdipGetImageHeight(src, ctypes.byref(h)) != 0):
            return None
        w, h = int(w.value), int(h.value)
        if w <= 0 or h <= 0:
            return None
        factor = min(1.0, SCHEME_ICON_SIDE / float(max(w, h)))
        dw, dh = max(1, int(round(w * factor))), max(1, int(round(h * factor)))
        side = max(dw, dh)
        target = ctypes.c_void_p()
        # 32bppARGB + 先清成全透明，PNG 的 alpha 才不会变黑
        if (lib.GdipCreateBitmapFromScan0(side, side, 0, 0x0026200A, None,
                                          ctypes.byref(target)) != 0 or not target):
            return None
        dst = target
        g = ctypes.c_void_p()
        if lib.GdipGetImageGraphicsContext(dst, ctypes.byref(g)) != 0 or not g:
            return None
        gfx = g
        lib.GdipGraphicsClear(gfx, 0x00000000)
        lib.GdipSetInterpolationMode(gfx, 7)    # HighQualityBicubic（枚举最后一个合法值）
        lib.GdipSetPixelOffsetMode(gfx, 2)      # HighQuality
        if lib.GdipDrawImageRectRectI(gfx, src, (side - dw) // 2, (side - dh) // 2,
                                      dw, dh, 0, 0, w, h, 2, None, None, None) != 0:
            return None
        fd, tmp_out = tempfile.mkstemp(suffix=".g10spng")
        os.close(fd)
        if lib.GdipSaveImageToFile(dst, tmp_out,
                                   ctypes.cast(_PNG_CLSID, ctypes.c_void_p), None) != 0:
            return None
        with open(tmp_out, "rb") as f:
            out = f.read()
        return out or None
    except (OSError, ValueError):
        return None
    finally:
        if gfx:
            lib.GdipDeleteGraphics(gfx)
        if dst:
            lib.GdipDisposeImage(dst)
        if src:
            lib.GdipDisposeImage(src)
        for path in (tmp_in, tmp_out):
            if path:
                try:
                    os.remove(path)
                except OSError:
                    pass


def icon_embed(cfg, i):
    """把某页的图标做成文件里那段 icon 对象；没有图标 / 处理失败返回 None。"""
    name = page_entry(cfg, i).get("icon") or ""
    if not name:
        return None
    try:
        with open(icon_path(name), "rb") as f:
            data = f.read()
    except OSError:
        return None
    if not detect_image(data):
        return None
    # PNG 且不太大就原样带走：不失真、也省掉一次重编码
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) <= SCHEME_EMBED_RAW_MAX:
        packed = data
    else:
        packed = _scale_icon_png(data)
    if not packed or len(packed) > SCHEME_ICON_BUDGET:
        return None
    size = png_size(packed) or (0, 0)
    return {"mime": "image/png",
            "width": size[0], "height": size[1],
            "size": len(packed),
            "sha256": hashlib.sha256(packed).hexdigest(),
            "data": base64.b64encode(packed).decode("ascii")}


def _scheme_action(action):
    """剥掉派生字段：label 由 actions 现算，mods/vk 是旧版兼容用的冗余。"""
    kind = action.get("kind")
    mods = list(action.get("mods") or [])
    if kind in ("key", "voice"):
        return {"kind": kind, "mods": mods, "vk": int(action.get("vk", 0))}
    if kind == "wheel":
        return {"kind": "wheel", "mods": mods,
                "delta": 120 if int(action.get("delta", 0)) > 0 else -120}
    if kind == "button":
        return {"kind": "button", "mods": mods, "button": action.get("button")}
    if kind == "mouse_move":
        # 不带 mods：方向本身就是全部信息，多写一个空字段只会让旧版多一条噪音。
        return {"kind": "mouse_move", "direction": action.get("direction")}
    return None


def export_scheme(cfg, i):
    """把第 i 页写成方案文件。**本版本不认识的东西也一起带走** ——
    导出是「用户主动备份」的动作，静默少带几条等于备份本身不可信。"""
    page = page_entry(cfg, i)
    carried = page.get("unrecognized") if isinstance(page.get("unrecognized"), dict) else {}
    keep_b = carried.get("bindings") if isinstance(carried.get("bindings"), dict) else {}
    keep_a = carried.get("actions") if isinstance(carried.get("actions"), dict) else {}
    bindings = {}
    for src_id, entry in (page.get("bindings") or {}).items():
        actions = [a for a in (_scheme_action(x) for x in (entry.get("actions") or [])) if a]
        for x in keep_a.get(src_id) or []:
            if _raw_kind(x) in KNOWN_KINDS:
                continue                       # 认识的已经在上面那条路径里了
            safe = _json_safe(x)
            if safe is not None:
                actions.append(safe)
        if not actions:
            continue
        bindings[src_id] = {"actions": actions,
                            "note": str(entry.get("note") or "")[:80]}
    for src_id, entry in keep_b.items():
        # 不认识的源键：整条带出去，动作能规范的规范，不能的原样
        raw_actions = entry.get("actions")
        if not isinstance(raw_actions, list):
            raw_actions = [{"kind": "key", "mods": entry.get("mods"),
                            "vk": entry.get("vk", 0)}]
        actions = _canon_list(raw_actions)
        bindings[src_id] = {"actions": actions,
                            "note": str(entry.get("note") or "")[:80]}
    out = {"format": SCHEME_FORMAT,
           "format_version": SCHEME_VERSION,
           "app_version": app_version(),
           "exported_at": datetime.now().astimezone().isoformat(timespec="seconds"),
           "platform": PLATFORM_NAME,
           "name": page_name(cfg, i),
           "icon": icon_embed(cfg, i),
           "bindings": bindings}
    # 手感参数只在这页真的用得上「鼠标移动」时才写：跟着一份没有移动动作的
    # 方案跑一个 speed 字段，只会让下次读文件的人以为哪里漏了东西。
    if any(a.get("kind") == "mouse_move"
           for e in bindings.values() for a in e.get("actions") or []):
        ptr = normalize_pointer(page.get("pointer"))
        if ptr:
            out["pointer"] = ptr
    return out


def scheme_filename(name):
    safe = "".join("_" if (ch in BAD_FILENAME_CHARS or not ch.isprintable()) else ch
                   for ch in (name or ""))
    safe = safe.strip().strip(".")[:40] or "G10S 方案"
    # 带上平台：同一份「白板模式」在 Windows 与将来的 Mac 上不是一个东西
    # （vk 码、滚轮单位都不同），两个文件躺在同一个下载目录里要一眼分得开。
    return "%s-%s.g10s.json" % (safe, PLATFORM_TAG)


def _unique_name(cfg, i, name):
    """与另一页撞名时自动加后缀，8 字以内（白板模式 → 白板模式2 → 白板模式3）。"""
    other = page_name(cfg, 1 - i)
    if name != other:
        return name
    for n in range(2, 10):
        suffix = str(n)
        cand = name[:NAME_MAX - len(suffix)] + suffix
        if cand != other:
            return cand
    return name[:NAME_MAX - 1] + "2"


def _decode_scheme_icon(icon):
    """返回 (字节 | None, 提示文案 | None)。坏图标只丢图标，不整份作废。"""
    if icon is None:
        return None, None
    if not isinstance(icon, dict):
        return None, "方案里的图标无法识别，已改用默认图标"
    try:
        data = base64.b64decode(str(icon.get("data") or ""), validate=False)
    except (ValueError, TypeError):
        return None, "方案里的图标无法识别，已改用默认图标"
    if not data:
        return None, "方案里的图标是空的，已改用默认图标"
    if len(data) > ICON_MAX_BYTES:
        raise SchemeError("方案里的图标超过 2 MB")
    want = str(icon.get("sha256") or "").lower()
    if want and hashlib.sha256(data).hexdigest() != want:
        return None, "图标校验不通过，已改用默认图标"
    if detect_image(data) is None:
        return None, "方案里的图标无法识别，已改用默认图标"
    return data, None


def backup_config():
    """覆盖前把 config.json 复制成 config.bak.json（只留最近一份）。"""
    try:
        with open(CONFIG_PATH, "rb") as src:
            data = src.read()
        with open(BACKUP_PATH, "wb") as dst:
            dst.write(data)
        return True
    except OSError:
        return False


def import_scheme(cfg, i, raw):
    """把方案文件写进第 i 页。返回 (新配置, 摘要)；失败抛 SchemeError，磁盘不动。"""
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        raise SchemeError("文件是空的")
    if len(raw) > SCHEME_MAX_BYTES:
        raise SchemeError("方案文件过大（上限 8 MB）")
    try:
        doc = json.loads(bytes(raw).decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError):
        raise SchemeError("不是本程序的方案文件")
    if not isinstance(doc, dict) or doc.get("format") != SCHEME_FORMAT:
        raise SchemeError("不是本程序的方案文件")
    try:
        # 缺字段的一律按第 1 版格式读：这个字段从 v0.0.9 起就有，没有它只能是
        # 手改过的文件。若这里默认成 SCHEME_VERSION，等格式真升到 2 的那天，
        # 手改的旧文件会被当成新版格式解析 —— 那种错要到导入后才看得出来。
        ver = int(doc.get("format_version", 1))
    except (TypeError, ValueError):
        ver = SCHEME_VERSION
    if ver > SCHEME_VERSION:
        raise SchemeError("这个方案来自更新的版本，请先升级程序")

    name = _unique_name(cfg, i, clean_page_name(doc.get("name")) or "导入的方案")
    report = {}
    bindings, unrecognized = _normalize_bindings(doc.get("bindings"), None, report)
    icon_bytes, icon_note = _decode_scheme_icon(doc.get("icon"))
    # 平台只提示、不拒绝：导入的意图是「恢复这份设置」，平台不同也由程序尽力导入，
    # 绝不把转换责任推给用户（规范 8.1）。
    from_platform = str(doc.get("platform") or "").strip()
    platform_note = None
    if from_platform and from_platform != PLATFORM_NAME:
        platform_note = ("这份方案是在 %s 上导出的，按键码按 %s 原样导入，可能需要手动核对"
                         % (from_platform, PLATFORM_NAME))

    # 写入是原子的：先在内存里拼好，图标先落盘，最后 save_config 一次写。
    backup_config()
    page = {"name": name, "enabled": page_enabled(cfg, i), "icon": "",
            "bindings": bindings}
    pointer = normalize_pointer(doc.get("pointer"))
    if pointer:
        page["pointer"] = pointer
    kept = {k: v for k, v in unrecognized.items() if v}
    if kept:
        page["unrecognized"] = kept
    if icon_bytes:
        try:
            page["icon"] = save_page_icon(i, icon_bytes)
        except ValueError as e:
            raise SchemeError("图标写入失败：%s" % (e,))
    else:
        remove_page_icon_files(i)
    fresh = json.loads(json.dumps(cfg))
    fresh["pages"][i] = page
    fresh = save_config(fresh)
    return fresh, {"name": name, "count": len(bindings),
                   "icon": bool(page["icon"]), "note": icon_note,
                   "platform": from_platform or PLATFORM_NAME,
                   "platform_note": platform_note,
                   "future": report.get("future", 0),
                   "dropped": report.get("dropped", 0),
                   "replaced": report.get("replaced", 0)}


def snapshot_page(cfg, i):
    """导入前的快照，供「撤销」。图标字节也带上，撤销才能原样换回来。"""
    entry = json.loads(json.dumps(page_entry(cfg, i)))
    name = entry.get("icon") or ""
    data = None
    if name:
        try:
            with open(icon_path(name), "rb") as f:
                data = f.read()
        except OSError:
            data = None
    return {"entry": entry, "icon": data}


def restore_page(cfg, i, snap):
    entry = json.loads(json.dumps(snap.get("entry") or default_page(i)))
    data = snap.get("icon")
    if data:
        try:
            entry["icon"] = save_page_icon(i, data)
        except ValueError:
            entry["icon"] = ""
            remove_page_icon_files(i)
    else:
        entry["icon"] = ""
        remove_page_icon_files(i)
    fresh = json.loads(json.dumps(cfg))
    fresh["pages"][i] = entry
    return save_config(fresh)


# ---------------- 复制到本页 ----------------
# 三种来源：另一个自定义页、对话模式、观看模式。**整页覆盖**，不合并 ——
# 「基于已有设置改几条」才是这个功能的真实用法，逐条问「这条要不要」没人受得了。
#
# 判定原则（2026-12-10 用户拍板）：**硬件原生照原样显示（不生成绑定），
# 程序接管过的转成对应快捷键**。固定模式的映射表在执行侧（bridge.py 的
# KEY_ACTIONS_BY_MODE），这里绝不抄第二份 —— 由 bridge 通过 on_preset_copy
# 回调把「它此刻实际在做什么」转成 bindings 传进来。两处各抄一份对照表，
# 改了一边忘了另一边，就会变成「复制过来的和模式里真正跑的不一样」。
COPY_PRESETS = {"edit": "对话模式", "watch": "观看模式", "precise": "精准鼠标模式"}


def _future_count(page):
    """一页里「本版本不认识、但原样保留着」的条数（状态条与日志报数用）。"""
    u = page.get("unrecognized") or {}
    n = len(u.get("bindings") or {}) + len(u.get("page") or {})
    for acts in (u.get("actions") or {}).values():
        n += sum(1 for a in (acts or [])
                 if str((a or {}).get("kind") or "key") not in KNOWN_KINDS)
    return n


def copy_plan(cfg, i, source, preset=None):
    """算出「复制过来会是什么」，一个字节都不写。预览与执行共用这一份判定。

    计划里区分两件事：`bindings` 是要生成的绑定，`native` 是**不生成**、
    在本页保持出厂默认的源键（就是判定原则里的「硬件原生」那一半）。
    """
    if source == "page":
        return _plan_from_page(cfg, i)
    if source in COPY_PRESETS:
        return _plan_from_preset(cfg, i, source, preset)
    raise SchemeError("没有这个复制来源")


def _plan_from_page(cfg, i):
    """自定义页 → 自定义页：整份搬过去（bindings + 备注 + 图标 + 保留项）。"""
    j = 1 - i
    entry = json.loads(json.dumps(page_entry(cfg, j)))
    src_name = clean_page_name(entry.get("name")) or DEFAULT_PAGE_NAMES[j]
    # 源页还用着出厂名时不带过去：否则「自定义 1 复制到页 2」会得到一个叫
    # 「自定义 12」的页。目标页留着自己的名字更合理。
    name = (page_name(cfg, i) if src_name == DEFAULT_PAGE_NAMES[j]
            else _unique_name(cfg, i, src_name))
    icon, notes = None, []
    icon_name = entry.get("icon") or ""
    if icon_name:
        try:
            with open(icon_path(icon_name), "rb") as f:
                icon = f.read()
        except OSError:
            notes.append("另一页的图标文件已丢失，本页改用默认图标")
    # label 只放名字本身：说明页统一加「」包裹，这里再套一层会变成
    # 「自定义页「白板模式」」这种叠字。
    return {"source": "page", "label": page_name(cfg, j),
            "name": name, "bindings": entry.get("bindings") or {},
            "unrecognized": entry.get("unrecognized") or {},
            # 手感参数跟着走：只搬绑定不搬速度，复制出来的精准鼠标会跟原页不一样。
            "pointer": normalize_pointer(entry.get("pointer")),
            "icon_keep": False, "icon": icon, "notes": notes, "native": []}


def _plan_from_preset(cfg, i, source, preset):
    """固定模式 → 自定义页：只搬「程序接管过」的那几条，其余留给原生。"""
    if not isinstance(preset, dict):
        raise SchemeError("固定模式的映射当前不可用，请从托盘的「按键说明」里操作")
    # 走一遍正常规整：bridge 那边是现场拼的，这里保证落到配置里的一定合法。
    bindings, _unused = _normalize_bindings(preset.get("bindings"), None, {})
    covered = set(bindings)
    return {"source": source, "label": COPY_PRESETS[source],
            "name": page_name(cfg, i), "bindings": bindings,
            "unrecognized": {}, "pointer": normalize_pointer(preset.get("pointer")),
            "icon_keep": True, "icon": None,
            "notes": list(preset.get("notes") or []),
            # 「其余按键保持出厂默认」这句话按本次实际复制的内容现算：
            # 语音关了麦克风就没有绑定，OK 设成「不处理」时也没有。
            "native": [s["label"] for s in SOURCES if s["id"] not in covered]}


def copy_page(cfg, i, source, preset=None):
    """把 source 整页覆盖到第 i 页，返回（新配置, 给说明页的摘要）。

    覆盖前照例写一份 config.bak.json；`enabled` 开关不复制 —— 那是
    「本机现在想不想用它」的偏好，不是这一页的内容。
    """
    plan = copy_plan(cfg, i, source, preset)
    old = page_entry(cfg, i)
    backup_config()
    page = {"name": plan["name"], "enabled": page_enabled(cfg, i),
            "icon": old.get("icon") or "", "bindings": plan["bindings"]}
    if plan.get("pointer"):
        page["pointer"] = plan["pointer"]
    if not plan["icon_keep"]:
        if plan["icon"]:
            try:
                page["icon"] = save_page_icon(i, plan["icon"])
            except ValueError as e:
                raise SchemeError("图标写入失败：%s" % (e,))
        else:
            page["icon"] = ""
            remove_page_icon_files(i)
    if plan["unrecognized"]:
        page["unrecognized"] = plan["unrecognized"]
    fresh = json.loads(json.dumps(cfg))
    fresh["pages"][i] = page
    fresh = save_config(fresh)
    return fresh, {"source": plan["source"], "label": plan["label"],
                   "name": page["name"], "count": len(plan["bindings"]),
                   "old_count": len(old.get("bindings") or {}),
                   "icon": bool(page.get("icon")), "icon_copied": not plan["icon_keep"],
                   "notes": plan["notes"], "native": plan["native"],
                   "future": _future_count(page),
                   "cleared_future": _future_count(old)}


def copy_preview(cfg, i, source, preset=None):
    """给确认框用的预览：数量、逐条映射、保持原生的按键、降级说明。"""
    plan = copy_plan(cfg, i, source, preset)
    old = page_entry(cfg, i)
    order = {s["id"]: n for n, s in enumerate(SOURCES)}
    items = [{"source": SOURCE_BY_ID[sid]["label"],
              "action": (b.get("label") or "")}
             for sid, b in sorted(plan["bindings"].items(),
                                  key=lambda kv: order.get(kv[0], 99))]
    return {"source": plan["source"], "label": plan["label"],
            "name": plan["name"], "old_name": page_name(cfg, i),
            "count": len(plan["bindings"]), "old_count": len(old.get("bindings") or {}),
            "items": items, "notes": plan["notes"], "native": plan["native"],
            "icon": {"keep": plan["icon_keep"], "copy": bool(plan["icon"]),
                     "old": bool(old.get("icon"))},
            "future": _future_count({"unrecognized": plan["unrecognized"]}),
            "cleared_future": _future_count(old)}


def _migrate_win_combo(action):
    """老配置里「Ctrl+Win」的普通键盘动作自动转成语音输入。

    v0.0.5 的行为是：任何配成 Ctrl+Win 的键都被当成语音键（靠目标组合去猜）。
    v0.0.6 起语音是显式的动作类型，但老配置必须保持原样生效，所以在这里迁移。
    """
    if action is None or action.get("kind") != "key":
        return action
    keys = {normalize_mod(k) or k
            for k in tuple(action.get("mods") or ()) + (action.get("vk", 0),)}
    if keys != {VK_CONTROL, VK_LWIN}:
        return action
    return normalize_action({"kind": "voice", "mods": [VK_CONTROL], "vk": VK_LWIN}) or action


# ---------------- 兼容：认识 / 不认识 ----------------
# 三条规则（依据 docs/方案文件格式规范.md 第 6、7、10 节）：
#   ① 本版本认识的条目照常规整，进执行视图；
#   ② 根本不认识的（新 kind / 新源键）一条都不许丢，原样存进**页面级**
#      `unrecognized` 字段 —— 放进 bindings 会被说明页保存时整份覆盖掉；
#   ③ 用户改过的那条绑定以用户意图为准，未知动作随之作废，但要在状态条说清。
#
# 为什么 `unrecognized.actions` 存的是**整条动作列表**而不只是未知那几条：
# 判断「用户改没改」需要一份可以比较的「上一轮认识的形态」。只存未知条目就分不清
# 「说明页把未知动作重建掉了」和「用户真的删了它」。


def _json_safe(obj):
    """深拷贝并确认能写进 JSON；写不进去的当坏数据返回 None。"""
    try:
        return json.loads(json.dumps(obj, ensure_ascii=False))
    except (TypeError, ValueError):
        return None


def _raw_kind(raw):
    """原始条目声称的动作类型；不是字典返回空串（按坏数据处理）。"""
    if not isinstance(raw, dict):
        return ""
    return str(raw.get("kind") or "key")


def _action_sig(action):
    """比较用的规范形：只留决定行为/显示的字段，去掉 label 等派生值。"""
    kind = action.get("kind")
    mods = tuple(action.get("mods") or [])
    if kind in ("key", "voice"):
        return (kind, mods, int(action.get("vk") or 0))
    if kind == "wheel":
        return (kind, mods, 120 if int(action.get("delta") or 0) > 0 else -120)
    if kind == "button":
        return (kind, mods, str(action.get("button") or ""))
    if kind == "mouse_move":
        return (kind, (), str(action.get("direction") or ""))
    return None


def _known_actions(raw_actions):
    """原始列表里本版本认识的那些（已规范化、已迁移，带 label）。"""
    out = []
    for raw in raw_actions or []:
        if _raw_kind(raw) not in KNOWN_KINDS:
            continue
        action = normalize_action(raw)
        if action:
            out.append(_migrate_win_combo(action))
    return out


def _canon_action(raw):
    """要原样存下来的单条动作：认识的按文件格式规范化，不认识的留原样。"""
    kind = _raw_kind(raw)
    if not kind:
        return None
    if kind in KNOWN_KINDS:
        action = _migrate_win_combo(normalize_action(raw))
        return _scheme_action(action) if action else None
    return _json_safe(raw)


def _canon_list(items):
    return [v for v in (_canon_action(x) for x in (items or [])) if v is not None]


def _has_future(items):
    return any(_raw_kind(x) not in KNOWN_KINDS for x in (items or []))


def _merge_actions(raw_actions, carried):
    """一条绑定 -> (执行用动作, 要原样保留的原始列表 | None, 统计)。

    carried 是上一轮保存时这条绑定的完整原始列表（可能含未知动作）。
    判据是「本版本认识的那部分，两次是否一致」：
    - 一致 → 说明页没有动这一条（它提交的动作只可能包含自己渲染得出的 kind），
      把未知动作原样带回；
    - 不一致 → 用户改了这一条，以用户意图为准，未知动作作废（计入 replaced，
      不静默：调用方会把条数报给用户）。
    """
    raw_actions = list(raw_actions or [])
    future = [x for x in raw_actions
              if isinstance(x, dict) and _raw_kind(x) not in KNOWN_KINDS]
    incoming = _known_actions(raw_actions)
    stats = {"dropped": len(raw_actions) - len(incoming) - len(future), "replaced": 0}

    if isinstance(carried, list) and carried:
        carried_known = _known_actions(carried)
        if [_action_sig(a) for a in incoming] == [_action_sig(a) for a in carried_known]:
            if future:
                # 本次提交里就带着未知动作（手改过配置文件）：以本次为准
                keep = _canon_list(raw_actions)
            else:
                keep = _canon_list(carried)
                incoming = carried_known     # 执行顺序也跟着上一轮
            return incoming, keep, stats
        stats["replaced"] = len([x for x in carried
                                 if _raw_kind(x) not in KNOWN_KINDS])
    return incoming, _canon_list(raw_actions), stats


def normalize_pointer(raw):
    """页面级手感参数：缺项补默认，越界夹回范围，一个能用的都没有就返回 None。

    「夹回」而不是「拒绝」：速度填成 99999 的人想要的是「最快」，不是「让整页
    设置作废」。只有整块不是字典/全是不认识的值时才不写这个字段。
    """
    if not isinstance(raw, dict):
        return None
    out, seen = {}, False
    for key, (lo, hi) in POINTER_RANGE.items():
        try:
            val = int(raw.get(key))
        except (TypeError, ValueError):
            continue
        out[key] = max(lo, min(hi, val))
        seen = True
    if not seen:
        return None
    for key, val in POINTER_DEFAULTS.items():
        out.setdefault(key, val)
    if out["speed_max"] < out["speed"]:
        out["speed_max"] = out["speed"]
    return out


def pointer_params(cfg, i):
    """执行层要用的那组参数；页面里没写过 pointer 就用默认值。"""
    out = dict(POINTER_DEFAULTS)
    out.update(normalize_pointer(page_entry(cfg, i).get("pointer")) or {})
    return out


def _normalize_page(i, src, report=None):
    """一页的规整入口：白名单重建 + unrecognized 透传。"""
    src = dict(src)                 # 下面会往里补 carried 的字段，不改调用方的对象
    page = default_page(i)
    carried = src.get("unrecognized") if isinstance(src.get("unrecognized"), dict) else {}
    # 页面级字段也是白名单重建的，认不出的照样会消失（下一版新增 page.pointer
    # 这类字段时就会踩到）。先搬回来，认得的由下面各自处理，认不得的再存回去。
    kept_page = carried.get("page") if isinstance(carried.get("page"), dict) else {}
    extra = {}
    for key, value in kept_page.items():
        if key not in src:
            src[key] = value
    page["name"] = clean_page_name(src.get("name")) or DEFAULT_PAGE_NAMES[i]
    page["enabled"] = bool(src.get("enabled", False))
    page["icon"] = clean_icon_name(src.get("icon"))
    for key, value in src.items():
        if key in KNOWN_PAGE_KEYS:
            continue
        safe = _json_safe(value)
        if safe is not None:
            extra[key] = safe
    bindings, unrecognized = _normalize_bindings(
        src.get("bindings"), src.get("unrecognized"), report)
    page["bindings"] = bindings
    pointer = normalize_pointer(src.get("pointer"))
    if pointer:
        page["pointer"] = pointer
    if extra:
        unrecognized["page"] = extra
        if isinstance(report, dict):
            report["future"] = report.get("future", 0) + len(extra)
    # 空字段比没有这个字段更糟：像「有这个能力」，所以空着就不写。
    kept = {k: v for k, v in unrecognized.items() if v}
    if kept:
        page["unrecognized"] = kept
    return page


def normalize_config(raw, report=None):
    """只保留合法源键与合法目标，坏数据不会让程序启动时炸掉。

    schema 1（v0.0.7 及以前）是扁平的 custom_enabled + bindings，读到就整份
    挪进页面 1，页面 2 保持空白且关闭 —— 升级后行为与旧版完全一致。

    不认识的条目**不丢**（见上面的三条规则）。传 report 字典进来会填上四项计数：
    future / source_unknown / dropped / replaced，供状态条告诉用户发生了什么。
    """
    cfg = default_config()
    if not isinstance(raw, dict):
        return cfg
    # 逃生阀字段要在整份覆盖保存时活下来：说明页提交的是「完整配置」，
    # 它从 GET 拿到什么就原样带回什么，这里必须把它保留并归一成布尔。
    cfg["voice_focus"] = raw.get("voice_focus", DEFAULT_VOICE_FOCUS) is not False
    pages_raw = raw.get("pages")
    if isinstance(pages_raw, list) and pages_raw:
        for i in range(PAGE_COUNT):
            src = pages_raw[i] if i < len(pages_raw) and isinstance(pages_raw[i], dict) else {}
            cfg["pages"][i] = _normalize_page(i, src, report)
    else:
        # schema 1 迁移：custom_enabled 缺字段时旧版按「开」处理，这里保持一致
        cfg["pages"][0]["bindings"] = _normalize_bindings(
            raw.get("bindings"), None, report)[0]
        cfg["pages"][0]["enabled"] = bool(raw.get("custom_enabled", True))
    # 手改过配置文件导致重名时，第二页让位；仍相同就让第一页回默认名。
    if cfg["pages"][0]["name"] == cfg["pages"][1]["name"]:
        cfg["pages"][1]["name"] = DEFAULT_PAGE_NAMES[1]
        if cfg["pages"][0]["name"] == cfg["pages"][1]["name"]:
            cfg["pages"][0]["name"] = DEFAULT_PAGE_NAMES[0]
    return cfg


def _normalize_bindings(raw_bindings, carried=None, report=None):
    """一张 bindings 表 -> (执行视图, 原样保留部分)。

    第二个返回值的形状就是页面级 `unrecognized` 字段：
        {"bindings": {未知源键: 原始 entry},
         "actions":  {已知源键: 完整原始动作列表}}
    两个字典都为空时调用方不写这个字段。

    carried 是上一轮留下的 `unrecognized`（判断「用户改没改」要用）；
    report 是可选的计数字典，累加不覆盖。
    """
    report = report if isinstance(report, dict) else {}
    bindings, keep_bindings, keep_actions = {}, {}, {}
    carry_actions, carry_bindings = {}, {}
    if isinstance(carried, dict):
        if isinstance(carried.get("actions"), dict):
            carry_actions = {SOURCE_ALIAS.get(k, k): v
                             for k, v in carried["actions"].items()
                             if isinstance(v, list)}
        if isinstance(carried.get("bindings"), dict):
            carry_bindings = {SOURCE_ALIAS.get(k, k): v
                              for k, v in carried["bindings"].items()
                              if isinstance(v, dict)}
    raw = {}
    if isinstance(raw_bindings, dict):
        for k, v in raw_bindings.items():
            raw[SOURCE_ALIAS.get(k, k)] = v
    # 规则①自愈：上一轮不认识的源键，这一轮可能已经认识了，先放回输入
    for src_id, entry in carry_bindings.items():
        if src_id not in raw:
            raw[src_id] = entry

    dropped = replaced = 0
    # 只出现在 carried 里的源键也要走一遍：一条绑定如果**全部动作都不认识**，
    # 说明页根本渲染不出它，提交时这个源键会整个消失 —— 那不等于用户删了它。
    # 交给 _merge_actions 按「认识的那部分变了没」去判（见那里的说明）。
    order = list(raw.keys()) + [k for k in carry_actions if k not in raw]
    for src_id in order:
        entry = raw.get(src_id)
        present = isinstance(entry, dict)
        if entry is not None and not present:
            dropped += 1
            continue
        if present and src_id not in SOURCE_BY_ID:
            # 根本不认识这颗键：整条原样留着，不执行也不删
            kept = _json_safe(entry)
            if kept is None:
                dropped += 1
            else:
                keep_bindings[src_id] = kept
            continue
        raw_actions = []
        if present:
            raw_actions = entry.get("actions")
            if not isinstance(raw_actions, list):
                # 旧配置只有 mods + vk，按键盘动作迁移，已有的 Ctrl+Win 等不会丢。
                raw_actions = [{"kind": "key", "mods": entry.get("mods"),
                                "vk": entry.get("vk", 0)}]
        actions, keep, stats = _merge_actions(raw_actions, carry_actions.get(src_id))
        dropped += stats["dropped"]
        replaced += stats["replaced"]
        # 鼠标移动独占：它靠「按住持续」工作，同一个键上再挂「按一下敲快捷键」
        # 语义就打架了（按下去这一下到底算移动还是算敲它？）。只留移动。
        moves = [a for a in actions if a["kind"] == "mouse_move"]
        if moves:
            if len(actions) > 1:
                dropped += len(actions) - 1
            actions = moves[:1]
            if keep is not None:
                keep = [x for x in keep if _raw_kind(x) == "mouse_move"] or None
        if keep is not None and _has_future(keep):
            keep_actions[src_id] = keep
        if not actions:
            continue
        note = (entry or {}).get("note")
        # hold 字段（v0.0.5 的「保持按下」）从 v0.0.6 起彻底不再支持：
        # 读到即丢弃，不报错、也不写回配置文件的其他内容。
        binding = {
            "actions": actions,
            "label": " / ".join(a["label"] for a in actions),
            "note": str(note)[:80] if note is not None else "",
        }
        key_action = next((a for a in actions if a["kind"] == "key"), None)
        if key_action:   # 兼容还读 mods/vk 的旧代码与日志
            binding["mods"] = key_action["mods"]
            binding["vk"] = key_action["vk"]
        bindings[src_id] = binding

    report["future"] = report.get("future", 0) + len(keep_bindings) + sum(
        len([x for x in v if _raw_kind(x) not in KNOWN_KINDS])
        for v in keep_actions.values())
    report["source_unknown"] = report.get("source_unknown", 0) + len(keep_bindings)
    report["dropped"] = report.get("dropped", 0) + dropped
    report["replaced"] = report.get("replaced", 0) + replaced
    return bindings, {"bindings": keep_bindings, "actions": keep_actions}


def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return normalize_config(json.load(f))
    except (OSError, ValueError):
        return default_config()


def load_raw():
    """磁盘上的原始配置，不做任何规整。

    启动时用它判断「是不是还需要迁移落盘」——normalize 之后看不出版本差异。
    读不到或坏数据一律返回 {}（此时不写盘，免得把坏文件覆盖掉丢了证据）。
    """
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg, report=None):
    cfg = normalize_config(cfg, report)
    os.makedirs(CONFIG_DIR, exist_ok=True)
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)
    return cfg


def build_tables(cfg, page=0):
    """把某一页的配置转成 bridge.py 的 action 元组：{源键: (kind, target, 文案)}。

    两条规则：

    - **包裹**：绑定里单独一颗修饰键（Ctrl/Shift/Alt/Win），且同一条绑定还有其他
      动作时，它被当作「包裹用」——跳过不生成，VK 并进其余动作的修饰键。
      于是 `PgUp = [Ctrl, 滚轮]` 不用改配置，运行时等于「滚轮带 Ctrl」，按住即缩放。
      整条绑定只有这一颗修饰键时不合并，仍按「敲一下」处理。
    - **语音**：`kind="voice"` 生成 voice 动作，由语音状态机注入（不带 MAGIC_EXTRA）。
    """
    vk_table, consumer_table, mouse_table = {}, {}, {}
    for src_id, entry in page_entry(cfg, page).get("bindings", {}).items():
        src = SOURCE_BY_ID.get(src_id)
        if src is None:
            continue
        raw_actions = [a for a in entry.get("actions", []) if isinstance(a, dict)]
        wrappers, rest = [], []
        if len(raw_actions) > 1:
            for a in raw_actions:
                if a.get("kind") == "key" and normalize_mod(a.get("vk", 0)):
                    wrappers.append(a)
                else:
                    rest.append(a)
            if not rest:          # 只有修饰键的绑定：都按「敲一下」处理
                wrappers, rest = [], list(raw_actions)
        else:
            rest = list(raw_actions)

        wrap_mods = []
        for w in wrappers:
            for m in (w.get("mods") or []):
                if m not in wrap_mods:
                    wrap_mods.append(m)
            canon = normalize_mod(w["vk"])
            if canon and canon not in wrap_mods:
                wrap_mods.append(canon)

        sub_actions = []
        for action in rest:
            mods = list(action.get("mods") or [])
            for m in wrap_mods:
                if m not in mods:
                    mods.append(m)
            mods = normalize_mods(mods) if mods else []
            label = action.get("label") or action.get("kind")
            if wrap_mods:
                shown = dict(action)
                shown["mods"] = mods
                label = format_action(shown)
            text = "%s → %s" % (src["label"], label)
            if action["kind"] == "key":
                sub_actions.append(("chord", (tuple(mods), action["vk"]), text))
            elif action["kind"] == "wheel":
                sub_actions.append(("wheel", (tuple(mods), action["delta"]), text))
            elif action["kind"] == "button":
                sub_actions.append(("button", (tuple(mods), action["button"]), text))
            elif action["kind"] == "voice":
                sub_actions.append(("voice", (tuple(mods), action["vk"]), text))
            elif action["kind"] == "mouse_move":
                sub_actions.append(("mouse_move", action["direction"], text))
        if not sub_actions:
            continue
        action = (sub_actions[0] if len(sub_actions) == 1
                  else ("multi", sub_actions, entry.get("label") or src["label"]))
        if src["channel"] == "vk":
            vk_table[src["code"]] = action
        elif src["channel"] == "consumer":
            consumer_table[src["code"]] = action
        else:
            mouse_table[src["code"]] = action
    return vk_table, consumer_table, mouse_table


# ---------------- 快捷键捕获 ----------------
_u32 = ctypes.WinDLL("user32", use_last_error=True)
_u32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
_u32.GetAsyncKeyState.restype = ctypes.c_short


def current_modifiers():
    """捕获开始时把已经按住的修饰键算进去（用户常常先按 Ctrl 再点按钮）。"""
    pairs = ((0xA0, VK_SHIFT), (0xA1, VK_SHIFT),
             (0xA2, VK_CONTROL), (0xA3, VK_CONTROL),
             (0xA4, VK_MENU), (0xA5, VK_MENU),
             (VK_LWIN, VK_LWIN), (0x5C, VK_LWIN))
    return {canon for raw, canon in pairs if _u32.GetAsyncKeyState(raw) & 0x8000}


class CaptureState:
    """低级钩子把按键喂进来；说明页轮询结果。全程不加锁于钩子之外。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.active = False
        self.source = None
        self.page = 0
        self.status = "idle"
        self.mods = set()
        self.result = None
        self.deadline = 0.0

    def start(self, source_id, page=0, timeout=10.0):
        if source_id not in SOURCE_BY_ID:
            raise ValueError("未知源键: %r" % (source_id,))
        if not 0 <= page < PAGE_COUNT:
            raise ValueError("未知页面: %r" % (page,))
        with self.lock:
            self.active = True
            self.source = source_id
            self.page = page
            self.status = "waiting"
            self.mods = current_modifiers()
            self.result = None
            self.deadline = time.time() + timeout

    def mod_down(self, vk):
        canon = normalize_mod(vk)
        if canon is None:
            return False
        with self.lock:
            if self.active:
                self.mods.add(canon)
                return True
        return False

    def mod_up(self, vk):
        canon = normalize_mod(vk)
        if canon is None:
            return False
        with self.lock:
            if self.active:
                self.mods.discard(canon)
                return True
        return False

    def key(self, vk):
        """非修饰键按下：组合到此结束。"""
        vk = normalize_mod(vk) or vk   # 左/右修饰键变体统一成规范值
        with self.lock:
            if not self.active:
                return False
            mods = tuple(m for m in sorted(self.mods, key=CANONICAL_MODS.index)
                         if m != vk)   # 修饰键本身作末键时不要既当修饰又当末键
            self.result = {"mods": mods, "vk": vk,
                           "label": format_combo(mods, vk)}
            self.active = False
            self.status = "done"
            return True

    def cancel(self):
        with self.lock:
            self.active = False
            self.source = None
            self.status = "idle"
            self.mods.clear()
            self.result = None

    def check_timeout(self):
        with self.lock:
            if self.active and time.time() > self.deadline:
                self.active = False
                self.status = "timeout"
                self.mods.clear()

    def poll(self):
        with self.lock:
            if self.status == "done":
                combo = self.result
                page = self.page
                self.status = "idle"
                self.result = None
                self.source = None
                return {"state": "done", "combo": combo, "page": page}
            if self.status == "timeout":
                page = self.page
                self.status = "idle"
                self.source = None
                return {"state": "timeout", "page": page}
            if self.active:
                return {"state": "waiting", "source": self.source, "page": self.page}
            return {"state": "idle"}


# ---------------- 本机控制服务 ----------------
class ControlServer:
    def __init__(self, help_path, on_config_saved=None, on_event=None,
                 on_set_mode=None, on_get_mode=None, on_preset_copy=None,
                 port=0, token=None):
        self.help_path = help_path
        self.state = CaptureState()
        # token 可由调用方持久化传入：换成固定端口后，重启前后的说明页要能共用
        # 同一份凭据，否则浏览器里那个已经打开的页面刷新后会全部 403。
        self.token = token or secrets.token_hex(16)
        self.on_config_saved = on_config_saved
        self.on_event = on_event or (lambda msg: None)
        self.on_set_mode = on_set_mode
        self.on_get_mode = on_get_mode
        # 「从其他页复制」里固定模式那一半的内容由 bridge 现场生成
        # （它才知道自己此刻在做什么，见 preset_copy_bindings）。
        self.on_preset_copy = on_preset_copy
        # 说明页存活标记：页面打开/心跳时刷新，关闭时清掉。
        # 托盘双击看说明靠它判断「已经在浏览器里开着」，不再弹第二个标签。
        self.last_seen = 0.0
        # 同一份标记落盘：新进程启动时内存里是空的，只看内存就会再开一个
        # 重复标签（0.0.6 测试时每次重启说明页都多一个）。
        self.seen_path = os.path.join(CONFIG_DIR, "help.seen")
        self._seen_stamp = 0.0
        # 导入前的快照（每页只留最近一次），撤销用；只放内存，退出即失效。
        self._undo = {}
        self.port_note = ""
        try:
            self.httpd = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        except OSError as e:
            self.port_note = "端口 %d 绑定失败（%s），改用随机端口" % (port, e)
            self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self.httpd.server_address[1]
        self._thread = None

    def page_alive(self, window):
        """说明页是否还开着：最近一次加载/心跳在 window 秒内。"""
        return self.last_seen > 0 and (time.time() - self.last_seen) < window

    def mark_seen(self):
        """页面报到。同时把时间戳落盘一份。

        进程重启后内存里的 last_seen 是空的，只看它就必然再开一个标签页
        （0.0.6 测试时，每次重启说明页就多一个）。落盘后新进程能知道
        「几秒前还有一个页面在」，先等它把心跳打上来再决定要不要新开。
        """
        self.last_seen = time.time()
        if self.last_seen - self._seen_stamp > 5.0:   # 别每 1.5 秒写一次盘
            self._seen_stamp = self.last_seen
            self._write_seen(self.last_seen)

    def mark_bye(self):
        """页面关闭。立刻落盘 0，下次双击托盘能马上重新打开。"""
        self.last_seen = 0.0
        self._seen_stamp = 0.0
        self._write_seen(0.0)

    def _write_seen(self, value):
        try:
            with open(self.seen_path, "w", encoding="utf-8") as f:
                f.write("%.0f" % value)
        except OSError:
            pass

    def persisted_seen(self):
        """上一次运行留下的页面报到时间（新进程启动前读到的）。"""
        try:
            with open(self.seen_path, encoding="utf-8") as f:
                return float((f.read().strip() or "0"))
        except (OSError, ValueError):
            return 0.0

    def start(self):
        self._thread = threading.Thread(target=self.httpd.serve_forever,
                                        name="g10s-control", daemon=True)
        self._thread.start()

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass

    def _handler(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):
                pass

            def _send(self, code, body, content_type="application/json; charset=utf-8"):
                data = body.encode("utf-8") if isinstance(body, str) else body
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def _json(self, code, obj):
                self._send(code, json.dumps(obj, ensure_ascii=False))

            def _authorized(self):
                if self.headers.get("X-G10S-Token") == owner.token:
                    return True
                # 心跳与关闭通知走 query 参数：sendBeacon 不能带自定义头。
                q = parse_qs(urlsplit(self.path).query)
                return (q.get("t") or [""])[0] == owner.token

            def _body(self, limit=1024 * 1024):
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n <= 0 or n > limit:
                        return {}
                    return json.loads(self.rfile.read(n).decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    return {}

            def _raw_body(self, limit):
                """原始字节 body。超限返回 None，并且必须把 body 读掉。

                keep-alive 下不读会从上一个请求残留的 body 开始解析，下一个请求
                就整个错位（上传图标那里踩过这个坑，照抄那边的做法）。
                """
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    return b""
                if n <= 0:
                    return b""
                if n > limit:
                    left = min(n, 32 * 1024 * 1024)
                    while left > 0:
                        chunk = self.rfile.read(min(65536, left))
                        if not chunk:
                            break
                        left -= len(chunk)
                    if n > 32 * 1024 * 1024:
                        self.close_connection = True   # 太大的直接断开，别在这里耗着
                    return None
                return self.rfile.read(n)

            def _page_arg(self, payload=None):
                """页码：接口里一律 1 起算（和前端一致），内部转成 0 起算。"""
                raw = None
                q = parse_qs(urlsplit(self.path).query)
                if "page" in q:
                    raw = q["page"][0]
                elif isinstance(payload, dict):
                    raw = payload.get("page")
                try:
                    n = int(raw)
                except (TypeError, ValueError):
                    return None
                return n - 1 if 1 <= n <= PAGE_COUNT else None

            def _preset_of(self, source):
                """复制来源为固定模式时，取 bridge 现场生成的映射；自定义页之间不涉及。"""
                if source not in COPY_PRESETS:
                    return None
                if not owner.on_preset_copy:
                    raise SchemeError("固定模式的映射当前不可用，"
                                      "请从托盘的「按键说明」里打开这一页操作")
                return owner.on_preset_copy(source)

            def _upload_icon(self):
                i = self._page_arg()
                if i is None:
                    self._json(400, {"ok": False, "error": "页码无效"})
                    return
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = 0
                if n <= 0:
                    self._json(400, {"ok": False, "error": "没有收到图片内容"})
                    return
                if n > ICON_MAX_BYTES:
                    # keep-alive 下必须把 body 吃掉，否则下一个请求会从这个 body 开始解析
                    try:
                        self.rfile.read(min(n, 8 * 1024 * 1024))
                    except OSError:
                        pass
                    self._json(413, {"ok": False, "error": "图片不能超过 2 MB"})
                    return
                data = self.rfile.read(n)
                try:
                    name = save_page_icon(i, data)
                except ValueError as e:
                    self._json(400, {"ok": False, "error": str(e)})
                    return
                cfg = load_config()
                cfg["pages"][i]["icon"] = name
                cfg = save_config(cfg)
                if owner.on_config_saved:
                    owner.on_config_saved(cfg)
                owner.on_event("自定义页 %d 图标已更新" % (i + 1))
                self._json(200, {"ok": True, "icon": name, "config": cfg})

            def do_GET(self):
                path = urlsplit(self.path).path
                if path in ("/", "/help.html"):
                    try:
                        with open(owner.help_path, encoding="utf-8") as f:
                            html = f.read()
                    except OSError as e:
                        owner.on_event("读取说明页失败: %r" % (e,))
                        self._send(500, "help.html missing", "text/plain; charset=utf-8")
                        return
                    # 静态打开（file://）时占位符不会被替换，页面会给出提示。
                    html = html.replace("{{SESSION_TOKEN}}", owner.token)
                    owner.mark_seen()               # 页面被打开 = 有人在看
                    self._send(200, html, "text/html; charset=utf-8")
                    return
                if path == "/api/alive":
                    # 页面每十几秒报一次到；用来判断「说明页还开着」。
                    if not self._authorized():
                        self._json(403, {"error": "forbidden"})
                        return
                    owner.mark_seen()
                    self._json(200, {"ok": True})
                    return
                if path == "/api/bye":
                    # 关闭标签时 sendBeacon 到这里，立刻解除存活标记，
                    # 这样下次双击托盘能马上重新打开。
                    if not self._authorized():
                        self._json(403, {"error": "forbidden"})
                        return
                    owner.mark_bye()
                    self._json(200, {"ok": True})
                    return
                if path == "/api/config":
                    if not self._authorized():
                        self._json(403, {"error": "forbidden"})
                        return
                    self._json(200, {"ok": True, "config": load_config()})
                    return
                if path == "/api/mode":
                    if not self._authorized():
                        self._json(403, {"error": "forbidden"})
                        return
                    mode = owner.on_get_mode() if owner.on_get_mode else None
                    self._json(200, {"ok": True, "mode": mode})
                    return
                if path == "/api/icon":
                    # 页内缩略图用：直接回图片字节。带上 mtime 由前端做缓存失效。
                    if not self._authorized():
                        self._json(403, {"error": "forbidden"})
                        return
                    i = self._page_arg()
                    if i is None:
                        self._json(400, {"error": "bad page"})
                        return
                    name = page_entry(load_config(), i).get("icon") or ""
                    full = icon_path(name) if name else ""
                    if not name or not os.path.exists(full):
                        self._json(404, {"error": "no icon"})
                        return
                    try:
                        with open(full, "rb") as f:
                            data = f.read()
                    except OSError:
                        self._json(404, {"error": "no icon"})
                        return
                    mime = ICON_MIME.get(name.rsplit(".", 1)[-1].lower(),
                                         "application/octet-stream")
                    self._send(200, data, mime)
                    return
                if path == "/api/scheme/export":
                    # 只读不写盘：导出一份当前页的方案文件给前端下载
                    if not self._authorized():
                        self._json(403, {"error": "forbidden"})
                        return
                    i = self._page_arg()
                    if i is None:
                        self._json(400, {"ok": False, "error": "页码无效"})
                        return
                    cfg = load_config()
                    try:
                        scheme = export_scheme(cfg, i)
                    except Exception as e:      # 导出失败不该拖垮服务
                        self._json(500, {"ok": False, "error": "导出失败：%s" % (e,)})
                        return
                    owner.on_event("导出方案「%s」：%d 个按键"
                                   % (page_name(cfg, i), len(scheme["bindings"])))
                    self._json(200, {"ok": True, "scheme": scheme,
                                     "filename": scheme_filename(page_name(cfg, i))})
                    return
                if path == "/api/page/copy/preview":
                    # 只算不写：确认框要能说清「哪些过来、哪些留原生、哪些会丢」
                    if not self._authorized():
                        self._json(403, {"error": "forbidden"})
                        return
                    i = self._page_arg()
                    if i is None:
                        self._json(400, {"ok": False, "error": "页码无效"})
                        return
                    source = (parse_qs(urlsplit(self.path).query).get("from") or [""])[0]
                    try:
                        plan = copy_preview(load_config(), i, source,
                                            self._preset_of(source))
                    except SchemeError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    self._json(200, {"ok": True, "plan": plan})
                    return
                if path == "/api/capture/result":
                    if not self._authorized():
                        self._json(403, {"error": "forbidden"})
                        return
                    self._json(200, {"ok": True, "result": owner.state.poll()})
                    return
                self._json(404, {"error": "not found"})

            def do_POST(self):
                path = urlsplit(self.path).path
                if not self._authorized():
                    self._json(403, {"error": "forbidden"})
                    return
                if path == "/api/icon":
                    # body 是图片原始字节，不能按 JSON 读
                    self._upload_icon()
                    return
                if path == "/api/scheme/import":
                    # body 就是方案文件本身（可能是 8 MB），不是 JSON 包一层
                    i = self._page_arg()
                    if i is None:
                        self._json(400, {"ok": False, "error": "页码无效"})
                        return
                    raw = self._raw_body(SCHEME_MAX_BYTES)
                    if raw is None:
                        self._json(413, {"ok": False, "error": "方案文件过大（上限 8 MB）"})
                        return
                    cfg = load_config()
                    snap = snapshot_page(cfg, i)
                    try:
                        cfg, summary = import_scheme(cfg, i, raw)
                    except SchemeError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    owner._undo[i] = snap
                    if owner.on_config_saved:
                        owner.on_config_saved(cfg)
                    owner.on_event("导入方案「%s」到页 %d：%d 个按键（来自 %s，"
                                   "保留 %d 条更高版本设置，丢弃 %d 条）"
                                   % (summary["name"], i + 1, summary["count"],
                                      summary.get("platform") or "未知平台",
                                      summary.get("future", 0),
                                      summary.get("dropped", 0)))
                    self._json(200, {"ok": True, "config": cfg, "summary": summary})
                    return
                payload = self._body()
                if path == "/api/config":
                    # 规整时统计「保留了几条来自更高版本的设置、丢了几条坏数据」，
                    # 让说明页能在状态条上说清楚 —— 静默即损坏。
                    report = {}
                    cfg = save_config(payload.get("config", payload), report)
                    if owner.on_config_saved:
                        owner.on_config_saved(cfg)
                    owner.on_event("自定义配置已保存")
                    self._json(200, {"ok": True, "config": cfg, "report": report})
                elif path == "/api/page/copy":
                    i = self._page_arg(payload)
                    if i is None:
                        self._json(400, {"ok": False, "error": "页码无效"})
                        return
                    source = str(payload.get("from") or "")
                    cfg = load_config()
                    snap = snapshot_page(cfg, i)     # 撤销用，和导入共用一套
                    try:
                        cfg, summary = copy_page(cfg, i, source,
                                                 self._preset_of(source))
                    except SchemeError as e:
                        self._json(400, {"ok": False, "error": str(e)})
                        return
                    owner._undo[i] = snap
                    if owner.on_config_saved:
                        owner.on_config_saved(cfg)
                    owner.on_event("由「%s」复制到页 %d：%d 条设置（覆盖原有 %d 条）"
                                   % (summary["label"], i + 1, summary["count"],
                                      summary["old_count"]))
                    self._json(200, {"ok": True, "config": cfg, "summary": summary})
                elif path == "/api/page/rename":
                    i = self._page_arg(payload)
                    if i is None:
                        self._json(400, {"ok": False, "error": "页码无效"})
                        return
                    cfg = load_config()
                    name, err = validate_page_name(cfg, i, payload.get("name"))
                    if err:
                        self._json(400, {"ok": False, "error": err})
                        return
                    cfg["pages"][i]["name"] = name
                    cfg = save_config(cfg)
                    if owner.on_config_saved:
                        owner.on_config_saved(cfg)
                    owner.on_event("自定义页 %d 改名为「%s」" % (i + 1, name))
                    self._json(200, {"ok": True, "name": name, "config": cfg})
                elif path == "/api/icon/reset":
                    i = self._page_arg(payload)
                    if i is None:
                        self._json(400, {"ok": False, "error": "页码无效"})
                        return
                    remove_page_icon_files(i)
                    cfg = load_config()
                    cfg["pages"][i]["icon"] = ""
                    cfg = save_config(cfg)
                    if owner.on_config_saved:
                        owner.on_config_saved(cfg)
                    owner.on_event("自定义页 %d 图标已恢复默认" % (i + 1))
                    self._json(200, {"ok": True, "config": cfg})
                elif path == "/api/scheme/undo":
                    i = self._page_arg(payload)
                    if i is None:
                        self._json(400, {"ok": False, "error": "页码无效"})
                        return
                    snap = owner._undo.pop(i, None)
                    if not snap:
                        self._json(400, {"ok": False, "error": "没有可撤销的覆盖操作"})
                        return
                    cfg = restore_page(load_config(), i, snap)
                    if owner.on_config_saved:
                        owner.on_config_saved(cfg)
                    owner.on_event("撤销：页 %d 已恢复为上一次覆盖前的设置" % (i + 1))
                    self._json(200, {"ok": True, "config": cfg})
                elif path == "/api/capture/start":
                    source = payload.get("source")
                    page = self._page_arg(payload)
                    try:
                        owner.state.start(source, page if page is not None else 0)
                        owner.on_event("开始捕获快捷键：%s（自定义页 %d）" %
                                       (SOURCE_BY_ID[source]["label"],
                                        (page if page is not None else 0) + 1))
                        self._json(200, {"ok": True})
                    except (ValueError, KeyError) as e:
                        self._json(400, {"error": str(e)})
                elif path == "/api/mode":
                    mode = payload.get("mode")
                    ok = bool(owner.on_set_mode and owner.on_set_mode(mode))
                    owner.on_event("说明页切换模式：%s%s" % (mode, "（已拒绝）" if not ok else ""))
                    self._json(200 if ok else 403, {"ok": ok})
                elif path == "/api/bye":
                    owner.mark_bye()
                    self._json(200, {"ok": True})
                elif path == "/api/capture/cancel":
                    owner.state.cancel()
                    self._json(200, {"ok": True})
                else:
                    self._json(404, {"error": "not found"})

        return Handler
