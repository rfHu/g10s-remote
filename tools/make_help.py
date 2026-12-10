"""生成按键说明页 help.html —— 单文件，所有图片以 base64 内嵌。

产物会被 build.bat 打进 exe，运行时由 bridge.py 的 open_help() 打开，
不产生任何外部文件。

设计要点：
- 遥控器图是从原图裁掉白边后的 assets/remote-crop.jpg，本体撑满画布；
- 卡片用按键锚点定位，JS 兜底推开重叠；
- 连线在运行时按 DOM 实际像素坐标绘制（viewBox = 真实尺寸），
  因此线宽恒定、端点精准、窗口缩放自动重算；
- hover 卡片会高亮对应连线与遥控器上的按键光圈。

用法：python tools/make_help.py
"""
import base64
import html as html_mod
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import custom_mode

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REMOTE = os.path.join(ROOT, "assets", "remote-crop.jpg")
ICON_DIALOG = os.path.join(ROOT, "app-preview-dialog.png")
ICON_WATCH = os.path.join(ROOT, "app-preview-watch.png")
ICON_PRECISE = os.path.join(ROOT, "app-preview-precise.png")
ICON_CUSTOM1 = os.path.join(ROOT, "app-preview-custom1.png")
ICON_CUSTOM2 = os.path.join(ROOT, "app-preview-custom2.png")
WHALE = os.path.join(ROOT, "assets", "whale-chan.png")
QR_WECHAT = os.path.join(ROOT, "assets", "qr-wechat-crop.jpg")
QR_ALIPAY = os.path.join(ROOT, "assets", "qr-alipay-crop.jpg")
VERSION_FILE = os.path.join(ROOT, "VERSION")
CHANGELOG = os.path.join(ROOT, "CHANGELOG.md")
OUT = os.path.join(ROOT, "help.html")


def read_version():
    """版本号单一来源：VERSION 文件。禁止在别处手写版本号。"""
    with open(VERSION_FILE, encoding="utf-8") as f:
        return f.read().strip()


def data_uri(path, mime):
    with open(path, "rb") as f:
        return "data:%s;base64,%s" % (mime, base64.b64encode(f.read()).decode())


# 按键中心点，单位是「裁剪后遥控器图」的百分比 —— 从叠加 10% 网格的标定图上读出。
# 连线终点就用这些坐标定位，务必与图片保持一致。
KEY = {
    "power": (28.0, 12.0),
    "play": (30.0, 16.5),
    "back": (70.0, 16.5),   # 右上角飞鼠 / 陀螺仪开关，未接管
    "ring": (50.0, 27.5),   # 方向环中心圆圈，OK 键
    "updown": (50.0, 21.0), # 方向环上箭头：上 / 下（观看模式=滚轮）
    "dir": (42.0, 29.0),    # 方向环左箭头：左 / 右方向
    "up": (50.0, 22.0),     # 方向环上箭头（自定义页单独指向）
    "down": (50.0, 36.0),   # 方向环下箭头
    "left": (28.0, 29.0),   # 方向环左箭头
    "right": (72.0, 29.0),  # 方向环右箭头
    "ret": (30.0, 41.0),    # 房子 + 弯箭头
    "lamp": (70.0, 41.0),   # ≡ + 灯泡
    "pgup": (30.0, 48.0),
    "pgdn": (30.0, 55.0),
    "pgpair": (30.0, 51.5),  # PgUp / PgDn 合起来讲时的锚点
    "mic": (50.0, 54.0),
    "volup": (75.0, 48.0),
    "voldn": (75.0, 55.0),
    "volpair": (75.0, 51.5),  # VOL+ / VOL- 合起来讲时的锚点
    "del": (43.0, 65.0),
    "mute": (62.0, 65.0),
}

# 自定义页沿用同一张遥控器图：源键 -> (锚点, 左右侧)。位置由 KEY 自动带出。
CUSTOM_LAYOUT = {
    "vk:0xB3":       ("play",    "left"),
    "vk:0xA6":       ("ret",     "left"),
    "vk:0xAC":       ("ret",     "left"),
    "vk:0x21":       ("pgup",    "left"),
    "vk:0x22":       ("pgdn",    "left"),
    "vk:0x2E":       ("del",     "left"),
    "vk:0x26":       ("up",      "right"),
    "vk:0x28":       ("down",    "left"),
    "vk:0x25":       ("left",    "left"),
    "vk:0x27":       ("right",   "right"),
    "consumer:0x41": ("ring",    "right"),
    "mouse:left":    ("ring",    "right"),
    "vk:0x5D":       ("lamp",    "right"),
    "consumer:0xCF": ("mic",     "right"),
    "consumer:0xE9": ("volup",   "right"),
    "consumer:0xEA": ("voldn",   "right"),
}


# 自定义页里「左」排在「下」前面；四个方向键已各有独立锚点，不再共用。
CUSTOM_POS_OVERRIDE = {
    "vk:0x25": 28.5,              # 左，显示在下前面
    "vk:0x28": 30.5,              # 下，显示在左后面
    "vk:0x26": KEY["up"][1],          # 上
    "vk:0x27": KEY["ring"][1] - 0.5,  # 右，排在 OK 前面
    "consumer:0x41": KEY["right"][1] + 0.5,  # OK（飞鼠关），排在右方向键后面
    "mouse:left": 32.0,                     # OK（飞鼠开），排在飞鼠关后面
    # 麦克风锚点在遥控器正中（50,54），夹在两张音量键中间时它的线会横穿
    # 音量键那两条向右的线。把它排到两张音量键下面，线只从下往上回中线。
    "consumer:0xE9": 47.0,                  # 音量+
    "consumer:0xEA": 52.0,                  # 音量−
    "consumer:0xCF": 60.0,                  # 麦克风，排最后
}
CUSTOM_FORCE_WIRE = {"consumer:0x41", "mouse:left"}  # 两张 OK 共用中心锚点，都要画线


def custom_layout_json():
    return json.dumps({
        sid: {
            "key": key,
            "side": side,
            "pos": CUSTOM_POS_OVERRIDE.get(sid, KEY[key][1]),
            "forceWire": sid in CUSTOM_FORCE_WIRE,
        }
        for sid, (key, side) in CUSTOM_LAYOUT.items()
    }, ensure_ascii=False)

# 每行：(按键锚点, 按键名, 映射动作, 说明, 是否被程序接管)
# kind = "on" 接管（实线 + 主题色）/ "off" 原生（虚线 + 灰）
DIALOG_LEFT = [
    ("power", "电源", "—", "红外信号，蓝牙连接下无效", "off"),
    ("play", "播放", "Ctrl+N", "新建对话", "on"),
    ("dir", "左 / 右方向", "—", "移动光标", "off"),
    ("ret", "返回", "Esc / 右键", "单击打断 AI 输出；按住不放 → 鼠标右键", "on"),
    ("pgpair", "PgUp / PgDn", "Ctrl+[ / Ctrl+]", "上一个 / 下一个对话", "on"),
    ("del", "DEL", "—", "退格，删掉刚打错的字", "off"),
]
DIALOG_RIGHT = [
    ("back", "飞鼠开关", "—", "开启陀螺仪控制鼠标；开启后 OK 键变鼠标左键", "off"),
    ("ring", "方向环 / OK", "方向键 / Alt+Tab", "走光标；中间 OK 切窗口", "on"),
    ("lamp", "灯泡", "回车", "发送消息", "on"),
    ("mic", "麦克风", "Ctrl+Win", "语音输入；大部分窗口点击时会把光标直接置入输入框", "on"),
    ("volpair", "VOL + / −", "—", "音量加减", "off"),
    ("mute", "静音", "—", "切换模式，不动音量", "on"),
]
WATCH_LEFT = [
    ("power", "电源", "—", "红外信号，蓝牙连接下无效", "off"),
    ("play", "播放", "播放 / 暂停", "原生媒体控制", "on"),
    ("dir", "左 / 右方向", "—", "光标移动、视频进退", "off"),
    ("ret", "返回", "浏览器后退 / 右键", "单击回到上一页；按住不放 → 鼠标右键", "on"),
    ("pgpair", "PgUp / PgDn", "Ctrl+Tab / Ctrl+Shift+Tab", "下一个 / 上一个标签页", "on"),
    ("del", "DEL", "—", "退格", "off"),
]
WATCH_RIGHT = [
    ("back", "飞鼠开关", "—", "开启陀螺仪控制鼠标；开启后 OK 键变鼠标左键", "off"),
    ("updown", "上 / 下", "滚轮", "滚动页面，比翻页更顺", "on"),
    ("ring", "OK", "Alt+Tab", "切窗口（飞鼠关时）", "on"),
    ("lamp", "灯泡", "回车", "确认输入框里的内容", "on"),
    ("mic", "麦克风", "Ctrl+Win", "语音输入；大部分窗口点击时会把光标直接置入输入框", "on"),
    ("volpair", "VOL + / −", "—", "音量加减", "off"),
    ("mute", "静音", "—", "切换模式，不动音量", "on"),
]

# 精准鼠标模式：整套鼠标操作集中在遥控器上，用来在沙发/床上点小目标。
# 手感参数写死在程序里（10%→100% 屏宽/秒，600ms 加速到位），不提供调节入口。
PRECISE_LEFT = [
    ("power", "电源", "—", "红外信号，蓝牙连接下无效", "off"),
    ("play", "播放", "Win+Q", "打开 Windows 搜索", "on"),
    ("ret", "返回", "鼠标中键", "单击中键；按住稍久松开 → 鼠标右键", "on"),
    ("pgpair", "PgUp / PgDn", "滚轮向上 / 向下", "滚动页面，一格一格滚", "on"),
    ("lamp", "灯泡", "回车", "确认输入框里的内容", "on"),
]
PRECISE_RIGHT = [
    ("back", "飞鼠开关", "—", "开启后陀螺仪也能直接控鼠标，两种方式可混用", "off"),
    ("updown", "上 / 下", "鼠标上下移动", "按住持续移动，越按越快，松开即停", "on"),
    ("dir", "左 / 右", "鼠标左右移动", "同上", "on"),
    ("ring", "OK", "鼠标左键", "飞鼠关时点一下（飞鼠开时本来就是左键）", "on"),
    ("mic", "麦克风", "Ctrl+Win", "语音输入，和另外两个模式一致", "on"),
    ("volpair", "VOL + / −", "—", "音量加减", "off"),
    ("mute", "静音", "—", "切换模式，不动音量", "on"),
]


# 出厂默认行为：没被用户改过的键显示这些值，文字用浅灰。
# 灰字统一一句话、只说「它本身是什么」，与对话/观看模式卡片同一口径：
# 不写「不可修改」「改建后会怎样」这类解释，卡片标题和页脚已经讲过。
CUSTOM_DEFAULTS = {
    "vk:0xB3":       ("播放/暂停", "播放 / 暂停键"),
    "vk:0xA6":       ("浏览器后退", "浏览器后退键"),
    "vk:0xAC":       ("浏览器主页", "浏览器主页键"),
    "vk:0x5D":       ("菜单键", "菜单键（Apps）"),
    "vk:0x21":       ("PageUp", "PageUp 键"),
    "vk:0x22":       ("PageDown", "PageDown 键"),
    "vk:0x26":       ("↑", "↑ 键"),
    "vk:0x28":       ("↓", "↓ 键"),
    "vk:0x25":       ("←", "← 键"),
    "vk:0x27":       ("→", "→ 键"),
    "vk:0x2E":       ("Backspace", "Backspace 键"),
    "consumer:0x41": ("无", "无对应键（飞鼠关）"),
    "consumer:0xCF": ("无", "无对应键"),
    "consumer:0xE9": ("音量 +", "音量 +（未改建）"),
    "consumer:0xEA": ("音量 −", "音量 −（未改建）"),
    "mouse:left":    ("鼠标左键", "鼠标左键"),
}

# 这些按钮没有可映射的键盘事件，或按需求暂不允许修改；仍要展示默认行为。
# 电源、静音放左列（一上一下），把左右两列的卡片数量拉开差距的问题解决掉。
CUSTOM_READONLY = [
    {"id": "power",   "label": "电源",        "key": "power",   "side": "left",
     "default": "无",        "note": "红外信号，蓝牙连接下无效"},
    {"id": "back",    "label": "飞鼠开关",    "key": "back",    "side": "right",
     "default": "鼠标开关",   "note": "硬件开关，无键盘事件"},
    {"id": "mute",    "label": "静音",        "key": "mute",    "side": "left",
     "default": "切换模式",   "note": "切换模式，不动音量"},
]

# 「不可改」卡片也按遥控器纵向位置排；静音要成为左列最后一张，排在 DEL 之后。
CUSTOM_READONLY_POS = {"mute": 68.0}


def custom_readonly_json():
    rows = []
    for row in CUSTOM_READONLY:
        item = dict(row)
        item["pos"] = CUSTOM_READONLY_POS.get(row["id"], KEY[row["key"]][1])
        rows.append(item)
    return json.dumps(rows, ensure_ascii=False)


def build_cards(rows):
    """生成一侧的卡片。top 先用按键锚点的 y%，运行时 JS 会推开重叠。"""
    out = []
    for key, name, action, desc, kind in rows:
        pos = KEY[key][1]
        out.append(
            '<div class="card %s" data-key="%s" data-kind="%s" data-pos="%.1f" '
            'style="top:%.1f%%">'
            '<div class="r1"><span class="k">%s</span><span class="v">%s</span></div>'
            '<div class="d">%s</div></div>'
            % (kind, key, kind, pos, pos, name, action, desc))
    return "\n".join(out)


def build_anchors():
    """遥控器图上的透明锚点，中心对准按键，供连线与 hover 高亮定位。"""
    out = []
    for key, (x, y) in KEY.items():
        out.append('<i class="anchor" data-key="%s" style="left:%.1f%%;top:%.1f%%"></i>'
                   % (key, x, y))
    return "\n".join(out)


def _inline_md(text):
    """CHANGELOG 条目里的行内标记：`代码` 与 **粗体**。

    先做 HTML 转义再还原标记，避免 CHANGELOG 内容破坏页面结构。
    """
    s = html_mod.escape(text)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    return s


def build_changelog():
    """把 CHANGELOG.md 解析成版本日志卡片（数据只有 CHANGELOG.md 一份来源）。"""
    with open(CHANGELOG, encoding="utf-8") as f:
        text = f.read()
    # 每个版本：## vX.Y.Z — YYYY-MM-DD，下面是 - 条目
    blocks = re.split(r"^##\s+", text, flags=re.M)[1:]
    out = []
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue
        title = lines[0]
        # 版本号允许带预发布后缀：v0.0.4-pre、v0.1.0-rc1
        m = re.match(r"(v[\d.]+(?:-[0-9A-Za-z.]+)?)\s*[—-]\s*(\d{4}-\d{2}-\d{2})", title)
        if m:
            ver, date = m.group(1), m.group(2)
        else:
            ver, date = title, ""
        items = [ln[1:].strip() for ln in lines[1:] if ln.startswith("- ")]
        lis = "\n".join("<li>%s</li>" % _inline_md(it) for it in items)
        out.append(
            '<div class="ver-block"><div class="ver-head">'
            '<span class="ver-tag">%s</span><span class="ver-date">%s</span></div>'
            '<ul>%s</ul></div>' % (html_mod.escape(ver), html_mod.escape(date), lis))
    return "\n".join(out)


