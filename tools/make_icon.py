"""生成程序图标 app.ico（一个麦克风）。

纯标准库：手写 PNG（zlib）再封装成 ICO。同时输出 app-preview.png 便于肉眼检查。
用法：python tools/make_icon.py
"""

import math
import os
import struct
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_ICO = os.path.join(ROOT, "app.ico")
OUT_WHEEL_ICO = os.path.join(ROOT, "app-wheel.ico")
OUT_DIALOG_ICO = os.path.join(ROOT, "app-dialog.ico")
OUT_WATCH_ICO = os.path.join(ROOT, "app-watch.ico")
OUT_CUSTOM1_ICO = os.path.join(ROOT, "app-custom-1.ico")
OUT_CUSTOM2_ICO = os.path.join(ROOT, "app-custom-2.ico")
OUT_PRECISE_ICO = os.path.join(ROOT, "app-precise.ico")
OUT_PNG = os.path.join(ROOT, "app-preview.png")
SIZES = [16, 32, 48, 64, 256]
SS = 4                      # 超采样倍数

BG = (0x2F, 0x6F, 0xEB)         # 蓝底 —— 程序图标（麦克风）
BG_WHEEL = (0xE0, 0x7A, 0x1E)   # 橙底 —— 旧滚轮图标
BG_DIALOG = (0x24, 0xA1, 0x5A)  # 绿底 —— 对话模式
BG_WATCH = (0x25, 0x63, 0xC7)   # 蓝底 —— 观看模式（比程序图标略深，便于区分）
BG_CUSTOM = (0x7C, 0x3A, 0xED)  # 紫底 —— 自定义模式
BG_PRECISE = (0x0E, 0x8F, 0x86)  # 青底 —— 精准鼠标模式（与观看的蓝、对话的绿都拉得开）
FG = (0xFF, 0xFF, 0xFF)     # 白色前景


def in_round_rect(x, y, x0, y0, x1, y1, r):
    if x < x0 or x > x1 or y < y0 or y > y1:
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def dist_to_seg(px, py, ax, ay, bx, by):
    dx, dy = bx - ax, by - ay
    if dx == 0 and dy == 0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def mic_alpha(x, y):
    """归一化坐标 (0..1)，返回该点是否属于麦克风图形。"""
    # 话筒头：竖直胶囊
    if dist_to_seg(x, y, 0.50, 0.26, 0.50, 0.50) <= 0.115:
        return True
    # 话筒环：下半圆环
    r = math.hypot(x - 0.50, y - 0.50)
    if y > 0.50 and 0.235 <= r <= 0.295:
        return True
    # 立杆
    if 0.775 <= y <= 0.855 and abs(x - 0.50) <= 0.030:
        return True
    # 底座
    if 0.855 <= y <= 0.900 and abs(x - 0.50) <= 0.135:
        return True
    return False


def arrows_alpha(x, y):
    """上下双箭头，用于「滚轮模式」图标。"""
    # 上箭头杆 + 头
    if 0.28 <= y <= 0.62 and abs(x - 0.50) <= 0.032:
        return True
    if y < 0.30 and abs(x - 0.50) <= 0.155 and abs(y - 0.30) + abs(x - 0.50) <= 0.155:
        return True
    # 下箭头杆 + 头
    if 0.38 <= y <= 0.72 and abs(x - 0.50) <= 0.032:
        return True
    if y > 0.70 and abs(x - 0.50) <= 0.155 and abs(y - 0.70) + abs(x - 0.50) <= 0.155:
        return True
    return False


def in_ellipse(x, y, cx, cy, rx, ry):
    return ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1.0


def bubbles_alpha(x, y):
    """两个叠放的椭圆对话气泡，用于「对话模式」图标。

    小气泡外加了一圈「间隙」（gap），把大气泡在同一区域挖掉 —— 否则两个
    气泡都是纯白，叠在一起会糊成一块，没有层次。
    """
    big = in_ellipse(x, y, 0.39, 0.36, 0.27, 0.20)
    gap = in_ellipse(x, y, 0.64, 0.63, 0.29, 0.23)
    small = in_ellipse(x, y, 0.65, 0.63, 0.24, 0.18)
    if small:
        return True
    if big and not gap:
        return True
    return False


