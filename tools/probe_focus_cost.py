# -*- coding: utf-8 -*-
"""probe_focus_cost.py —— 置入耗时到底花在哪（阶段 0.3）

要回答的是路线图阶段 0.3 那个判据：

    连按两次麦克风，第二次是否明显更快？

- 第二次明显更快 -> 说明第一次的代价是「某棵树现建」，之后被缓存了；
  我们的遍历本身不贵，改 CacheRequest 之类的收益有限。
- 两次差不多     -> 说明代价在我们自己的遍历（每个控件一次跨进程属性读），
  控件越多越慢；改 CacheRequest / 少问属性立刻见效。

做法：直接调 uia_focus 的对外接口，对**当前前台窗口**连续跑几轮，
把每轮耗时和「遍历了几个控件」一起打出来。不按键、不动其它窗口。

用法：
    python tools/probe_focus_cost.py              # 5 轮快跑 + 一次间隔后重跑
    python tools/probe_focus_cost.py --gap 5 --n 4

注意：跑之前把目标窗口（WorkBuddy / 浏览器 / 记事本）放到前台，
脚本只对 GetForegroundWindow() 的结果动手，不会切换前台窗口。
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import uia_focus  # noqa: E402

LINES = []


def collect(msg):
    LINES.append(msg)
    print(msg, flush=True)


def one(tag):
    """跑一轮 check_focus + focus_input，返回 (遍历控件数, check ms, place ms, 结果)。"""
    del LINES[:]

    t0 = time.perf_counter()
    chk = uia_focus.check_focus()
    ms_check = (time.perf_counter() - t0) * 1000

    t1 = time.perf_counter()
    place = uia_focus.focus_input()
    ms_place = (time.perf_counter() - t1) * 1000

    n = None
    split = ""
    for ln in LINES:
        if "遍历" in ln:
            try:
                n = int(ln.split("遍历 ")[1].split(" 个控件")[0])
            except (IndexError, ValueError):
                n = None
            split = ln.split("/ ")[-1]
    print("  %-10s 控件 %-5s  check %6.0f ms  focus %6.0f ms  合计 %6.0f ms  内部 %-12s -> %s"
          % (tag, n if n is not None else "?", ms_check, ms_place,
             ms_check + ms_place, split, place[0]), flush=True)
    return n, ms_check, ms_place, place


def main(argv):
    gap = 0.2
    n_rounds = 5
    if "--gap" in argv:
        gap = float(argv[argv.index("--gap") + 1])
    if "--n" in argv:
        n_rounds = int(argv[argv.index("--n") + 1])

    uia_focus.set_logger(lambda m: LINES.append(m))   # 别让内部日志直接刷屏

    if not uia_focus.available():
        print("UIA 不可用，先别测了")
        return 1

    # 前台窗口是谁，先让人能确认测的是对的窗口
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.WinDLL("user32")
    hwnd = u32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(256)
    u32.GetWindowTextW(hwnd, buf, 256)
    print("前台窗口：%r" % buf.value[:60], flush=True)
    print("", flush=True)

    rows = []
    print("— 连续 %d 轮（间隔 %.0f ms）—" % (n_rounds, gap * 1000), flush=True)
    for i in range(n_rounds):
        rows.append(one("第%d轮" % (i + 1)))
        time.sleep(gap)

    print("", flush=True)
    print("— 停 3 秒后再跑一次（看树有没有被拆掉）—", flush=True)
    time.sleep(3)
    rows.append(one("间隔后"))

    print("", flush=True)
    # 逐控件成本：只对拿到了控件数的轮次算
    units = [(n, mc + mp) for (n, mc, mp, _r) in rows if n]
    if units:
        per = [t / n for (n, t) in units]
        print("逐控件成本：%s ms" % "  ".join("%.2f" % x for x in per), flush=True)

    first = rows[0][1] + rows[0][2]
    warm = min(r[1] + r[2] for r in rows[1:len(rows) - 1]) if len(rows) > 2 else first
    print("首轮 %.0f ms / 最快一轮 %.0f ms / 比值 %.2f"
          % (first, warm, first / warm if warm else 0), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