TPL = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>G10S 遥控器按键说明</title>
<style>
  :root {
    --ink:#1f2328; --muted:#57606a; --faint:#8b949e;
    --line:#e3e5e8; --bg:#f4f5f7;
  }
  * { box-sizing:border-box; }
  body {
    margin:0; padding:0 0 64px; background:var(--bg); color:var(--ink);
    font:14px/1.6 "Segoe UI", "Microsoft YaHei", system-ui, sans-serif;
  }
  .topbar { background:#fff; border-bottom:1px solid var(--line); }
  .topbar-inner { max-width:1120px; margin:0 auto; padding:20px 28px 0; }
  h1 { margin:0 0 2px; font-size:20px; font-weight:650; letter-spacing:.2px; }
  h1 .ver { font-size:12px; font-weight:600; color:#57606a; background:#eef0f3;
            border:1px solid #dcdfe4; border-radius:6px; padding:2px 8px;
            margin-left:10px; vertical-align:middle; letter-spacing:0; }
  .sub { margin:0 0 16px; color:var(--muted); font-size:12.5px; }
  nav { display:flex; gap:6px; justify-content:center; flex-wrap:wrap; }
  nav button {
    border:1px solid transparent; border-bottom:0; background:none;
    padding:9px 17px; border-radius:9px 9px 0 0; font:inherit; font-weight:550;
    color:var(--muted); cursor:pointer; transition:background .15s,color .15s;
  }
  nav button:hover { color:var(--ink); background:#f6f7f9; }
  nav button.on { color:var(--ink); background:var(--bg); border-color:var(--line); }
  main { max-width:1120px; margin:0 auto; padding:26px 28px; }
  section { display:none; }
  section.on { display:block; }
  .lead { margin:0; color:var(--muted); font-size:13.5px; }
  .lead b { color:var(--ink); }
  .mode-jump { margin:12px 0 16px; padding:6px 12px; border:1px solid #7C3AED;
               border-radius:8px; background:#fff; color:#7C3AED;
               font-family:inherit; font-size:12px; cursor:pointer; }
  .mode-jump.on { background:#6D28D9; color:#fff; }
  .mode-jump:disabled { border-color:var(--line); background:var(--bg);
                        color:#9aa1a9; cursor:not-allowed; }

  /* ---- 模式切换页 ---- */
  .modes { display:grid; grid-template-columns:repeat(5,minmax(0,1fr)); gap:14px;
           margin:22px auto 0; max-width:1180px; }
  section#p1 > .lead { text-align:center; }
  .mode {
    display:flex; flex-direction:column; align-items:center; text-align:center;
    background:#fff; border:1px solid var(--line); border-radius:14px; padding:22px 14px;
    box-shadow:0 1px 3px rgba(27,31,36,.04); min-height:200px;
  }
  .mode img { width:76px; height:76px; border-radius:18px; flex:none;
              box-shadow:0 2px 10px rgba(27,31,36,.14); }
  .mode h3 { margin:14px 0 5px; font-size:16px; }
  .mode p { margin:0; color:var(--muted); font-size:12.5px; line-height:1.55; }
  .mode.soon {
    justify-content:center; background:#fafbfc; border-style:dashed;
    box-shadow:none; color:var(--faint);
  }
  .mode.soon .soon-ico { font-size:34px; line-height:1; opacity:.55; }
  .mode.soon h3 { color:var(--muted); }
  .switch-how {
    position:relative; max-width:860px; background:#fff; border:1px solid var(--line);
    border-radius:14px; padding:20px 24px 18px 26px; margin:18px auto 0; overflow:hidden;
  }
  .switch-how::before { content:""; position:absolute; left:0; top:0; bottom:0;
                        width:3px; background:#5b8def; }
  .switch-how h3 { margin:0 0 10px; font-size:15px; }
  .switch-how ol { margin:0; padding-left:20px; color:#38414a; }
  .switch-how li { margin:6px 0; }
  kbd {
    display:inline-block; padding:1px 7px; margin:0 2px; border-radius:5px;
    background:#eef0f3; border:1px solid #dcdfe4;
    font:12px/1.7 ui-monospace, Consolas, monospace;
  }
  .hint { margin-top:14px; padding:12px 14px; border-radius:9px;
          background:#fff8e6; border:1px solid #f0dfae; color:#6b5417; font-size:12.5px; }
  .info-card {
    position:relative; max-width:860px; background:#fff; border:1px solid var(--line);
    border-radius:14px; padding:18px 24px 18px 26px; margin:14px auto 0; overflow:hidden;
  }
  .info-card::before { content:""; position:absolute; left:0; top:0; bottom:0;
                       width:3px; background:#24A15A; }
  .info-card h3 { margin:0 0 8px; font-size:15px; }
  .info-card p { margin:0; color:#38414a; font-size:13px; line-height:1.7; }
  .info-card ol { margin:0; padding-left:20px; color:#38414a; font-size:13px; line-height:1.7; }
  .info-card li { margin:4px 0; }

  /* ---- 连线图 ---- */
  .stage {
    --accent:#24A15A;
    position:relative; display:grid; grid-template-columns:minmax(0,1fr) auto minmax(0,1fr);
    gap:30px; align-items:stretch; margin-top:24px;
  }
  .stage[data-mode="watch"] { --accent:#2563C7; }
  .stage[data-mode="precise"] { --accent:#0E8F86; }
  /* 两个自定义页的 data-mode 是 custom1/custom2，用前缀匹配 */
  .stage[data-mode^="custom"] { --accent:#7C3AED; }
  /* 自定义页的图片高度由脚本按两列卡片的上下边界算，这里不给初始高度 */
  .side { position:relative; min-width:0; }
  .remote-frame {
    position:relative; height:720px; aspect-ratio:379/1164; margin:0 auto;
    border-radius:20px; background:#fafbfc;
    box-shadow:0 3px 18px rgba(27,31,36,.10), 0 0 0 1px rgba(27,31,36,.06);
  }
  .remote-frame img { display:block; width:100%; height:100%;
                      object-fit:cover; border-radius:20px; }
  .anchor {
    position:absolute; width:15px; height:15px; margin:-7.5px 0 0 -7.5px;
    border-radius:50%; border:1.5px solid var(--accent);
    background:rgba(255,255,255,.6); z-index:3; pointer-events:none;
    opacity:0; transform:scale(.6); transition:opacity .18s,transform .18s;
    box-shadow:0 0 0 4px rgba(255,255,255,.35);
  }
  .anchor.show { opacity:1; transform:scale(1); }
  .wires { position:absolute; inset:0; width:100%; height:100%;
           z-index:2; pointer-events:none; overflow:visible; }
  .wire { fill:none; stroke:var(--accent); stroke-width:1.6; stroke-linecap:round;
          opacity:.34; transition:opacity .18s,stroke-width .18s; }
  .wire.hot { opacity:.95; stroke-width:2.6; }
  .wire.off { stroke:#9aa1a9; stroke-dasharray:4 4; opacity:.42; }
  .wire.off.hot { opacity:.95; }
  .dot { fill:var(--accent); opacity:.65; transition:opacity .18s; }
  .dot.off { fill:#9aa1a9; opacity:.7; }
  .dot.hot { opacity:1; }
  .card {
    position:absolute; left:0; right:0; transform:translateY(-50%);
    background:#fff; border:1px solid var(--line); border-radius:11px;
    padding:9px 13px; box-shadow:0 1px 3px rgba(27,31,36,.05);
    z-index:4; cursor:default;
    transition:border-color .18s,box-shadow .18s;
  }
  .card:hover { border-color:var(--accent); box-shadow:0 5px 16px rgba(27,31,36,.11); }
  .card .r1 { display:flex; align-items:baseline; justify-content:space-between; gap:10px; }
  .card .k { font-size:11.5px; color:var(--faint); white-space:nowrap; }
  .card .v { font-size:14px; font-weight:650; color:var(--accent); white-space:nowrap; }
  .card .d { font-size:11.5px; color:var(--muted); }
  .card.custom-card { padding:10px 12px; cursor:default; }
  .custom-card .card-actions { margin-top:7px; }
  .custom-card .combo { margin:0 0 6px; padding:6px 9px; font-size:12px; }
  .capture-row { display:flex; gap:6px; align-items:stretch; margin-bottom:8px; }
  .capture-row .combo { flex:1; min-width:0; height:30px; margin:0; padding:0 9px;
                        line-height:28px; }
  .combo-del { width:30px; height:30px; margin:0; padding:0; flex:none;
               border:1px solid #e3e5e8; border-radius:9px; background:#fff;
               color:#9aa1a9; font-size:16px; line-height:28px; cursor:pointer; }
  .combo-del:hover { color:#B42318; border-color:#B42318; }
  .mouse-sel { width:86px; height:30px; flex:none; border:1px solid var(--line);
               border-radius:9px; background:#fff; color:var(--muted);
               padding:0 4px; font-size:12px; }
  .mouse-sel.active { border-color:#6D28D9; color:#6D28D9; font-weight:600; }
  .custom-card.default .combo-del { display:none; }
  .custom-card .note { padding:5px 8px; font-size:12px; }
  .custom-card .v { display:none; }   /* 默认功能不写在右上角，改过之后会对不上 */
  .custom-card .note::placeholder { color:#9aa1a9; }
  .custom-card.readonly .d { color:#9aa1a9; font-size:11.5px; margin-top:6px; }
  .custom-card.readonly .k::after { content:"（不可改）"; color:#9aa1a9; font-weight:400; }
  /* 鼠标移动的速度行：只在选了「鼠标移动」的卡片上出现，整页共用一份值。
     正式版里这一行不生成 —— 速度写死在程序里，用户只选方向。 */
  .ptr-row { margin-top:8px; font-size:11.5px; color:var(--muted); }
  .ptr-row[hidden] { display:none; }
  .ptr-row .ptr-k { color:#5b636e; margin-bottom:5px; }
  .ptr-row .ptr-inline { display:flex; align-items:center; gap:6px; }
  .ptr-row input { width:58px; margin:0; padding:4px 6px; font:inherit;
                   font-size:11.5px; border:1px solid var(--line); border-radius:6px;
                   background:#fff; color:#2b3138; }
  .ptr-row .ptr-arrow { color:#9aa1a9; }
  /* 来自更新版本的设置：本版本不认识，只保留不执行。标灰 + 一句说明，
     不隐藏 —— 用户得看得见「这里有一条在等升级」，才敢去升级。 */
  .custom-card.future { background:#fbfcfd; border-color:#d6dae0; border-style:dashed; }
  .custom-card.future .combo { border-color:#d6dae0; background:#f6f7f9; color:#8b949e; }
  .custom-card.future .future-note { color:#8b949e; font-size:11.5px; line-height:1.5;
                                     margin-top:6px; }
  .custom-card.future .k::after { content:"（更高版本）"; color:#9aa1a9; font-weight:400; }
  /* 认不出源键的条目在遥控器图上没有位置，只能放在页头说一句 */
  .future-bar { max-width:860px; margin:10px auto 0; padding:8px 12px;
                border:1px dashed #d6dae0; border-radius:9px; background:#fbfcfd;
                color:#6b7280; font-size:12.5px; line-height:1.55; }
  .future-bar[hidden] { display:none; }
  /* 原生键：弱化，但仍走同一套连线体系 */
  .card.off { background:#fbfcfd; }
  .card.off .v { color:#9aa1a9; font-weight:600; }
  .card.off .k { color:#8b949e; }

  .foot { margin-top:14px; color:var(--faint); font-size:12.5px; }

  /* ---- 自定义按键 ---- */
  .custom-tools {
    max-width:860px; margin:18px auto 0; background:#fff; border:1px solid var(--line);
    border-radius:13px; padding:14px 18px; display:flex; align-items:center;
    gap:12px; flex-wrap:wrap; box-shadow:0 1px 3px rgba(27,31,36,.04);
  }
  .switch { position:relative; width:44px; height:24px; flex:none; }
  .switch input { opacity:0; width:0; height:0; }
  .slider { position:absolute; inset:0; background:#c8cdd4; border-radius:999px;
            cursor:pointer; transition:background .18s; }
  .slider:before { content:""; position:absolute; width:18px; height:18px; left:3px; top:3px;
                   background:#fff; border-radius:50%; transition:transform .18s;
                   box-shadow:0 1px 3px rgba(0,0,0,.2); }
  .switch input:checked + .slider { background:#7C3AED; }
  .switch input:checked + .slider:before { transform:translateX(20px); }
  .switch-label { font-size:13px; color:#38414a; }
  .custom-tools button {
    margin-left:auto; border:1px solid var(--line); background:#fff; color:var(--muted);
    border-radius:8px; padding:7px 14px; font:inherit; font-size:12.5px; cursor:pointer;
    transition:.15s;
  }
  .custom-tools button:hover { border-color:#7C3AED; color:#7C3AED; }
  .custom-tools .mode-jump { margin:0; flex:none; }
  /* 整页操作（导出/导入/复制/清空）当成一组：换行时整组一起下来，
     不会出现「复制按钮掉到第二行、和清空挤在一起」这种拆散。 */
  .custom-tools .tool-actions {
    display:flex; align-items:center; gap:12px; margin-left:auto;
    flex-wrap:nowrap; justify-content:flex-end;
  }
  .custom-tools .tool-actions button { margin-left:0; }
  .custom-tools .copy-box { display:flex; align-items:center; gap:8px; }
  .custom-tools .copy-box select {
    margin:0; border:1px solid var(--line); background:#fff; color:var(--muted);
    border-radius:8px; padding:7px 8px; font:inherit; font-size:12.5px; cursor:pointer;
    max-width:150px;
  }
  .custom-tools button.primary { background:#7C3AED; border-color:#7C3AED; color:#fff; }
  .custom-tools button.primary:hover { background:#6D28D9; }
  .custom-grid {
    display:grid; grid-template-columns:repeat(auto-fill,minmax(238px,1fr));
    gap:12px; max-width:860px; margin:16px auto 0;
  }
  .key-card {
    background:#fff; border:1px solid var(--line); border-radius:12px;
    padding:14px 15px; box-shadow:0 1px 3px rgba(27,31,36,.04);
    transition:border-color .18s,box-shadow .18s;
  }
  .key-card.capturing { border-color:#7C3AED; box-shadow:0 0 0 3px rgba(124,58,237,.12); }
  .key-top { display:flex; align-items:baseline; justify-content:space-between; gap:8px; }
  .key-name { font-size:14px; font-weight:650; }
  .key-src { font:11px/1.5 ui-monospace, Consolas, monospace; color:var(--faint); }
  .combo {
    display:block; width:100%; margin:10px 0 8px; padding:9px 11px; text-align:left;
    border:1px dashed #cfd4da; border-radius:9px; background:#fafbfc;
    color:var(--faint); font:inherit; font-size:13px; cursor:pointer; transition:.15s;
  }
  .combo:hover { border-color:#7C3AED; color:#7C3AED; }
  .combo.set { border-style:solid; border-color:#7C3AED; background:#f6f2ff;
               color:#5B21B6; font-weight:600; }
  .note {
    width:100%; border:1px solid var(--line); border-radius:8px; padding:7px 10px;
    font:inherit; font-size:12.5px; color:var(--ink); background:#fff;
  }
  .note:focus, .combo:focus { outline:none; border-color:#7C3AED; }
  /* 状态文字放在页名与图标之间（.page-bar 中间的空位），不用把视线挪到卡片下方。
     它是中间那个可伸缩的格子：名字、图标宽度固定，文字占剩下的宽度并自然折行，
     不会被截断；没消息时只占 min-height，不挤动上下排版。 */
  .custom-status { flex:1 1 220px; min-width:0; margin:0; min-height:20px;
                   color:#7C3AED; font-size:12.5px; line-height:1.45; }
  .status-link { color:#5B21B6; font-weight:600; text-decoration:underline;
                 cursor:pointer; }
  .status-link:hover { color:#4C1D95; }
  .status-sep { margin:0 6px; opacity:.45; }
  /* 自定义页的说明段落紧跟在遥控器图后面：状态条搬去页头后这里会贴得太近，
     单独补一点间距（.foot 全局 14px 对其它模式页仍合适）。 */
  .custom-stage + .foot { margin-top:20px; }
  .custom-empty { max-width:860px; margin:12px auto 0; color:var(--faint); font-size:12.5px; }

  /* ---- 自定义页的页名与图标 ---- */
  .page-bar {
    max-width:860px; margin:10px auto 0; display:flex; align-items:center;
    justify-content:space-between; gap:14px; flex-wrap:wrap;
  }
  .page-name {
    display:inline-flex; align-items:center; gap:7px; padding:4px 9px; border-radius:8px;
    border:1px solid transparent; background:transparent; color:var(--ink);
    font:inherit; font-size:16px; font-weight:650; cursor:pointer; max-width:100%;
  }
  .page-name:hover { border-color:var(--line); background:#fff; }
  .page-name .pencil { color:var(--faint); font-size:12px; font-weight:400; }
  .page-name:hover .pencil { color:#7C3AED; }
  .page-name .name-input {
    width:150px; border:1px solid #7C3AED; border-radius:6px; padding:2px 7px;
    font:inherit; font-size:16px; font-weight:650; outline:none; color:var(--ink);
  }
  .page-name-err { color:#B42318; font-size:12px; margin-left:6px; }
  .page-icons { display:flex; align-items:center; gap:8px; }
  .page-icons img {
    width:30px; height:30px; border-radius:8px;
    box-shadow:0 1px 4px rgba(27,31,36,.16);
  }
  .page-icons img.is-default { box-shadow:none; opacity:.9; }
  .page-icons button {
    border:1px solid var(--line); background:#fff; color:var(--muted);
    border-radius:8px; padding:5px 11px; font:inherit; font-size:12px; cursor:pointer;
  }
  .page-icons button:hover { border-color:#7C3AED; color:#7C3AED; }
  .page-icons button.link { border-color:transparent; background:transparent; color:var(--faint); }
  .page-icons button.link:hover { color:#7C3AED; background:#f6f2ff; }
  .page-icons .tip { color:var(--faint); font-size:11.5px; }

  @media (max-width:1080px){
    .modes { grid-template-columns:repeat(2,minmax(0,1fr)); max-width:640px; }
  }

  /* ---- 联系我 ---- */
  .contact { max-width:760px; margin:0 auto; }
  .contact .intro { margin-bottom:22px; text-align:center; }
  .contact-list { display:grid; gap:12px; }
  .contact-item {
    display:flex; align-items:center; gap:16px; background:#fff;
    border:1px solid var(--line); border-radius:13px; padding:16px 20px;
    box-shadow:0 1px 3px rgba(27,31,36,.04);
  }
  .ci-icon {
    width:38px; height:38px; border-radius:10px; flex:none;
    display:flex; align-items:center; justify-content:center;
    background:#eef3ff; color:#3b6fd4;
  }
  .ci-icon svg { width:21px; height:21px; }
  .ci-body { min-width:0; }
  .ci-label { font-size:12px; color:var(--faint); }
  .ci-value { font-size:15px; font-weight:600; color:var(--ink);
              user-select:all; word-break:break-all; }
  .ci-copy {
    margin-left:auto; flex:none; border:1px solid var(--line); background:#fff;
    color:var(--muted); border-radius:8px; padding:5px 12px; font:inherit;
    font-size:12px; cursor:pointer; transition:.15s;
  }
  .ci-copy:hover { border-color:#3b6fd4; color:#3b6fd4; }
  .ci-copy.ok { border-color:#24A15A; color:#24A15A; }
  .ci-link {
    margin-left:auto; flex:none; border:1px solid var(--line); background:#fff;
    color:var(--muted); border-radius:8px; padding:5px 12px; font:inherit;
    font-size:12px; text-decoration:none; transition:.15s;
  }
  .ci-link:hover { border-color:#3b6fd4; color:#3b6fd4; }
  .ci-value a { color:inherit; text-decoration:none; border-bottom:1px dashed #b6bdc6; }
  .ci-value a:hover { color:#3b6fd4; border-bottom-color:#3b6fd4; }

  .reward { text-align:center;
    margin-top:26px; background:#fff; border:1px solid var(--line);
    border-radius:16px; padding:26px 28px;
    box-shadow:0 1px 3px rgba(27,31,36,.04);
  }
  .reward h3 { margin:0 0 6px; font-size:17px; }
  .reward > p { margin:0; color:var(--muted); font-size:13.5px; }
  .reward-main { display:flex; align-items:flex-start; justify-content:center;
                 gap:22px; margin-top:20px; flex-wrap:wrap; }
  .reward-whale {
    width:180px; flex:none; border-radius:12px;
    display:flex; align-items:center; justify-content:center; overflow:hidden;
  }
  .reward-whale img { max-width:100%; max-height:100%; object-fit:contain; }
  .qr-item { flex:none; text-align:center; cursor:zoom-in; }
  .qr-item img {
    width:168px; height:168px; object-fit:cover; border-radius:12px; display:block;
    border:1px solid var(--line); box-shadow:0 1px 4px rgba(27,31,36,.08);
    transition:transform .15s,box-shadow .15s;
  }
  .qr-item:hover img { transform:translateY(-2px); box-shadow:0 5px 16px rgba(27,31,36,.14); }
  .qr-item span { display:block; margin-top:7px; font-size:12px; color:var(--muted); }
  .reward-note { font-size:12.5px; color:var(--faint); line-height:1.7; }

  /* 点击放大 */
  .lightbox {
    position:fixed; inset:0; z-index:99; background:rgba(20,24,30,.78);
    display:none; align-items:center; justify-content:center; padding:24px;
    cursor:zoom-out;
  }
  .lightbox.on { display:flex; }
  .lightbox img { max-width:100%; max-height:100%; object-fit:contain;
                  border-radius:12px; box-shadow:0 12px 40px rgba(0,0,0,.4); }

  /* 桥接程序退出后铺在整页上的灰色遮罩：压暗底下的页面，明确告诉用户
     这不是说明页坏了。遮罩半透明，是为了让人还看得出原页面在下面。
     不加 animation / backdrop-filter：动画在截图与部分浏览器下会让整层
     停在 opacity 0（实测 computed 为 0），遮罩就成了看不见的透明层。 */
  .gone-mask {
    position:fixed; inset:0; z-index:120; background:rgba(96,102,112,.55);
    display:flex; align-items:center; justify-content:center; padding:24px;
  }
  .gone-box {
    max-width:430px; text-align:center; background:#fff;
    border:1px solid var(--line); border-radius:14px; padding:24px 30px 20px;
    box-shadow:0 16px 44px rgba(27,31,36,.28);
  }
  .gone-t { font-size:17px; font-weight:650; color:#1f2328; margin-bottom:9px; }
  .gone-p { font-size:13px; color:var(--muted); line-height:1.8; }
  .gone-b { margin-top:18px; padding:7px 20px; font-size:13px; }
  .gone-hint { margin-top:10px; font-size:12px; color:var(--faint); }

  /* ---- 版本日志 ---- */
  .changelog { max-width:760px; margin:0 auto; }
  .changelog > .lead { text-align:center; margin-bottom:22px; }
  .ver-block {
    background:#fff; border:1px solid var(--line); border-radius:13px;
    padding:16px 20px; margin-bottom:14px;
    box-shadow:0 1px 3px rgba(27,31,36,.04);
  }
  .ver-head { display:flex; align-items:center; gap:12px; margin-bottom:8px; }
  .ver-tag { font-size:14px; font-weight:650; color:#1f6feb;
             background:#eef4ff; border:1px solid #d6e4ff;
             border-radius:6px; padding:2px 10px; }
  .ver-date { font-size:12px; color:var(--faint); }
  .ver-block ul { margin:0; padding-left:20px; color:#38414a; }
  .ver-block li { margin:4px 0; font-size:13px; }
  .ver-block li strong { color:#1f2328; font-weight:650; }
  .ver-block li code {
    font-family:ui-monospace,Consolas,"Courier New",monospace; font-size:12px;
    background:#f2f4f7; border:1px solid #e6e9ee; border-radius:4px;
    padding:1px 5px; color:#38414a;
  }

  @media (max-width:900px){
    .stage { grid-template-columns:minmax(0,1fr) auto minmax(0,1fr); gap:14px; }
    .remote-frame { height:600px; }
    .card { padding:7px 9px; }
    .card .r1 { display:block; }
    .card .v { display:block; }
  }
</style>
</head>
<body>
<header class="topbar"><div class="topbar-inner">
  <h1>G10S 遥控器按键说明 <span class="ver">{{VERSION}}</span></h1>
  <p class="sub">同一批按键在不同模式下做不同的事 · 把鼠标移到卡片上可高亮对应按键</p>
  <nav>
    <button class="on" data-t="p1">模式切换</button>
    <button data-t="p2">对话模式</button>
    <button data-t="p3">观看模式</button>
    <button data-t="p3b">精准鼠标模式</button>
    <button data-t="p4" id="navPage1">自定义 1</button>
    <button data-t="p5" id="navPage2">自定义 2</button>
    <button data-t="p6">联系我</button>
    <button data-t="p7">版本日志</button>
  </nav>
</div></header>

<main>
  <section id="p1" class="on">
    <p class="lead">遥控器有<b>三种固定模式</b>（对话 / 观看 / 精准鼠标）和<b>两个自定义页</b>，同一批按键在不同模式下做不同的事。看托盘图标就知道当前在哪种模式。</p>
    <div class="modes">
      <div class="mode">
        <img src="{{ICON_DIALOG}}" alt="对话模式图标">
        <div><h3>对话模式</h3><p>用来跟 AI 对话、发消息</p></div>
      </div>
      <div class="mode">
        <img src="{{ICON_WATCH}}" alt="观看模式图标">
        <div><h3>观看模式</h3><p>用来浏览网页、看视频</p></div>
      </div>
      <div class="mode">
        <img src="{{ICON_PRECISE}}" alt="精准鼠标模式图标">
        <div><h3>精准鼠标模式</h3><p>躺着点小目标：方向键移光标，OK 左键</p></div>
      </div>
      <div class="mode">
        <img src="{{ICON_CUSTOM1}}" alt="自定义页 1 图标" id="modeIcon1">
        <div><h3 id="modeName1">自定义 1</h3><p>按键做什么由你指定，名字和图标都能换</p></div>
      </div>
      <div class="mode">
        <img src="{{ICON_CUSTOM2}}" alt="自定义页 2 图标" id="modeIcon2">
        <div><h3 id="modeName2">自定义 2</h3><p>另一套键位，和页面 1 互不相干</p></div>
      </div>
    </div>
    <div class="switch-how">
      <h3>怎么切换</h3>
      <ol>
        <li>按遥控器上那颗<b>静音键</b>（底部右侧，喇叭带斜杠的图标）</li>
        <li>或者<b>左键单击</b>任务栏右下角的小图标</li>
        <li>也可以右键图标 → 模式 → 选择</li>
      </ol>
      <div class="hint">切换模式不会改变音量。静音键的静音动作会被程序立刻撤销，但你可能会看到音量浮窗闪一下 —— 这是遥控器硬件层面的行为，软件无法完全避免。自定义页的「允许切换」开关只管静音键和托盘左键：关掉后这两种快捷方式会跳过那一页，右键菜单里也会置灰。</div>
    </div>
    <div class="info-card">
      <h3>关于语音输入</h3>
      <p>语音输入依赖<b>微信输入法</b>（或任意带语音输入功能的输入法）：</p>
      <ol>
        <li>按一下<b>麦克风键</b>即开始录音，映射成输入法要求的<b>按住说话</b>快捷键；再按一下结束</li>
        <li><b>大部分窗口</b>按下时会把光标<b>直接置入输入框</b>，松手后文字就落在框里</li>
        <li>少数应用（如微信）不提供控件信息，无法置入光标：照常录音，结果进剪贴板，按 <kbd>Ctrl+V</kbd> 贴上即可</li>
      </ol>
      <p style="margin-top:8px">没装语音输入法时，麦克风键不会有语音输入效果。</p>
    </div>
  </section>

  <section id="p2">
    <p class="lead">主要面向 <b>WorkBuddy</b> 的使用场景：说话提问、发送、打断、在多个对话之间切换。</p>
    <button type="button" class="mode-jump" data-mode="edit">切换至对话模式</button>
    <div class="stage" data-mode="dialog">
      <div class="side left">{{CARDS_DIALOG_LEFT}}</div>
      <div class="remote-frame">
        <img src="{{REMOTE}}" alt="遥控器">
        {{ANCHORS}}
      </div>
      <div class="side right">{{CARDS_DIALOG_RIGHT}}</div>
      <svg class="wires" aria-hidden="true"></svg>
    </div>
    <p class="foot">方向键只在编辑区生效；想看长回答请切到观看模式用滚轮滚动。</p>
  </section>

  <section id="p3">
    <p class="lead">主要面向 <b>Chrome 内核浏览器</b>（Chrome、Edge、Brave 等）：浏览网页、切换标签页、看视频。</p>
    <button type="button" class="mode-jump" data-mode="watch">切换至观看模式</button>
    <div class="stage" data-mode="watch">
      <div class="side left">{{CARDS_WATCH_LEFT}}</div>
      <div class="remote-frame">
        <img src="{{REMOTE}}" alt="遥控器">
        {{ANCHORS}}
      </div>
      <div class="side right">{{CARDS_WATCH_RIGHT}}</div>
      <svg class="wires" aria-hidden="true"></svg>
    </div>
    <p class="foot">观看模式只接管上/下（滚轮）、灯泡、PgUp/PgDn、返回键和静音键，其余全部交还系统。</p>
  </section>

  <section id="p3b">
    <p class="lead">躺着点小目标用：<b>方向键按住就移动光标</b>，轻点只挪几像素、按住会一路加速；OK 是鼠标左键，返回给中键，长按返回给右键。整套鼠标操作都在遥控器上，不必开飞鼠。</p>
    <button type="button" class="mode-jump" data-mode="precise">切换至精准鼠标模式</button>
    <div class="stage" data-mode="precise">
      <div class="side left">{{CARDS_PRECISE_LEFT}}</div>
      <div class="remote-frame">
        <img src="{{REMOTE}}" alt="遥控器">
        {{ANCHORS}}
      </div>
      <div class="side right">{{CARDS_PRECISE_RIGHT}}</div>
      <svg class="wires" aria-hidden="true"></svg>
    </div>
    <p class="foot">移动速度是固定的一档：起步约每秒扫过屏宽的 10%，按住 0.6 秒升到 100%。四颗方向键都能按住连发，两颗一起按走斜线。</p>
  </section>

  {{CUSTOM_SECTIONS}}

  <section id="p6">
    <div class="contact">
      <p class="lead intro">遇到问题、有建议，或者单纯想说句话，都欢迎联系我。</p>
      <div class="contact-list">
        <div class="contact-item">
          <span class="ci-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 7l9 6 9-6"/></svg></span>
          <div class="ci-body"><div class="ci-label">邮箱</div><div class="ci-value">2449663340@qq.com</div></div>
          <button class="ci-copy" data-copy="2449663340@qq.com">复制</button>
        </div>
        <div class="contact-item">
          <span class="ci-icon"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M21 11.5a8.4 8.4 0 0 1-9 8.4 9 9 0 0 1-4-.9L3 20l1-4.5A8.4 8.4 0 0 1 3 11.5 8.5 8.5 0 0 1 12 3a8.5 8.5 0 0 1 9 8.5z"/></svg></span>
          <div class="ci-body"><div class="ci-label">微信</div><div class="ci-value">ray2449663340</div></div>
          <button class="ci-copy" data-copy="ray2449663340">复制</button>
        </div>
        <div class="contact-item">
          <span class="ci-icon"><svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 2C6.48 2 2 6.58 2 12.25c0 4.53 2.87 8.37 6.84 9.73.5.1.68-.22.68-.49 0-.24-.01-1.05-.01-1.9-2.78.62-3.37-1.37-3.37-1.37-.45-1.18-1.11-1.49-1.11-1.49-.91-.64.07-.63.07-.63 1 .07 1.53 1.06 1.53 1.06.89 1.56 2.34 1.11 2.91.85.09-.66.35-1.11.63-1.37-2.22-.26-4.56-1.14-4.56-5.06 0-1.12.39-2.03 1.03-2.75-.1-.26-.45-1.3.1-2.71 0 0 .84-.28 2.75 1.05A9.4 9.4 0 0 1 12 6.99c.85 0 1.71.12 2.51.34 1.91-1.33 2.75-1.05 2.75-1.05.55 1.41.2 2.45.1 2.71.64.72 1.03 1.63 1.03 2.75 0 3.93-2.34 4.8-4.57 5.05.36.32.68.94.68 1.9 0 1.37-.01 2.47-.01 2.81 0 .27.18.59.69.49A10.26 10.26 0 0 0 22 12.25C22 6.58 17.52 2 12 2z"/></svg></span>
          <div class="ci-body"><div class="ci-label">GitHub（开源地址）</div><div class="ci-value"><a href="https://github.com/rfHu/g10s-remote" target="_blank" rel="noopener">github.com/rfHu/g10s-remote</a></div></div>
          <a class="ci-link" href="https://github.com/rfHu/g10s-remote" target="_blank" rel="noopener">访问 ↗</a>
        </div>
      </div>

      <div class="reward">
        <h3>制作不易，欢迎打赏一碗大白饭</h3>
        <p>如果这支遥控器帮到了你，一点心意就是继续维护的动力。</p>
        <div class="reward-main">
          <div class="reward-whale"><img src="{{WHALE}}" alt="鲸鱼娘"></div>
          <div class="qr-item"><img class="zoomable" src="{{QR_WECHAT}}" alt="微信收款码"><span>微信</span></div>
          <div class="qr-item"><img class="zoomable" src="{{QR_ALIPAY}}" alt="支付宝收款码"><span>支付宝</span></div>
          <div class="reward-note">扫码即可打赏<br>金额随意，心意领了</div>
        </div>
      </div>
    </div>
  </section>

  <section id="p7">
    <div class="changelog">
      <p class="lead">按版本倒序记录每次更新，完整历史见仓库的 CHANGELOG.md。</p>
      {{CHANGELOG}}
    </div>
  </section>
</main>

<div class="lightbox" id="lightbox"><img id="lightboxImg" alt="放大"></div>

<script>
window.G10S_TOKEN = "{{SESSION_TOKEN}}";
window.G10S_SOURCES = {{CUSTOM_SOURCES}};
window.G10S_CUSTOM_LAYOUT = {{CUSTOM_LAYOUT}};
window.G10S_DEFAULTS = {{CUSTOM_DEFAULTS}};
window.G10S_READONLY = {{CUSTOM_READONLY}};
window.G10S_PAGE_COUNT = {{PAGE_COUNT}};
window.G10S_PLATFORM = "{{PLATFORM}}";
window.G10S_DEFAULT_ICONS = [{{ICON_CUSTOM1_JS}}, {{ICON_CUSTOM2_JS}}];
</script>
<script>
(function () {
  var f = function (n) { return Math.round(n * 10) / 10; };

  // 卡片按锚点 y 定位；若相邻两张挨得太近（或超出画布），沿纵向推开 / 回收。
  function layout(side) {
    // 按遥控器上的纵向位置排序后再排布，保证卡片顺着按键从上到下走，
    // 后追加的「不可改」卡片不会插到队尾导致连线往回绕。
    var cards = [].slice.call(side.querySelectorAll('.card')).sort(function (a, b) {
      return parseFloat(a.dataset.pos || 0) - parseFloat(b.dataset.pos || 0);
    });
    var prevBottom = -Infinity, gap = parseFloat(side.dataset.gap || 9);
    for (var i = 0; i < cards.length; i++) {
      var c = cards[i];
      var y = parseFloat(c.dataset.pos) / 100 * side.clientHeight;
      var h = c.offsetHeight;
      if (y - h / 2 < prevBottom + gap) y = prevBottom + gap + h / 2;
      c.style.top = y + 'px';
      prevBottom = y + h / 2;
    }
    // 若最后一张溢出底部，整体上移；但不能把顶部卡片硬钳到同一高度造成重叠。
    var overflow = prevBottom - side.clientHeight;
    if (overflow > 0 && cards.length) {
      var firstTop = parseFloat(cards[0].style.top);
      var room = Math.max(0, firstTop - cards[0].offsetHeight / 2);
      var shift = Math.min(overflow, room);
      for (var j = 0; j < cards.length; j++) {
        cards[j].style.top = (parseFloat(cards[j].style.top) - shift) + 'px';
      }
    }
  }

  // 自定义页独有的排版：图片高度 = 卡片列的纵向跨度，顶边、底边都齐平。
  //
  // 不能像对话/观看页那样按「按键在图片上的百分比」定点 —— 卡片位置一旦跟着
  // 图片高度走，就会互相抬轿子：图片要装下 95% 的按键间距，就只能越长越高，
  // 最后撑成一大条（实测比两侧卡片宽一倍）。
  // 改成反过来：先算两列卡片「摞起来」的自然高度（卡高之和 + 最小间距），
  // 取高的那列为图片高度，再把每列多出来的空白按按键间距分到各道缝里。
  //
  // 还有个环：图片一变窄，两侧卡片就变宽、内容少折行、卡片变矮，图片又能再小一点。
  // 所以要迭代几次让高度稳定，否则按旧宽度量出来的高度会让卡片溢出图片。
  function customColumns(stage) {
    return [].slice.call(stage.querySelectorAll('.side')).map(function (side) {
      var cards = [].slice.call(side.querySelectorAll('.card')).sort(function (a, b) {
        return parseFloat(a.dataset.pos || 0) - parseFloat(b.dataset.pos || 0);
      });
      var sum = 0;
      cards.forEach(function (c) { sum += c.offsetHeight; });
      var gap = parseFloat(side.dataset.gap || 9);
      return {cards: cards, gap: gap,
              need: sum + Math.max(0, cards.length - 1) * gap};
    });
  }
  function placeColumn(col, h) {
    var cards = col.cards, n = cards.length;
    if (!n) return;
    var sum = 0;
    cards.forEach(function (c) { sum += c.offsetHeight; });
    var free = Math.max(0, h - sum - (n - 1) * col.gap);
    // 空白按相邻卡片的按键间距分摊，保留一点遥控器上的疏密感
    var weights = [], total = 0;
    for (var i = 1; i < n; i++) {
      var d = parseFloat(cards[i].dataset.pos || 0) -
              parseFloat(cards[i - 1].dataset.pos || 0);
      d = d > 0 ? d : 1;
      weights.push(d);
      total += d;
    }
    var y = 0;
    for (var k = 0; k < n; k++) {
      var ch = cards[k].offsetHeight;
      cards[k].style.top = (y + ch / 2) + 'px';   // .card 有 translateY(-50%)，top 是中心
      y += ch + col.gap;
      if (k < weights.length && total > 0) y += free * weights[k] / total;
    }
  }
  function layoutCustom(stage) {
    var frame = stage.querySelector('.remote-frame');
    var cols = customColumns(stage);
    var need = 0;
    cols.forEach(function (col) { need = Math.max(need, col.need); });
    if (!need) return;                        // 没有卡片时保持默认高度
    var h = 0;
    for (var it = 0; it < 6; it++) {
      var next = Math.round(Math.max(need, 720));   // 不低于其他模式页的图片高度
      if (next === h) break;                  // 按当前宽度算出的高度已经稳定
      h = next;
      frame.style.height = h + 'px';
      cols = customColumns(stage);            // 宽度变了，卡片高度可能跟着变
      need = 0;
      cols.forEach(function (col) { need = Math.max(need, col.need); });
    }
    h = Math.round(Math.max(need || h, 720));
    // 窗口窄的时候卡片被压得很高，图片跟着长就会吃掉半屏宽：给它封顶，
    // 高出来的部分交给 stage 自己撑开，卡片不至于压到下面的内容上。
    var capH = Math.round(stage.clientWidth * 0.46 * 1164 / 379);
    if (capH > 720 && h > capH) h = capH;
    frame.style.height = h + 'px';
    cols.forEach(function (col) { placeColumn(col, h); });
    var top = frame.getBoundingClientRect().top, bottom = 0;
    stage.querySelectorAll('.side .card').forEach(function (c) {
      bottom = Math.max(bottom, c.getBoundingClientRect().bottom - top);
    });
    stage.style.minHeight = Math.max(h, Math.round(bottom)) + 'px';
  }

  // 按 DOM 实际像素坐标画连线：viewBox = 真实尺寸，线宽不再被拉伸变形。
  function draw(stage) {
    var sr = stage.getBoundingClientRect();
    if (!sr.width || !sr.height) return;
    var svg = stage.querySelector('.wires');
    svg.setAttribute('viewBox', '0 0 ' + f(sr.width) + ' ' + f(sr.height));
    var out = '';
    stage.querySelectorAll('.card').forEach(function (card) {
      if (card.dataset.nowire === '1') return;
      var key = card.dataset.key;
      var anchor = stage.querySelector('.anchor[data-key="' + key + '"]');
      if (!anchor) return;
      var cr = card.getBoundingClientRect(), ar = anchor.getBoundingClientRect();
      var isLeft = card.parentNode.classList.contains('left');
      var sx = (isLeft ? cr.right : cr.left) - sr.left;
      var sy = cr.top + cr.height / 2 - sr.top;
      var ex = ar.left + ar.width / 2 - sr.left;
      var ey = ar.top + ar.height / 2 - sr.top;
      var dx = Math.max(18, Math.min(70, Math.abs(ex - sx) * .5));
      var c1x = isLeft ? sx + dx : sx - dx;
      var c2x = isLeft ? ex - dx : ex + dx;
      var kind = card.dataset.kind === 'off' ? ' off' : '';
      out += '<path class="wire' + kind + '" data-key="' + key + '" d="M' + f(sx) + ',' + f(sy) +
             ' C' + f(c1x) + ',' + f(sy) + ' ' + f(c2x) + ',' + f(ey) +
             ' ' + f(ex) + ',' + f(ey) + '"/>';
      out += '<circle class="dot' + kind + '" data-key="' + key + '" cx="' + f(sx) +
             '" cy="' + f(sy) + '" r="2.7"/>';
    });
    svg.innerHTML = out;

    // hover 联动：卡片 ↔ 连线 ↔ 遥控器上的按键光圈
    stage.querySelectorAll('.card').forEach(function (card) {
      if (card.dataset.nowire === '1') return;
      var key = card.dataset.key;
      function set(on) {
        stage.querySelectorAll('[data-key="' + key + '"]').forEach(function (el) {
          el.classList.toggle('hot', on);
          el.classList.toggle('show', on);
        });
      }
      card.addEventListener('mouseenter', function () { set(true); });
      card.addEventListener('mouseleave', function () { set(false); });
    });
  }

  // 自定义页：遥控器图的高度必须与左右两列卡片的上下边界齐平。
  // 卡片的纵向位置是按图片高度的百分比（按键在遥控器上的位置）算的，图片高度一变
  // 卡片位置也跟着变，二者互相牵制 —— 所以从「刚够摞下所有卡片」的高度起步迭代，
  // 收敛后高度 = 最高一张卡的顶边到最低一张卡的底边。
  // 不要先撑到 1600px 再往回收：那样卡片会被摊满整块高画布，图片跟着长成一大条。
  function refresh() {
    document.querySelectorAll('section.on .stage').forEach(function (stage) {
      // 两个自定义页的 data-mode 是 custom1/custom2，不能用 === 'custom' 判断
      if (/^custom[0-9]$/.test(stage.dataset.mode || '')) {
        layoutCustom(stage);        // 图片高度由卡片列决定，上下边界一次对齐
      } else {
        stage.querySelectorAll('.side').forEach(layout);
      }
      draw(stage);
    });
  }

  function activate(id) {
    document.querySelectorAll('nav button').forEach(function (x) {
      x.classList.toggle('on', x.dataset.t === id);
    });
    document.querySelectorAll('section').forEach(function (x) {
      x.classList.toggle('on', x.id === id);
    });
    requestAnimationFrame(refresh);
  }
  document.querySelectorAll('nav button').forEach(function (b) {
    b.addEventListener('click', function () { activate(b.dataset.t); });
  });
  // 深链接：#p4 直接落在自定义按键页（刷新后仍停在原页签，也方便截图核对排版）
  function fromHash() {
    var id = (location.hash || '').slice(1);
    if (id && document.getElementById(id)) activate(id);
  }
  window.addEventListener('hashchange', fromHash);
  fromHash();

  // 联系页：点「复制」写入剪贴板（兼容非安全上下文的 file:// 打开方式）
  document.querySelectorAll('.ci-copy').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var text = btn.dataset.copy;
      function done() {
        btn.textContent = '已复制'; btn.classList.add('ok');
        setTimeout(function () { btn.textContent = '复制'; btn.classList.remove('ok'); }, 1600);
      }
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done, function () { fallback() });
      } else { fallback(); }
      function fallback() {
        var ta = document.createElement('textarea');
        ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
        document.body.appendChild(ta); ta.select();
        try { document.execCommand('copy'); done(); } catch (e) {}
        document.body.removeChild(ta);
      }
    });
  });

  // 收款码点击放大
  var lb = document.getElementById('lightbox');
  var lbImg = document.getElementById('lightboxImg');
  document.querySelectorAll('.zoomable').forEach(function (img) {
    img.addEventListener('click', function () {
      lbImg.src = img.src; lb.classList.add('on');
    });
  });
  lb.addEventListener('click', function () { lb.classList.remove('on'); });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') lb.classList.remove('on');
  });

  // 自定义按键页：所有改键数据都来自本机服务，静态 file:// 打开时给出提示。
  function api(path, method, body) {
    var opt = { method: method || 'GET',
                headers: { 'X-G10S-Token': window.G10S_TOKEN || '' } };
    if (body) {
      opt.headers['Content-Type'] = 'application/json';
      opt.body = JSON.stringify(body);
    }
    return fetch(path, opt).then(function (r) {
      // 服务端把拒绝原因写在 error 里（比如「已经有同名页面」），
      // 只报 HTTP 400 用户不知道该改什么。
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error((j && j.error) || ('HTTP ' + r.status));
        return j;
      });
    });
  }
  function modeLabel(mode) {
    if (mode === 'edit') return '对话模式';
    if (mode === 'watch') return '观看模式';
    if (mode === 'precise') return '精准鼠标模式';
    var m = /^custom([0-9])$/.exec(mode);
    return m ? pageNames[Number(m[1]) - 1] : mode;
  }
  function pageEnabled(i) {
    var p = (fullCfg && fullCfg.pages && fullCfg.pages[i]) || {};
    return !!p.enabled;
  }
  function refreshModeButtons() {
    var btns = document.querySelectorAll('.mode-jump');
    if (!customReady) {
      btns.forEach(function (b) {
        b.disabled = true; b.textContent = '请从程序打开说明页';
      });
      return;
    }
    api('/api/mode').then(function (r) {
      btns.forEach(function (b) {
        var mode = b.dataset.mode;
        var pg = /^custom([0-9])$/.exec(mode);
        var disabled = !!pg && !pageEnabled(Number(pg[1]) - 1);
        var active = r.mode === mode;
        b.disabled = disabled;
        b.classList.toggle('on', active);
        b.textContent = active ? '当前模式' :
                        (disabled ? '请先开启本页切换' : '切换至' + modeLabel(mode));
      });
    }).catch(function () {
      btns.forEach(function (b) { b.disabled = true; b.textContent = '读取模式失败'; });
    });
  }
  function initModeButtons() {
    document.querySelectorAll('.mode-jump').forEach(function (b) {
      b.addEventListener('click', function () {
        api('/api/mode', 'POST', {mode: b.dataset.mode}).then(refreshModeButtons)
          .catch(function () { refreshModeButtons(); });
      });
    });
    if (customReady) {
      api('/api/config').then(function (r) {
        fullCfg = r.config;
        refreshModeButtons();
      }).catch(refreshModeButtons);
    } else {
      refreshModeButtons();
    }
  }

  function cstatus(i, msg, bad) {
    var el = document.getElementById('status' + (i + 1));
    if (!el) return;
    el.textContent = msg || '';
    el.style.color = bad ? '#B42318' : '#7C3AED';
  }
  // 状态条后面挂一个可点的动作（目前只有导入后的「撤销」）。
  // 任何其它编辑都会走 cstatus()，把整条替换掉，撤销入口自然消失 ——
  // 这样撤销不会把导入之后的编辑一起回退。
  function cstatusLink(i, msg, linkText, onLink) {
    var el = document.getElementById('status' + (i + 1));
    if (!el) return;
    el.textContent = '';
    el.style.color = '#7C3AED';
    if (msg) el.appendChild(document.createTextNode(msg + ' '));
    var sep = document.createElement('span');
    sep.className = 'status-sep';
    sep.textContent = '·';
    el.appendChild(sep);
    var a = document.createElement('a');
    a.href = '#';
    a.className = 'status-link';
    a.textContent = linkText;
    a.addEventListener('click', function (e) {
      e.preventDefault();
      onLink();
    });
    el.appendChild(a);
  }
  var customReady = !!window.G10S_TOKEN &&
                    window.G10S_TOKEN.indexOf('{{') !== 0;

  // 页面级 unrecognized：本版本不认识的条目。它不是 bindings 的一部分 ——
  // autoSave 用 Object.assign 合并页面时原样带回，放进 bindings 会被整份覆盖掉。
  function futureOf(cfg, i) {
    var page = (cfg && cfg.pages && cfg.pages[i]) || {};
    var u = page.unrecognized || {};
    return {bindings: u.bindings || {}, actions: u.actions || {}, page: u.page || {}};
  }
  function sourceLabel(id) {
    var hit = (window.G10S_SOURCES || []).filter(function (s) { return s.id === id; })[0];
    return hit ? hit.label : id;
  }
  // 保存/导入后的统计尾巴：静默即损坏，保留了几条、丢了几条都要让用户看见数字。
  function reportTail(rep) {
    if (!rep) return '';
    var bits = [];
    if (rep.future) bits.push(rep.future + ' 条来自更新版本，不生效但已原样保留');
    if (rep.replaced) bits.push(rep.replaced + ' 条随该按键的编辑一并丢弃');
    if (rep.dropped) bits.push(rep.dropped + ' 条无法识别，已丢弃');
    return bits.length ? '（' + bits.join('；') + '）' : '';
  }
  // 页头那句常驻提示：认不出源键的条目在遥控器图上没有位置，只能这样交代。
  function renderFutureNote(i, cfg) {
    var el = document.getElementById('futureNote' + (i + 1));
    if (!el) return;
    var f = futureOf(cfg, i);
    var ids = Object.keys(f.bindings);
    var cards = Object.keys(f.actions).length;
    var extra = Object.keys(f.page).length;
    var parts = [];
    if (ids.length) {
      parts.push('本页有 ' + ids.length + ' 条设置来自更新版本的 G10S-Remote（' +
                 ids.map(sourceLabel).join('、') + '），本版本不认识这几个按键，不会执行，' +
                 '已原样保留，导出时会一起带走。');
    }
    if (cards) parts.push('另有 ' + cards + ' 个按键上的设置本版本不生效，卡片已标为虚线。');
    if (extra) parts.push('还有 ' + extra + ' 项高级设置本版本不支持，已原样保留。');
    el.textContent = parts.join('');
    el.hidden = !parts.length;
  }

  // 说明页唯一性 + 退出联动：每 1.5 秒向本机服务报一次到；连续两次收不到回应
  // 就认定桥接程序已退出，铺一层灰色遮罩盖住整页，由用户自己关。
  // 不要在这里自动 window.close()：标签没有历史记录时脚本能关成功（实测本页
  // 被直接带走），用户会以为程序崩了。只在用户点按钮时才尝试关闭。
  var ALIVE_INTERVAL = 1500;
  if (customReady) {
    var aliveFail = 0, goneLayer = null;
    var showGone = function () {
      if (goneLayer) return;
      // 铺遮罩前先回到顶部并锁住滚动：fixed 层在页面已滚动时会被画偏
      // （实测滚动 158px 时，遮罩顶边出现在视口 130px 处，卡片直接落到屏幕外），
      // 而这个页面此刻已经断开，回到顶部只是把提示摆正，不影响任何操作。
      try { window.scrollTo(0, 0); } catch (e) {}
      try { document.documentElement.style.overflow = 'hidden'; } catch (e) {}
      goneLayer = document.createElement('div');
      goneLayer.className = 'gone-mask';
      goneLayer.innerHTML =
        '<div class="gone-box"><div class="gone-t">桥接程序已退出</div>' +
        '<div class="gone-p">这不是说明页出错，只是后台的桥接程序已经停止运行。' +
        '这个标签页可以自己关掉；程序重新打开后，这一页会自动恢复。</div>' +
        '<button type="button" class="gone-b">关闭此页</button>' +
        '<div class="gone-hint">也可以按 Ctrl+W 关闭</div></div>';
      document.body.appendChild(goneLayer);
      goneLayer.querySelector('.gone-b').addEventListener('click', function () {
        try { window.close(); } catch (e) {}
        // 有些标签浏览器不让脚本关（history 不止一条），给一句明确指引。
        setTimeout(function () {
          var hint = goneLayer && goneLayer.querySelector('.gone-hint');
          if (hint) hint.textContent = '当前浏览器不允许脚本关闭这个标签，请按 Ctrl+W';
        }, 500);
      });
    };
    var pingAlive = function () {
      fetch('/api/alive?t=' + encodeURIComponent(window.G10S_TOKEN),
            {cache: 'no-store'})
        .then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          aliveFail = 0;
          if (goneLayer) location.reload();   // 程序又起来了
        })
        .catch(function () {
          if (++aliveFail >= 2) showGone();
        });
    };
    pingAlive();
    setInterval(pingAlive, ALIVE_INTERVAL);
    window.addEventListener('pagehide', function () {
      navigator.sendBeacon('/api/bye?t=' + encodeURIComponent(window.G10S_TOKEN));
    });
  }
  // ---------- 两个自定义页 ----------
  // 两页共用同一套渲染逻辑，靠下标区分 DOM 与配置；除下标外没有任何「页 1 特例」。
  var PAGE_COUNT = 2;
  var DEFAULT_ICONS = window.G10S_DEFAULT_ICONS || ['', ''];
  var pageEls = [];              // 每页的 DOM 引用
  var pageNames = ['自定义 1', '自定义 2'];
  var fullCfg = null;            // 最近一次的完整配置：两页存在同一份文件里，提交时不能丢另一页
  var cpoll = null;
  var capturePage = -1;          // 正在等按键的是哪一页

  function pageNo(i) { return i + 1; }

  function buildPageEls() {
    for (var i = 0; i < PAGE_COUNT; i++) {
      var n = pageNo(i);
      pageEls.push({
        left: document.getElementById('custom' + n + 'Left'),
        right: document.getElementById('custom' + n + 'Right'),
        toggle: document.getElementById('enabled' + n),
        status: document.getElementById('status' + n),
        nameBtn: document.getElementById('pageName' + n),
        nameErr: document.getElementById('pageNameErr' + n),
        icon: document.getElementById('pageIcon' + n),
        iconUp: document.getElementById('pageIconUp' + n),
        iconReset: document.getElementById('pageIconReset' + n),
        iconFile: document.getElementById('pageIconFile' + n),
        reset: document.getElementById('resetPage' + n),
        schemeExp: document.getElementById('exportScheme' + n),
        schemeImp: document.getElementById('importScheme' + n),
        schemeFile: document.getElementById('schemeFile' + n),
        copySel: document.getElementById('copySrc' + n),
        copyBtn: document.getElementById('copyPage' + n),
        jump: document.querySelector('.mode-jump[data-mode="custom' + n + '"]')
      });
    }
  }

  function customCardEls(i) {
    var els = pageEls[i];
    return [].slice.call(els.left.querySelectorAll('.custom-card'))
      .concat([].slice.call(els.right.querySelectorAll('.custom-card')));
  }

  var VOICE_TIP = '语音输入：按一次开始录音（自动把光标置入输入框），再按一次结束。' +
                  '中间按遥控器上任何其他键都会收尾。快捷键默认 Ctrl+Win，' +
                  '换了输入法就改成那个输入法自己的语音快捷键。';

  function makeCards(i, cfg) {
    var els = pageEls[i];
    [els.left, els.right].forEach(function (side) { side.innerHTML = ''; });
    var page = (cfg.pages && cfg.pages[i]) || {};
    var bindings = page.bindings || {};
    var future = futureOf(cfg, i);
    var seenKeys = {};
    (window.G10S_SOURCES || []).forEach(function (s) {
      var layout = (window.G10S_CUSTOM_LAYOUT || {})[s.id];
      if (!layout) return;
      var b = bindings[s.id] || {};
      var def = (window.G10S_DEFAULTS || {})[s.id] || ['未设置', ''];
      var acts = b.actions || (b.vk ? [{kind:'key', mods:b.mods || [], vk:b.vk}] : []);
      var keyAct = null, mouseAct = null, voiceAct = null;
      acts.forEach(function (a) {
        if (a.kind === 'key') keyAct = a;
        else if (a.kind === 'voice') voiceAct = a;
        else if (a.kind === 'wheel' || a.kind === 'button' || a.kind === 'mouse_move') {
          mouseAct = a;
        }
      });
      var combAct = keyAct || voiceAct;   // 捕获按钮上显示的那一个（语音也是它）
      var isVoice = !!voiceAct;
      // 这条绑定里带着本版本不认识的动作：标灰、在卡片里说清楚，但不禁用 ——
      // 用户想改就能改，改了这一条未知动作随之作废（保存结果会报条数）。
      var isFuture = !!future.actions[s.id];
      var card = document.createElement('div');
      card.className = 'card custom-card' + ((combAct || mouseAct) ? '' : ' default') +
                       (isFuture ? ' future' : '');
      card.dataset.id = s.id;
      card.dataset.key = layout.key;
      card.dataset.pos = layout.pos;
      card.dataset.kind = (combAct || mouseAct) ? 'on' : 'off';
      card.dataset.future = isFuture ? '1' : '';
      card.dataset.voice = isVoice ? '1' : '';
      card.dataset.mouseKind = mouseAct
        ? (mouseAct.kind === 'mouse_move' ? 'move' : mouseAct.kind) : '';
      card.dataset.delta = mouseAct && mouseAct.kind === 'wheel' ? mouseAct.delta : '';
      card.dataset.button = mouseAct && mouseAct.kind === 'button' ? mouseAct.button : '';
      card.dataset.dir = mouseAct && mouseAct.kind === 'mouse_move' ? mouseAct.direction : '';
      card.dataset.defaultLabel = def[0];
      card.dataset.defaultNote = def[1];
      // 同一物理按键有两张卡（短/长返回、上/下）时，只让第一张拉线，避免线叠在一起。
      if (seenKeys[layout.key] && !layout.forceWire) {
        card.dataset.nowire = '1';
      } else {
        seenKeys[layout.key] = true;
      }
      var r1 = document.createElement('div');
      r1.className = 'r1';
      var k = document.createElement('span');
      k.className = 'k'; k.textContent = s.label;
      var v = document.createElement('span');
      v.className = 'v'; v.textContent = combAct ? (combAct.label || combAct.vk) : def[0];
      r1.appendChild(k); r1.appendChild(v);
      card.appendChild(r1);
      var actions = document.createElement('div');
      actions.className = 'card-actions';
      var capRow = document.createElement('div');
      capRow.className = 'capture-row';
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'combo' + (combAct ? ' set' : '');
      btn.dataset.vk = combAct ? combAct.vk : '';
      btn.dataset.mods = JSON.stringify(combAct ? (combAct.mods || []) : []);
      btn.textContent = combAct ? (combAct.label || combAct.vk)
                                : (isFuture ? '本版本不生效' : '点击捕获快捷键');
      var mouseSel = document.createElement('select');
      mouseSel.className = 'mouse-sel' + ((mouseAct || isVoice) ? ' active' : '');
      mouseSel.setAttribute('aria-label', '动作类型');
      mouseSel.title = '动作类型：除了鼠标，还能选「语音输入」';
      mouseSel.innerHTML = '<option value="">不设置</option>' +
        '<optgroup label="语音">' +
        '<option value="voice">语音输入</option></optgroup>' +
        '<optgroup label="鼠标按键">' +
        '<option value="button:left">鼠标左键</option>' +
        '<option value="button:right">鼠标右键</option>' +
        '<option value="button:middle">鼠标中键</option></optgroup>' +
        '<optgroup label="滚轮操作">' +
        '<option value="wheel:120">滚轮向上</option>' +
        '<option value="wheel:-120">滚轮向下</option></optgroup>' +
        '<optgroup label="鼠标移动（按住持续）">' +
        '<option value="move:up">鼠标向上</option>' +
        '<option value="move:down">鼠标向下</option>' +
        '<option value="move:left">鼠标向左</option>' +
        '<option value="move:right">鼠标向右</option></optgroup>';
      if (isVoice) {
        mouseSel.value = 'voice';
      } else if (mouseAct && mouseAct.kind === 'wheel') {
        mouseSel.value = 'wheel:' + mouseAct.delta;
      } else if (mouseAct && mouseAct.kind === 'mouse_move') {
        mouseSel.value = 'move:' + mouseAct.direction;
      } else if (mouseAct) {
        mouseSel.value = 'button:' + mouseAct.button;
      }
      mouseSel.addEventListener('change', function () {
        var val = mouseSel.value;
        card.dataset.mouseKind = ''; card.dataset.delta = ''; card.dataset.button = '';
        card.dataset.dir = ''; card.dataset.voice = '';
        if (val === 'voice') {
          card.dataset.voice = '1';
          // 语音需要一个快捷键才有意义：没设过就默认 Ctrl+Win（以前的写死值）
          if (!btn.dataset.vk) {
            btn.dataset.vk = '91'; btn.dataset.mods = '[17]';
            btn.textContent = 'Ctrl+Win'; btn.classList.add('set');
            card.querySelector('.v').textContent = 'Ctrl+Win';
          }
        } else if (val.indexOf('wheel:') === 0) {
          card.dataset.mouseKind = 'wheel';
          card.dataset.delta = val.split(':')[1];
        } else if (val.indexOf('button:') === 0) {
          card.dataset.mouseKind = 'button';
          card.dataset.button = val.split(':')[1];
        } else if (val.indexOf('move:') === 0) {
          card.dataset.mouseKind = 'move';
          card.dataset.dir = val.split(':')[1];
          // 「按住持续移动」和「按一下敲快捷键」不能挂在同一个键上（按下去这一下
          // 到底算移动还是算敲它？）。捕获到的快捷键先摘掉，服务端也会照同一规则丢。
          if (btn.dataset.vk) {
            btn.dataset.vk = ''; btn.dataset.mods = '[]';
            btn.textContent = '点击捕获快捷键';
            btn.classList.remove('set');
            card.querySelector('.v').textContent = card.dataset.defaultLabel || '';
          }
        }
        mouseSel.classList.toggle('active', !!(card.dataset.mouseKind || card.dataset.voice));
        card.classList.toggle('default', !btn.dataset.vk && !card.dataset.mouseKind);
        card.dataset.kind = (btn.dataset.vk || card.dataset.mouseKind) ? 'on' : 'off';
        var ptrRow = card.querySelector('.ptr-row');
        if (ptrRow) ptrRow.hidden = card.dataset.mouseKind !== 'move';
        autoSave(i, card.dataset.mouseKind === 'move' ? '已改为鼠标移动，按住即持续移动'
                        : (card.dataset.voice ? '已改为语音输入' : '动作类型已自动保存'));
      });
      var del = document.createElement('button');
      del.type = 'button'; del.className = 'combo-del'; del.textContent = '×';
      del.title = '去掉这个按键的映射';
      del.setAttribute('aria-label', '去掉这个按键的映射');
      del.addEventListener('click', function () {
        if (card.dataset.capturing === '1') {
          api('/api/capture/cancel', 'POST').then(function () {
            endCaptureUI(card, true);
            cstatus(i, '已取消捕获');
          }).catch(function (e) { cstatus(i, '取消捕获失败：' + e.message, true); });
        } else {
          clearMapping(i, card);
        }
      });
      capRow.appendChild(btn); capRow.appendChild(mouseSel); capRow.appendChild(del);
      var note = document.createElement('input');
      note.className = 'note'; note.type = 'text'; note.maxLength = 80;
      note.placeholder = def[1]; note.value = b.note || '';
      var noteTimer = null;
      note.addEventListener('input', function () {
        clearTimeout(noteTimer);
        noteTimer = setTimeout(function () { autoSave(i, '备注已自动保存'); }, 400);
      });
      // 手感参数：只出现在「鼠标移动」的卡片上，整页共用一份（改一张，其余同步）。
      // 正式版没有这一行 —— 速度写死在程序里，用户选到的就是调好的那一档。
      var ptrRow = document.createElement('div');
      ptrRow.className = 'ptr-row';
      ptrRow.hidden = card.dataset.mouseKind !== 'move';
      var ptr = pointerOf(i);
      // 两行：卡片只有两百多像素宽，一行塞不下单位名
      ptrRow.innerHTML =
        '<div class="ptr-k">速度（屏宽%/秒）</div>' +
        '<div class="ptr-inline">' +
        '<label>初始 <input type="number" class="ptr-in" data-k="speed" ' +
        'min="1" max="200" step="1"></label>' +
        '<span class="ptr-arrow">→</span>' +
        '<label>最终 <input type="number" class="ptr-in" data-k="speed_max" ' +
        'min="1" max="200" step="1"></label>' +
        '</div>';
      ptrRow.querySelector('[data-k="speed"]').value = ptr.speed;
      ptrRow.querySelector('[data-k="speed_max"]').value = ptr.speed_max;
      ptrRow.querySelectorAll('.ptr-in').forEach(function (inp) {
        inp.addEventListener('change', function () {
          var v = parseInt(inp.value, 10);
          if (!v || v < 1) v = 1;
          if (v > 200) v = 200;
          inp.value = v;
          savePointer(i, inp.dataset.k, v);
        });
      });
      actions.appendChild(capRow); actions.appendChild(note); actions.appendChild(ptrRow);
      card.appendChild(actions);
      if (isFuture) {
        var fnote = document.createElement('div');
        fnote.className = 'future-note';
        fnote.textContent = '这一条里有更新版本的设置，本版本不生效；' +
                            '重新设置这个按键会把它们丢掉。';
        card.appendChild(fnote);
      }
      btn.addEventListener('click', function () { startCapture(i, s.id, btn, card); });
      btn.title = isVoice ? VOICE_TIP : '点击后按键盘上的快捷键';
      (layout.side === 'right' ? els.right : els.left).appendChild(card);
    });
    (window.G10S_READONLY || []).forEach(function (r) {
      var card = document.createElement('div');
      card.className = 'card custom-card readonly default';
      card.dataset.key = r.key;
      card.dataset.pos = r.pos;
      card.dataset.kind = 'off';
      var r1 = document.createElement('div');
      r1.className = 'r1';
      var k = document.createElement('span');
      k.className = 'k'; k.textContent = r.label;
      var v = document.createElement('span');
      v.className = 'v'; v.textContent = r.default;
      r1.appendChild(k); r1.appendChild(v);
      card.appendChild(r1);
      var d = document.createElement('div');
      d.className = 'd'; d.textContent = r.note;
      card.appendChild(d);
      (r.side === 'right' ? els.right : els.left).appendChild(card);
    });
    requestAnimationFrame(refresh);
  }

  // 鼠标移动的手感参数：整页一份，缺省用服务端同一套默认值（10 → 40，屏宽%/秒）。
  function pointerOf(i) {
    var p = ((fullCfg && fullCfg.pages && fullCfg.pages[i]) || {}).pointer || {};
    return { speed: p.speed || 10, speed_max: p.speed_max || 40 };
  }

  function savePointer(i, key, val) {
    if (!fullCfg || !fullCfg.pages || !fullCfg.pages[i]) return;
    var p = pointerOf(i);
    p[key] = val;
    if (p.speed_max < p.speed) p.speed_max = p.speed;
    fullCfg.pages[i].pointer = p;
    // 同一页的移动卡片共用这一份值：别的卡片上的框立刻跟着变，免得看到两套数字
    customCardEls(i).forEach(function (c) {
      if (c.dataset.mouseKind !== 'move') return;
      var s = c.querySelector('[data-k="speed"]');
      var m = c.querySelector('[data-k="speed_max"]');
      if (s) s.value = p.speed;
      if (m) m.value = p.speed_max;
    });
    autoSave(i, '鼠标移动速度已保存');
  }

  // 从某一页的 DOM 收集绑定。只返回这一页，另一个页面的数据在合并时保留。
  function pageConfig(i) {
    var bindings = {};
    customCardEls(i).forEach(function (card) {
      var btn = card.querySelector('.combo');
      if (!btn) return;
      var acts = [];
      var isVoice = card.dataset.voice === '1';
      if (btn.dataset.vk) {
        acts.push({kind: isVoice ? 'voice' : 'key',
                   mods:JSON.parse(btn.dataset.mods || '[]'),
                   vk:parseInt(btn.dataset.vk, 10)});
      }
      if (!isVoice && card.dataset.mouseKind === 'wheel' && card.dataset.delta) {
        acts.push({kind:'wheel', mods:JSON.parse(btn.dataset.mods || '[]'),
                   delta:parseInt(card.dataset.delta, 10)});
      } else if (!isVoice && card.dataset.mouseKind === 'button' && card.dataset.button) {
        acts.push({kind:'button', mods:JSON.parse(btn.dataset.mods || '[]'),
                   button:card.dataset.button});
      } else if (!isVoice && card.dataset.mouseKind === 'move' && card.dataset.dir) {
        acts.push({kind:'mouse_move', direction:card.dataset.dir});
      }
      if (!acts.length) return;
      bindings[card.dataset.id] = {
        actions: acts,
        note: card.querySelector('.note').value
      };
    });
    return { enabled: pageEls[i].toggle.checked, bindings: bindings };
  }

  // 保存某一页：把这一页的值合并进最近一次的完整配置再整体提交。
  // 不能只提交一页 —— 服务端是按整份文件覆盖的，另一页会被清空。
  function autoSave(i, msg) {
    if (!customReady) return;
    var base = fullCfg ? JSON.parse(JSON.stringify(fullCfg)) : { schema: 2, pages: [] };
    if (!Array.isArray(base.pages)) base.pages = [];
    while (base.pages.length < PAGE_COUNT) base.pages.push({});
    var mine = pageConfig(i);
    base.pages[i] = Object.assign({}, base.pages[i],
                                  { enabled: mine.enabled, bindings: mine.bindings });
    base.schema = 2;
    api('/api/config', 'POST', { config: base }).then(function (r) {
      fullCfg = r.config;
      cstatus(i, (msg || '已自动保存') + reportTail(r.report));
      refreshModeButtons();
      renderFutureNote(i, r.config);
    }).catch(function (e) { cstatus(i, '自动保存失败：' + e.message, true); });
  }

  function clearMapping(i, card) {
    var btn = card.querySelector('.combo');
    if (!btn) return;
    btn.dataset.vk = '';
    btn.dataset.mods = '[]';
    btn.textContent = '点击捕获快捷键';
    btn.classList.remove('set');
    card.dataset.voice = '';
    card.dataset.mouseKind = ''; card.dataset.delta = ''; card.dataset.button = '';
    card.dataset.dir = '';
    var sel = card.querySelector('.mouse-sel');
    if (sel) { sel.value = ''; sel.classList.remove('active'); }
    var ptrRow = card.querySelector('.ptr-row');
    if (ptrRow) ptrRow.hidden = true;
    card.classList.add('default');
    card.dataset.kind = 'off';
    card.querySelector('.v').textContent = card.dataset.defaultLabel || '';
    card.querySelector('.note').value = '';
    card.querySelector('.note').placeholder = card.dataset.defaultNote || '';
    autoSave(i, '已去掉该按键的映射');
  }
  function endCaptureUI(card, restoreLabel) {
    if (cpoll) { clearInterval(cpoll); cpoll = null; }
    capturePage = -1;
    card.classList.remove('capturing');
    delete card.dataset.capturing;
    var btn = card.querySelector('.combo');
    var del = card.querySelector('.combo-del');
    if (del) del.title = '去掉这个按键的映射';
    if (btn) {
      if (restoreLabel && btn.dataset.prevLabel !== undefined) {
        btn.textContent = btn.dataset.prevLabel || '点击捕获快捷键';
      }
      delete btn.dataset.prevLabel;
    }
  }
  function startCapture(i, id, btn, card) {
    if (cpoll) { cstatus(i, '已有一次捕获在进行中，请先完成或取消'); return; }
    card.dataset.capturing = '1';
    capturePage = i;
    btn.dataset.prevLabel = btn.textContent;
    card.querySelector('.combo-del').title = '取消捕获';
    cstatus(i, '请按下快捷键…（Esc 可捕获，点右侧 × 取消，10 秒超时）');
    card.classList.add('capturing');
    api('/api/capture/start', 'POST', { source: id, page: pageNo(i) }).then(function () {
      cpoll = setInterval(function () {
        api('/api/capture/result').then(function (r) {
          var res = r.result;
          if (res.state === 'waiting') return;
          // 结果带页码：把页面 1 的捕获写进页面 2 是这里唯一可能串页的地方
          var mine = (res.page === undefined || res.page === capturePage);
          endCaptureUI(card, res.state !== 'done');
          if (res.state === 'done' && mine) {
            btn.dataset.vk = res.combo.vk;
            btn.dataset.mods = JSON.stringify(res.combo.mods);
            btn.textContent = res.combo.label;
            btn.classList.add('set');
            card.classList.remove('default');
            card.dataset.kind = 'on';
            card.querySelector('.v').textContent = res.combo.label;
            // 捕获到快捷键 = 这颗键改成「敲一下」，与「按住持续移动」冲突：
            // 先把移动摘掉，否则保存时服务端也会按同一规则把它丢掉。
            if (card.dataset.mouseKind === 'move') {
              card.dataset.mouseKind = ''; card.dataset.dir = '';
              var ms = card.querySelector('.mouse-sel');
              if (ms) { ms.value = ''; ms.classList.remove('active'); }
              var pr = card.querySelector('.ptr-row');
              if (pr) pr.hidden = true;
            }
            cstatus(i, '已捕获 ' + res.combo.label + '，已自动保存');
            autoSave(i, '已捕获 ' + res.combo.label + '，已自动保存');
          } else if (res.state === 'timeout') {
            cstatus(i, '捕获超时，请重试', true);
          } else if (!mine) {
            cstatus(i, '这次按键属于另一页，已丢弃', true);
          } else {
            cstatus(i, '已取消');
          }
        }).catch(function (e) {
          endCaptureUI(card, true);
          cstatus(i, '通信失败：' + e.message, true);
        });
      }, 200);
    }).catch(function (e) {
      endCaptureUI(card, true);
      cstatus(i, '启动捕获失败：' + e.message, true);
    });
  }

  // 改名字：点击标题原地变输入框，回车或失焦保存，Esc 取消。
  function applyNames(cfg) {
    for (var i = 0; i < PAGE_COUNT; i++) {
      var page = (cfg.pages && cfg.pages[i]) || {};
      var name = page.name || ('自定义 ' + pageNo(i));
      pageNames[i] = name;
      var nav = document.getElementById('navPage' + pageNo(i));
      if (nav) nav.textContent = name;
      var title = pageEls[i].nameBtn.querySelector('.name-text');
      if (title) title.textContent = name;
      var modeName = document.getElementById('modeName' + pageNo(i));
      if (modeName) modeName.textContent = name;
    }
    // 来源下拉里那一项要用另一页现在的名字（页可改名）。放在第二个循环：
    // 两页名字都在上一轮循环里更新完，一次就能取到对的。
    for (var k = 0; k < PAGE_COUNT; k++) {
      if (!pageEls[k].copySel) continue;
      var opt = pageEls[k].copySel.querySelector('option[value="page"]');
      if (opt) opt.textContent = '另一页「' + pageNames[1 - k] + '」';
    }
    refreshModeButtons();
  }

  function startRename(i, keepErr, preset) {
    var btn = pageEls[i].nameBtn;
    if (btn.dataset.editing === '1') return;
    var err = pageEls[i].nameErr;
    if (!keepErr) err.textContent = '';   // 用户重新开始输入时才清掉上一次的红字
    btn.dataset.editing = '1';
    var old = btn.innerHTML;
    var inp = document.createElement('input');
    inp.className = 'name-input';
    inp.type = 'text';
    inp.maxLength = 8;
    inp.value = preset !== undefined ? preset : pageNames[i];
    btn.textContent = '';
    btn.appendChild(inp);
    inp.focus();
    inp.select();
    var settled = false;
    function finish(save) {
      if (settled) return;
      settled = true;
      btn.innerHTML = old;
      btn.dataset.editing = '';
      if (!save) return;
      var val = inp.value;
      api('/api/page/rename', 'POST', { page: pageNo(i), name: val }).then(function (r) {
        fullCfg = r.config;
        applyNames(fullCfg);
        err.textContent = '';
        cstatus(i, '名字已保存，菜单和浮动提示都已更新');
      }).catch(function (e) {
        err.textContent = e.message;
        cstatus(i, e.message, true);
        // 把输入框连同刚才敲的内容放回去，红字保留 —— 用户改一个字就能再提交
        setTimeout(function () { startRename(i, true, val); }, 0);
      });
    }
    inp.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); finish(true); }
      else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
    });
    inp.addEventListener('blur', function () { finish(true); });
  }

  function refreshIconThumb(i) {
    var page = (fullCfg && fullCfg.pages && fullCfg.pages[i]) || {};
    var img = pageEls[i].icon;
    if (page.icon) {
      img.src = '/api/icon?page=' + pageNo(i) +
                '&t=' + encodeURIComponent(window.G10S_TOKEN) + '&v=' + Date.now();
      img.classList.remove('is-default');
    } else {
      img.src = DEFAULT_ICONS[i];
      img.classList.add('is-default');
    }
    var modeIcon = document.getElementById('modeIcon' + pageNo(i));
    if (modeIcon && img.src) modeIcon.src = img.src;
  }

  function initPageIcon(i) {
    var els = pageEls[i];
    els.iconUp.addEventListener('click', function () { els.iconFile.click(); });
    els.iconFile.addEventListener('change', function () {
      var f = els.iconFile.files && els.iconFile.files[0];
      els.iconFile.value = '';
      if (!f) return;
      if (f.size > 2 * 1024 * 1024) {
        cstatus(i, '图片不能超过 2 MB', true);
        return;
      }
      f.arrayBuffer().then(function (buf) {
        return fetch('/api/icon?page=' + pageNo(i), {
          method: 'POST',
          cache: 'no-store',
          headers: { 'X-G10S-Token': window.G10S_TOKEN || '',
                     'Content-Type': 'application/octet-stream' },
          body: buf
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (j) {
            if (!r.ok) throw new Error((j && j.error) || ('HTTP ' + r.status));
            return j;
          });
        });
      }).then(function (j) {
        fullCfg = j.config;
        refreshIconThumb(i);
        cstatus(i, '图标已更新，托盘图标立即生效');
      }).catch(function (e) {
        cstatus(i, '图标上传失败：' + e.message, true);
      });
    });
    els.iconReset.addEventListener('click', function () {
      api('/api/icon/reset', 'POST', { page: pageNo(i) }).then(function (j) {
        fullCfg = j.config;
        refreshIconThumb(i);
        cstatus(i, '已恢复默认图标');
      }).catch(function (e) {
        cstatus(i, '恢复默认失败：' + e.message, true);
      });
    });
  }

  // ---------------- 方案导出 / 导入 ----------------
  // 文件里不写页码：在哪一页点导入就进哪一页，所以两个自定义页的方案可以互换。
  function actSig(a) {
    return [a.kind, JSON.stringify(a.mods || []), a.vk || '', a.delta || '',
            a.button || ''].join('|');
  }
  function bindingSig(b) {
    return (b.actions || []).map(actSig).sort().join(' , ');
  }
  // 注意：模板是普通 Python 字符串，JS 里不能写反斜杠转义（会被 Python 先吃掉），
  // 所以控制字符过滤和换行都用 charCode 拼，别改成正则。
  var LF = String.fromCharCode(10);
  function cleanSchemeName(raw) {
    var s = String(raw == null ? '' : raw), out = '';
    for (var q = 0; q < s.length; q++) {
      var c = s.charCodeAt(q);
      if (c >= 32 && c !== 127) out += s.charAt(q);
    }
    return out.trim().slice(0, 8);
  }
  // 服务端撞名会自动加后缀；这里先算一遍，好在确认框里把「导入后会叫什么」说清楚
  function previewName(raw, i) {
    var name = cleanSchemeName(raw) || '导入的方案';
    var other = pageNames[1 - i] || '';
    if (name !== other) return name;
    for (var k = 2; k < 10; k++) {
      var cand = name.slice(0, 8 - String(k).length) + String(k);
      if (cand !== other) return cand;
    }
    return name;
  }

  function schemeConfirmText(i, doc) {
    var page = (fullCfg && fullCfg.pages && fullCfg.pages[i]) || {};
    var oldB = page.bindings || {};
    var newB = doc.bindings || {};
    var added = 0, changed = 0, same = 0, removed = 0;
    Object.keys(newB).forEach(function (k) {
      if (!oldB[k]) { added++; return; }
      if (bindingSig(oldB[k]) === bindingSig(newB[k])) same++; else changed++;
    });
    Object.keys(oldB).forEach(function (k) { if (!newB[k]) removed++; });
    var oldN = Object.keys(oldB).length, newN = Object.keys(newB).length;
    var rawName = cleanSchemeName(doc.name);
    var name = previewName(rawName, i);
    var lines = ['将用「' + name + '」覆盖「' + pageNames[i] + '」现有的 ' + oldN + ' 条设置。'];
    if (!newN) {
      lines.push('按键：将清空本页全部 ' + oldN + ' 条设置');
    } else {
      var bits = [];
      if (added) bits.push('新增 ' + added);
      if (changed) bits.push('修改 ' + changed);
      if (same) bits.push('不变 ' + same);
      if (removed) bits.push('清空 ' + removed);
      lines.push('按键：' + oldN + ' 条 → ' + newN + ' 条' +
                 (bits.length ? '（' + bits.join('、') + '）' : ''));
    }
    var hasIcon = !!(doc.icon && doc.icon.data);
    lines.push('图标：' + (hasIcon ? (page.icon ? '替换为方案内的图标' : '将设置为方案内的图标')
                                 : (page.icon ? '将恢复为默认图标' : '保持不变（仍是默认图标）')));
    if (name !== pageNames[i]) lines.push('页名：' + pageNames[i] + ' → ' + name);
    if (rawName && rawName === (pageNames[1 - i] || '')) {
      lines.push('⚠ 与「' + pageNames[1 - i] + '」重名，导入后自动改为「' + name + '」');
    }
    // 本版本不认识的条目：覆盖之前就说清楚，别等导入完才发现有几条是虚线的
    var KNOWN_KINDS = {key: 1, wheel: 1, button: 1, voice: 1};
    var futureActions = 0, futureSources = 0;
    Object.keys(newB).forEach(function (k) {
      if (!(window.G10S_SOURCES || []).some(function (s) { return s.id === k; })) {
        futureSources++;
        return;
      }
      var acts = (newB[k] && newB[k].actions) || [];
      acts.forEach(function (a) { if (!KNOWN_KINDS[a.kind || 'key']) futureActions++; });
    });
    if (futureActions || futureSources) {
      lines.push('⚠ 其中 ' + (futureActions + futureSources) +
                 ' 条来自更新版本，本版本不生效；会原样保留，导出时一起带走');
    }
    var plat = String(doc.platform || '');
    if (plat && plat !== (window.G10S_PLATFORM || 'windows')) {
      lines.push('⚠ 这份方案是在 ' + plat + ' 上导出的，按键码可能需要手动核对');
    }
    lines.push('');
    lines.push('原设置会备份到 config.bak.json，导入后还能点「撤销」还原。继续？');
    return lines.join(LF);
  }

  // 把服务端回来的配置铺到页面上：卡片、图标缩略图、页名、导航、连线一起刷新
  function applyConfigToPage(i, cfg) {
    fullCfg = cfg;
    var page = (cfg && cfg.pages && cfg.pages[i]) || {};
    pageEls[i].toggle.checked = !!page.enabled;
    makeCards(i, cfg);
    refreshIconThumb(i);
    applyNames(cfg);
    renderFutureNote(i, cfg);
    var sec = document.getElementById('p' + (i + 4));
    if (sec && sec.classList.contains('on')) refresh();   // 只有当前页可见时才排线
  }

  function cancelCaptureIfAny() {
    if (!cpoll) return;
    clearInterval(cpoll);
    cpoll = null;
    capturePage = -1;
    api('/api/capture/cancel', 'POST', {}).catch(function () {});
  }

  function doImport(i, file) {
    file.text().then(function (txt) {
      var doc = null;
      try { doc = JSON.parse(txt); } catch (e) { doc = null; }
      if (!doc || doc.format !== 'g10s-scheme') {
        throw new Error('这不是 G10S 方案文件，当前设置未改动');
      }
      if (Number(doc.format_version || 1) > 1) {
        throw new Error('这个方案来自更新的版本，请先升级程序');
      }
      if (!window.confirm(schemeConfirmText(i, doc))) {
        cstatus(i, '已取消，设置未改动');
        return null;
      }
      // 导入会重建卡片，正在捕获的那张卡会消失，先把捕获收掉
      cancelCaptureIfAny();
      return fetch('/api/scheme/import?page=' + pageNo(i), {
        method: 'POST',
        cache: 'no-store',
        headers: {'X-G10S-Token': window.G10S_TOKEN || '',
                  'Content-Type': 'application/json'},
        body: file
      }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok) throw new Error((j && j.error) || ('HTTP ' + r.status));
          return j;
        });
      }).then(function (j) {
        applyConfigToPage(i, j.config);
        var s = j.summary || {};
        var msg = '已导入「' + (s.name || '') + '」：' + (s.count || 0) + ' 条设置';
        if (s.note) msg += '（' + s.note + '）';
        if (s.platform_note) msg += '（' + s.platform_note + '）';
        msg += reportTail({future: s.future, replaced: s.replaced, dropped: s.dropped});
        if (!pageEls[i].toggle.checked) msg += '。本页开关仍是关闭，要生效请打开开关';
        cstatusLink(i, msg, '撤销此次导入', function () { undoImport(i); });
      });
    }).catch(function (e) {
      cstatus(i, e.message || String(e), true);
    });
  }

  function undoImport(i, msg) {
    api('/api/scheme/undo?page=' + pageNo(i), 'POST', {}).then(function (j) {
      applyConfigToPage(i, j.config);
      cstatus(i, msg || '已撤销，恢复为导入前的设置');
    }).catch(function (e) {
      cstatus(i, '撤销失败：' + e.message, true);
    });
  }

  function exportScheme(i) {
    api('/api/scheme/export?page=' + pageNo(i)).then(function (j) {
      var blob = new Blob([JSON.stringify(j.scheme, null, 2)],
                          {type: 'application/json;charset=utf-8'});
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url;
      a.download = j.filename || 'G10S 方案.g10s.json';
      document.body.appendChild(a);
      a.click();
      // 别立刻 revoke：有的浏览器在下载真正开始前就把 blob 收走，文件会变成 0 字节
      setTimeout(function () { URL.revokeObjectURL(url); }, 60000);
      setTimeout(function () { a.remove(); }, 0);
      var n = Object.keys((j.scheme && j.scheme.bindings) || {}).length;
      cstatus(i, n ? ('已导出「' + j.scheme.name + '」：' + n + ' 条设置，见浏览器下载')
                   : '已导出，但这页还没有任何设置（空方案）');
    }).catch(function (e) {
      cstatus(i, '导出失败：' + e.message, true);
    });
  }

  function initPageScheme(i) {
    var els = pageEls[i];
    els.schemeExp.addEventListener('click', function () { exportScheme(i); });
    els.schemeImp.addEventListener('click', function () { els.schemeFile.click(); });
    els.schemeFile.addEventListener('change', function () {
      var f = els.schemeFile.files && els.schemeFile.files[0];
      els.schemeFile.value = '';      // 清掉，同一个文件改完再选一次也能触发 change
      if (!f) return;
      if (f.size > 8 * 1024 * 1024) {
        cstatus(i, '方案文件过大（上限 8 MB）', true);
        return;
      }
      doImport(i, f);
    });
  }

  // ---------------- 从其他页复制 ----------------
  // 判定原则（2026-12-10 拍板）：**硬件原生照原样显示（不生成绑定），
  // 程序接管过的转成对应快捷键**。所以复制结果分两半：`items` 是转过来的，
  // `native` 留给原生。后者由服务端按本次实际复制的内容现算，前端不猜。
  function copyConfirmText(i, plan) {
    var lines = ['将把「' + plan.label + '」整页复制到「' + pageNames[i] + '」。'];
    if (plan.old_count) lines.push('本页现有的 ' + plan.old_count + ' 条设置会被清空。');
    if (!plan.count) {
      lines.push('这个来源目前没有任何设置，复制过来等于清空本页。');
    } else if (plan.source === 'page') {
      lines.push('复制过来 ' + plan.count + ' 条设置（备注一并带过来）。');
    } else {
      lines.push('');
      lines.push('复制过来 ' + plan.count + ' 条：');
      (plan.items || []).forEach(function (it) {
        lines.push('  ' + it.source + ' → ' + it.action);
      });
    }
    if (plan.native && plan.native.length) {
      lines.push('');
      lines.push('其余按键（' + plan.native.join('、') + '）在本页保持出厂默认。');
    }
    if (plan.name !== pageNames[i]) {
      lines.push('页名：' + pageNames[i] + ' → ' + plan.name);
    }
    // 固定模式复制不改图标（图标是页自己的东西）；自定义页之间才整份搬。
    // 两边都是默认图标时不说一句废话。
    if (plan.icon && !plan.icon.keep && (plan.icon.copy || plan.icon.old)) {
      lines.push('图标：' + (plan.icon.copy ? '换成另一页的图标' : '恢复为默认图标'));
    }
    (plan.notes || []).forEach(function (n) { lines.push('⚠ ' + n); });
    if (plan.future) {
      lines.push('⚠ 复制过来 ' + plan.future + ' 条设置来自更新版本，本版本不生效，会原样保留');
    }
    if (plan.cleared_future) {
      lines.push('⚠ 本页原有 ' + plan.cleared_future + ' 条来自更新版本的设置会被清空；' +
                 '要留着请先导出方案文件');
    }
    lines.push('');
    lines.push('原设置会备份到 config.bak.json，复制后还能点「撤销」还原。继续？');
    return lines.join(LF);
  }

  function doCopy(i, source) {
    var q = '/api/page/copy/preview?page=' + pageNo(i) +
            '&from=' + encodeURIComponent(source);
    api(q).then(function (j) {
      if (!window.confirm(copyConfirmText(i, j.plan))) {
        cstatus(i, '已取消，设置未改动');
        return null;
      }
      cancelCaptureIfAny();      // 复制会重建卡片，正在捕获的那张卡会消失
      return api('/api/page/copy', 'POST', {page: pageNo(i), from: source})
        .then(function (r) {
          applyConfigToPage(i, r.config);
          var s = r.summary || {};
          var msg = '已从「' + (s.label || '') + '」复制：' + (s.count || 0) + ' 条设置';
          if (!pageEls[i].toggle.checked) msg += '。本页开关仍是关闭，要生效请打开开关';
          cstatusLink(i, msg, '撤销此次复制',
                      function () { undoImport(i, '已撤销，恢复为复制前的设置'); });
        });
    }).catch(function (e) {
      cstatus(i, '复制失败：' + e.message, true);
    });
  }

  function initPageCopy(i) {
    pageEls[i].copyBtn.addEventListener('click', function () {
      doCopy(i, pageEls[i].copySel.value);
    });
  }

  function resetPage(i) {
    customCardEls(i).forEach(function (card) {
      var b = card.querySelector('.combo');
      if (!b) return;
      b.dataset.vk = ''; b.dataset.mods = '[]';
      b.textContent = '点击捕获快捷键'; b.classList.remove('set');
      card.dataset.voice = '';
      card.dataset.mouseKind = ''; card.dataset.delta = ''; card.dataset.button = '';
      var sel = card.querySelector('.mouse-sel');
      if (sel) { sel.value = ''; sel.classList.remove('active'); }
      card.classList.add('default');
      card.dataset.kind = 'off';
      card.querySelector('.v').textContent = card.dataset.defaultLabel || '未设置';
      card.querySelector('.note').value = '';
      card.querySelector('.note').placeholder = card.dataset.defaultNote || '';
    });
    cstatus(i, '已清空，正在自动保存');
    autoSave(i, '已清空并自动保存');
  }

  function initCustom() {
    buildPageEls();
    if (!customReady) {
      cstatus(0, '请从托盘打开「按键说明」，才能使用改键功能。', true);
      document.querySelectorAll('.custom-tools button, .custom-tools input, ' +
                                '.custom-tools select, .page-bar button')
        .forEach(function (x) { x.disabled = true; });
      return;
    }
    for (var i = 0; i < PAGE_COUNT; i++) {
      (function (idx) {
        var els = pageEls[idx];
        els.nameBtn.addEventListener('click', function (e) {
          if (e.target.tagName === 'INPUT') return;
          startRename(idx);
        });
        els.reset.addEventListener('click', function () { resetPage(idx); });
        els.toggle.addEventListener('change', function () {
          autoSave(idx, '开关已自动保存');
        });
        initPageIcon(idx);
        initPageScheme(idx);
        initPageCopy(idx);
      })(i);
    }
    api('/api/config').then(function (r) {
      fullCfg = r.config;
      for (var i = 0; i < PAGE_COUNT; i++) {
        var page = (r.config.pages && r.config.pages[i]) || {};
        pageEls[i].toggle.checked = !!page.enabled;
        makeCards(i, r.config);
        refreshIconThumb(i);
        renderFutureNote(i, r.config);
      }
      applyNames(r.config);
    }).catch(function (e) { cstatus(0, '读取配置失败：' + e.message, true); });
  }

  initModeButtons();
  initCustom();

  var m = location.hash.match(/^#(p[1-7])$/);
  if (m) activate(m[1]);

  window.addEventListener('load', refresh);
  var timer;
  window.addEventListener('resize', function () {
    clearTimeout(timer);
    timer = setTimeout(refresh, 80);
  });
})();
</script>
</body>
</html>
"""


# 两个自定义页共用这一份结构；%(n)d 是页号（1 起算）。
# 两页必须一模一样 —— 除了页号，任何差异都会变成「只有某一页才有的怪毛病」。
CUSTOM_SECTION_TPL = """  <section id="p%(sec)d">
    <p class="lead">这是<strong>自定义页 %(n)d</strong>：点卡片左边的按钮后按键盘组合，或在中间下拉选鼠标按键 / 滚轮；两者可同时保留，右边 × 清空。修改会<b>自动保存</b>。该页<b>默认关闭</b>，要由你主动打开开关才会参与快捷切换。懒得从零配 16 条，就用<b>复制到本页</b>：从另一页、或从对话 / 观看模式搬一份过来，再改几条。</p>
    <div class="custom-tools">
      <button type="button" class="mode-jump" data-mode="custom%(n)d">切换至自定义 %(n)d</button>
      <label class="switch"><input type="checkbox" id="enabled%(n)d"><span class="slider"></span></label>
      <span class="switch-label">允许静音键 / 托盘左键切到本页</span>
      <span class="tool-actions">
      <button type="button" id="exportScheme%(n)d" title="把本页的按键、备注、名字和图标存成一个文件">导出方案</button>
      <button type="button" id="importScheme%(n)d" title="从方案文件恢复本页（会覆盖现有设置，可撤销）">导入方案</button>
      <input type="file" accept=".json,.g10s,application/json" hidden id="schemeFile%(n)d">
      <span class="copy-box">
        <select id="copySrc%(n)d" aria-label="复制来源" title="选择要复制过来的来源：另一页的设置最完整；固定模式只搬程序接管过的那些键">
          <option value="page">另一页「自定义 %(other)d」</option>
          <option value="edit">对话模式</option>
          <option value="watch">观看模式</option>
          <option value="precise">精准鼠标模式</option>
        </select>
        <button type="button" id="copyPage%(n)d" title="把选中的来源整页复制过来（会覆盖本页设置，可撤销）">复制到本页</button>
      </span>
      <button id="resetPage%(n)d" type="button">清空全部</button>
      </span>
    </div>
    <div class="page-bar">
      <div>
        <button type="button" class="page-name" id="pageName%(n)d" title="点击改名（最多 8 个字）"><span class="name-text">自定义 %(n)d</span><span class="pencil">✎</span></button>
        <span class="page-name-err" id="pageNameErr%(n)d"></span>
      </div>
      <div class="custom-status" id="status%(n)d"></div>
      <div class="page-icons">
        <img id="pageIcon%(n)d" src="{{ICON_CUSTOM%(n)d}}" alt="页面图标">
        <button type="button" id="pageIconUp%(n)d">换图标</button>
        <button type="button" class="link" id="pageIconReset%(n)d">恢复默认</button>
        <span class="tip">建议 64×64 以上</span>
        <input type="file" accept="image/png,image/jpeg,image/x-icon,.ico" hidden id="pageIconFile%(n)d">
      </div>
    </div>
    <div class="future-bar" id="futureNote%(n)d" hidden></div>
    <div class="stage custom-stage" data-mode="custom%(n)d">
      <div class="side left" id="custom%(n)dLeft" data-gap="20"></div>
      <div class="remote-frame">
        <img src="{{REMOTE}}" alt="遥控器">
        {{ANCHORS}}
      </div>
      <div class="side right" id="custom%(n)dRight" data-gap="20"></div>
      <svg class="wires" aria-hidden="true"></svg>
    </div>
    <p class="foot">灰色卡片显示出厂默认行为；不可改的按钮也一并列出，标题已注明。未设置的按键在本页保持原生行为。键盘上的键（方向、DEL、灯泡、PgUp/PgDn）按住就会持续执行右侧动作、松手即停；麦克风、OK、播放、返回这几个键遥控器每次只发一条信号，按住不会连发。音量 + / − 是个例外：遥控器同样只发一条，但改建后由程序按 Windows 键盘的重复节奏（延迟与重复速度取自系统设置）替你连发，松手就停。动作类型选「语音输入」时，按一次开始录音、再按一次结束，期间按遥控器上任何其他键都会收尾。音量 + / − 改建后，系统仍会先改音量，程序按住期间把它守住、松手后再校验一次，所以音量条可能闪一下，但最终会回到按下前的值。</p>
  </section>
"""


def build_custom_sections():
    # n=页号(1/2)，sec=页签序号：两个自定义页占 p4、p5
    return "\n".join(CUSTOM_SECTION_TPL % {"n": i + 1, "sec": i + 4, "other": 2 - i}
                     for i in range(2))


def main():
    html = (TPL
            .replace("{{VERSION}}", "v" + read_version())
            .replace("{{CHANGELOG}}", build_changelog())
            .replace("{{ICON_DIALOG}}", data_uri(ICON_DIALOG, "image/png"))
            .replace("{{ICON_WATCH}}", data_uri(ICON_WATCH, "image/png"))
            .replace("{{ICON_PRECISE}}", data_uri(ICON_PRECISE, "image/png"))
            .replace("{{PAGE_COUNT}}", "2")
            .replace("{{PLATFORM}}", custom_mode.PLATFORM_NAME)
            # 两个页面的整段 HTML 必须先注入：里面还带着 {{ICON_CUSTOMn}} / {{REMOTE}}
            # / {{ANCHORS}}，这些要留给后面的替换统一处理。
            .replace("{{CUSTOM_SECTIONS}}", build_custom_sections())
            .replace("{{ICON_CUSTOM1_JS}}", json.dumps(data_uri(ICON_CUSTOM1, "image/png")))
            .replace("{{ICON_CUSTOM2_JS}}", json.dumps(data_uri(ICON_CUSTOM2, "image/png")))
            .replace("{{ICON_CUSTOM1}}", data_uri(ICON_CUSTOM1, "image/png"))
            .replace("{{ICON_CUSTOM2}}", data_uri(ICON_CUSTOM2, "image/png"))
            .replace("{{CUSTOM_SOURCES}}", json.dumps(custom_mode.SOURCES, ensure_ascii=False))
            .replace("{{CUSTOM_LAYOUT}}", custom_layout_json())
            .replace("{{CUSTOM_DEFAULTS}}", json.dumps(CUSTOM_DEFAULTS, ensure_ascii=False))
            .replace("{{CUSTOM_READONLY}}", custom_readonly_json())
            .replace("{{WHALE}}", data_uri(WHALE, "image/png"))
            .replace("{{QR_WECHAT}}", data_uri(QR_WECHAT, "image/jpeg"))
            .replace("{{QR_ALIPAY}}", data_uri(QR_ALIPAY, "image/jpeg"))
            .replace("{{REMOTE}}", data_uri(REMOTE, "image/jpeg"))
            .replace("{{CARDS_DIALOG_LEFT}}", build_cards(DIALOG_LEFT))
            .replace("{{CARDS_DIALOG_RIGHT}}", build_cards(DIALOG_RIGHT))
            .replace("{{CARDS_WATCH_LEFT}}", build_cards(WATCH_LEFT))
            .replace("{{CARDS_PRECISE_LEFT}}", build_cards(PRECISE_LEFT))
            .replace("{{CARDS_PRECISE_RIGHT}}", build_cards(PRECISE_RIGHT))
            .replace("{{CARDS_WATCH_RIGHT}}", build_cards(WATCH_RIGHT))
            .replace("{{ANCHORS}}", build_anchors()))
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(html)
    print("已生成 %s  (%.0f KB)" % (OUT, os.path.getsize(OUT) / 1024))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