def _in_circle(x, y, cx, cy, r):
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def eye_alpha(x, y):
    """眼睛（杏仁形轮廓 + 瞳孔），用于「观看模式」图标。"""
    R, d = 0.40, 0.17
    outer = _in_circle(x, y, 0.5, 0.5 - d, R) and _in_circle(x, y, 0.5, 0.5 + d, R)
    inner = (_in_circle(x, y, 0.5, 0.5 - d, R - 0.085)
             and _in_circle(x, y, 0.5, 0.5 + d, R - 0.085))
    if outer and not inner:
        return True
    return (x - 0.5) ** 2 + (y - 0.5) ** 2 <= 0.105 ** 2


def crosshair_alpha(x, y):
    """准星（圆环 + 中心点 + 四向刻度），用于「精准鼠标模式」图标。

    刻度与圆环之间断开一小段、中心点也不与刻度相连 —— 连起来在 16px 上会
    糊成一个实心圆点，看不出是准星。
    """
    d = math.hypot(x - 0.5, y - 0.5)
    if 0.235 <= d <= 0.305:
        return True                                  # 圆环
    if d <= 0.075:
        return True                                  # 中心点
    arm, near = 0.038, 0.135                     # 刻度半宽 / 内端离中心多远
    if abs(x - 0.5) <= arm and near <= abs(y - 0.5) <= 0.225:
        return True                                  # 上下刻度
    if abs(y - 0.5) <= arm and near <= abs(x - 0.5) <= 0.225:
        return True                                  # 左右刻度
    return False


def person_alpha(x, y):
    """白色半身人形（大头 + 肩），用于「自定义模式」图标。不画脖子竖线。"""
    if _in_circle(x, y, 0.50, 0.27, 0.17):
        return True
    if y >= 0.44 and in_ellipse(x, y, 0.50, 0.86, 0.33, 0.42):
        return True
    return False


BADGE_BG = (0xFF, 0xFF, 0xFF)   # 徽标底：白圆
BADGE_FG = (0x4C, 0x21, 0xA8)   # 徽标数字：深紫，白底上够清楚
BADGE_RING = BG_CUSTOM          # 徽标描边：和底色同紫，压在人形白肩上也能分清边界


def make_badge(n):
    """右下角白圆 + 数字 1/2，用来区分两个自定义页。

    返回 0=不画、1=白底、2=数字笔画、3=紫色描边环。白圆一半会压在白色
    人形肩膀上，不描边就糊成一片，只剩个孤立数字。
    托盘图标只有 32px，数字笔画给得比常规字体粗，缩到 16px 也还看得出。
    """
    def badge(x, y):
        d = math.hypot(x - 0.735, y - 0.735)
        if d > 0.240:
            return 0
        if d >= 0.200:
            return 3
        if n == 1:
            hit = (dist_to_seg(x, y, 0.735, 0.652, 0.735, 0.822) <= 0.040
                   or dist_to_seg(x, y, 0.682, 0.704, 0.735, 0.652) <= 0.040
                   or dist_to_seg(x, y, 0.682, 0.822, 0.792, 0.822) <= 0.040)
        else:
            hit = (dist_to_seg(x, y, 0.676, 0.704, 0.696, 0.660) <= 0.040
                   or dist_to_seg(x, y, 0.696, 0.660, 0.780, 0.660) <= 0.040
                   or dist_to_seg(x, y, 0.780, 0.660, 0.798, 0.702) <= 0.040
                   or dist_to_seg(x, y, 0.798, 0.702, 0.676, 0.824) <= 0.040
                   or dist_to_seg(x, y, 0.676, 0.824, 0.802, 0.824) <= 0.040)
        return 2 if hit else 1
    return badge


def render(size, bg=BG, glyph=mic_alpha, badge=None):
    """返回 RGBA 字节（size*size*4）。

    每个子采样点先取底色，再被前景（glyph）覆盖，最后被徽标层覆盖 ——
    三层叠加按命中数加权平均，边缘才不会有锯齿。
    """
    px = bytearray(size * size * 4)
    inv = 1.0 / (size * SS)
    for yy in range(size):
        for xx in range(size):
            bg_hits = 0
            rsum = gsum = bsum = 0
            for sy in range(SS):
                for sx in range(SS):
                    nx = (xx * SS + sx + 0.5) * inv
                    ny = (yy * SS + sy + 0.5) * inv
                    if not in_round_rect(nx, ny, 0.02, 0.02, 0.98, 0.98, 0.22):
                        continue
                    bg_hits += 1
                    color = FG if glyph(nx, ny) else bg
                    if badge:
                        bv = badge(nx, ny)
                        if bv == 1:
                            color = BADGE_BG
                        elif bv == 2:
                            color = BADGE_FG
                        elif bv == 3:
                            color = BADGE_RING
                    rsum += color[0]
                    gsum += color[1]
                    bsum += color[2]
            if not bg_hits:
                continue
            total = SS * SS
            i = (yy * size + xx) * 4
            px[i] = int(rsum / bg_hits)
            px[i + 1] = int(gsum / bg_hits)
            px[i + 2] = int(bsum / bg_hits)
            px[i + 3] = int(bg_hits / total * 255)
    return bytes(px)


def png_bytes(size, rgba):
    raw = bytearray()
    stride = size * 4
    for y in range(size):
        raw.append(0)                       # filter type 0
        raw += rgba[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) +
            chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))


def write_ico(path, images):
    """images: [(size, png_bytes)]"""
    header = struct.pack("<HHH", 0, 1, len(images))
    entries = b""
    offset = 6 + 16 * len(images)
    payload = b""
    for size, data in images:
        entries += struct.pack("<BBBBHHII",
                               0 if size >= 256 else size,
                               0 if size >= 256 else size,
                               0, 0, 1, 32, len(data), offset)
        payload += data
        offset += len(data)
    with open(path, "wb") as f:
        f.write(header + entries + payload)


def build(path, bg, glyph, preview=None, badge=None):
    images = []
    for size in SIZES:
        rgba = render(size, bg, glyph, badge)
        data = png_bytes(size, rgba)
        images.append((size, data))
        if size == 256 and preview:
            with open(preview, "wb") as f:
                f.write(data)
        print("  %dx%d  (%d 字节)" % (size, size, len(data)))
    write_ico(path, images)
    print("已写入 %s  (%d 字节)" % (path, os.path.getsize(path)))


def main():
    print("程序图标（麦克风，蓝）—— 仅用作 exe 图标")
    build(OUT_ICO, BG, mic_alpha, OUT_PNG)
    print("对话模式图标（两个气泡，绿）")
    build(OUT_DIALOG_ICO, BG_DIALOG, bubbles_alpha, OUT_PNG.replace("preview", "preview-dialog"))
    print("观看模式图标（眼睛，蓝）")
    build(OUT_WATCH_ICO, BG_WATCH, eye_alpha, OUT_PNG.replace("preview", "preview-watch"))
    print("自定义页 1 图标（半身人形 + 1，紫）")
    build(OUT_CUSTOM1_ICO, BG_CUSTOM, person_alpha,
          OUT_PNG.replace("preview", "preview-custom1"), make_badge(1))
    print("自定义页 2 图标（半身人形 + 2，紫）")
    build(OUT_CUSTOM2_ICO, BG_CUSTOM, person_alpha,
          OUT_PNG.replace("preview", "preview-custom2"), make_badge(2))
    print("精准鼠标模式图标（准星，青）")
    build(OUT_PRECISE_ICO, BG_PRECISE, crosshair_alpha,
          OUT_PNG.replace("preview", "preview-precise"))
    print("旧滚轮图标（上下箭头，橙）—— 已不用，保留生成")
    build(OUT_WHEEL_ICO, BG_WHEEL, arrows_alpha, OUT_PNG.replace("preview", "preview-wheel"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
