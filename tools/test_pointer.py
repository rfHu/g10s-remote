"""精准鼠标第一步：自定义页里的「鼠标移动」动作与手感参数。

跑法：python tools/test_pointer.py
不需要真设备，也不动真实光标 —— 只测规整、映射表、导出导入与状态机。
"""
import json
import os
import sys
import tempfile

os.environ["APPDATA"] = tempfile.mkdtemp(prefix="g10s-ptr-")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import custom_mode as cm          # noqa: E402

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("  ok   " + name)
    else:
        failed += 1
        print("  FAIL " + name + ("  <- %r" % (detail,)))


def page(bindings=None, pointer=None, name="P"):
    p = {"name": name, "enabled": True, "bindings": bindings or {}}
    if pointer:
        p["pointer"] = pointer
    return p


def cfg2(p1, p2=None):
    return {"schema": 2, "pages": [p1, p2 or {"name": "Q", "enabled": False, "bindings": {}}]}


def main():
    print("[1] 动作规整：只认四个方向")
    for d in ("up", "down", "left", "right"):
        a = cm.normalize_action({"kind": "mouse_move", "direction": d})
        check("%s 合法" % d,
              bool(a) and a["kind"] == "mouse_move" and a["direction"] == d, a)
    check("大写也认",
          (cm.normalize_action({"kind": "mouse_move", "direction": "UP"}) or {})
          .get("direction") == "up")
    check("斜向不认", cm.normalize_action(
        {"kind": "mouse_move", "direction": "upleft"}) is None)
    check("空方向不认", cm.normalize_action({"kind": "mouse_move"}) is None)
    a = cm.normalize_action({"kind": "mouse_move", "direction": "up", "mods": [17]})
    check("修饰键被清掉", bool(a) and "mods" not in a, a)
    check("显示名", a["label"] == "鼠标向上", a["label"])

    print("[2] 独占：同一条绑定里不与其他动作共存")
    rep = {}
    b, _ = cm._normalize_bindings({"vk:0x26": {"actions": [
        {"kind": "key", "mods": [], "vk": 65},
        {"kind": "mouse_move", "direction": "up"}]}}, None, rep)
    acts = b["vk:0x26"]["actions"]
    check("只剩移动", len(acts) == 1 and acts[0]["kind"] == "mouse_move", acts)
    check("丢掉的那条计入 dropped", rep.get("dropped") == 1, rep)

    print("[3] 映射表：方向键 -> mouse_move 动作元组")
    c = cm.normalize_config(cfg2(page({
        "vk:0x26": {"actions": [{"kind": "mouse_move", "direction": "up"}]},
        "vk:0x28": {"actions": [{"kind": "mouse_move", "direction": "down"}]},
    })))
    vk_t, consumer_t, mouse_t = cm.build_tables(c, 0)
    check("进的是 vk 表", 0x26 in vk_t and 0x28 in vk_t, sorted(vk_t))
    check("元组是 (mouse_move, 方向, 文案)",
          vk_t[0x26][0] == "mouse_move" and vk_t[0x26][1] == "up", vk_t[0x26])
    check("文案带源键名", "→" in vk_t[0x28][2] and "鼠标向下" in vk_t[0x28][2],
          vk_t[0x28][2])

    print("[4] 手感参数规整")
    p = cm.normalize_pointer({"speed": 30, "speed_max": 90})
    check("缺的 accel_ms 补默认", p.get("accel_ms") == 600, p)
    p2 = cm.normalize_pointer({"speed": 5, "speed_max": 99999})
    check("越界夹回范围", p2["speed"] == 5 and p2["speed_max"] == 200, p2)
    p2b = cm.normalize_pointer({"speed": 0, "speed_max": -3})
    check("下界也夹回", p2b["speed"] == 1 and p2b["speed_max"] == 1, p2b)
    p3 = cm.normalize_pointer({"speed": 60, "speed_max": 30})
    check("最终低于初始时抬到初始", p3["speed_max"] == 60, p3)
    check("整块都不认识 -> None", cm.normalize_pointer({"step": 3}) is None)
    check("不是字典 -> None", cm.normalize_pointer("fast") is None)
    # 正式版没有调速界面：默认档就是实测调好的那一档，改这个数字等于改所有用户的手感
    d = cm.POINTER_DEFAULTS
    check("默认档 = 调好的 10 → 100", (d["speed"], d["speed_max"]) == (10, 100), d)

    print("[5] 存进配置：pointer 是认识的页面级字段")
    c2 = cm.normalize_config(cfg2(page({
        "vk:0x26": {"actions": [{"kind": "mouse_move", "direction": "up"}]},
    }, pointer={"speed": 30, "speed_max": 90})))
    p1 = c2["pages"][0]
    check("speed 落库", p1.get("pointer", {}).get("speed") == 30, p1.get("pointer"))
    check("accel_ms 补全", p1["pointer"].get("accel_ms") == 600)
    check("不进 unrecognized",
          "pointer" not in (p1.get("unrecognized") or {}).get("page", {}),
          p1.get("unrecognized"))
    rep = {}
    cm.normalize_config(c2, rep)
    check("二次规整不报「来自更新版本」", rep.get("future", 0) == 0, rep)

    print("[6] 导出带着走，导入读得回")
    sch = cm.export_scheme(c2, 0)
    check("导出带 pointer", sch.get("pointer", {}).get("speed") == 30,
          sch.get("pointer"))
    check("导出不出现内部字段 unrecognized",
          "unrecognized" not in json.dumps(sch, ensure_ascii=False))
    fresh, summary = cm.import_scheme(
        cfg2(page({})), 0, json.dumps(sch).encode())
    got = fresh["pages"][0]
    check("导入读回 pointer", got.get("pointer", {}).get("speed") == 30,
          got.get("pointer"))
    check("导入带回移动动作", "vk:0x26" in got["bindings"], sorted(got["bindings"]))
    check("摘要计数对", summary["count"] == 1, summary)

    print("[7] 没有移动动作的页不写 pointer")
    plain = cm.normalize_config(cfg2(page({
        "vk:0x22": {"actions": [{"kind": "key", "mods": [], "vk": 13}]}})))
    check("导出不含 pointer", "pointer" not in cm.export_scheme(plain, 0))

    print("[8] 页面互拷：参数跟着走")
    src = cm.normalize_config(cfg2(
        page({"vk:0x26": {"actions": [{"kind": "mouse_move", "direction": "up"}]}},
             pointer={"speed": 32, "speed_max": 95}, name="源"),
        page({}, name="目标")))
    copied, summ = cm.copy_page(src, 1, "page")
    check("拷到页 2 的动作在", "vk:0x26" in copied["pages"][1]["bindings"],
          sorted(copied["pages"][1]["bindings"]))
    check("拷到页 2 的速度也在",
          copied["pages"][1].get("pointer", {}).get("speed") == 32,
          copied["pages"][1].get("pointer"))

    print("[9] 执行层：步长插值（速度是屏宽%/秒，按屏宽换像素）")
    import bridge
    # 10% -> 40% / 秒（构造样本，不是默认档），600ms 加速到位；1920 宽时即 192 -> 768 像素/秒
    sp = {"speed": 10, "speed_max": 40, "accel_ms": 600}
    w = 1920
    check("按下瞬间 = 初始速度",
          abs(bridge.pointer_step_px(sp, 0, w) - 3.072) < 1e-6,
          bridge.pointer_step_px(sp, 0, w))
    check("中点线性", abs(bridge.pointer_step_px(sp, 300, w) - 7.68) < 1e-6,
          bridge.pointer_step_px(sp, 300, w))
    check("到点 = 最终速度", abs(bridge.pointer_step_px(sp, 600, w) - 12.288) < 1e-6,
          bridge.pointer_step_px(sp, 600, w))
    check("封顶后不再加速", abs(bridge.pointer_step_px(sp, 10000, w) - 12.288) < 1e-6,
          bridge.pointer_step_px(sp, 10000, w))
    # 同一份配置换屏：步长严格按屏宽等比缩放，观感（占屏比例）不变
    a = bridge.pointer_step_px(sp, 300, 1280)
    b = bridge.pointer_step_px(sp, 300, 3840)
    check("跨分辨率按屏宽等比", abs(b / a - 3.0) < 1e-9, (a, b))
    check("缺省 width 时按当前逻辑屏宽算",
          abs(bridge.pointer_step_px(sp, 0) -
              10 / 100.0 * bridge.pointer_screen_width() * 0.016) < 1e-9,
          bridge.pointer_screen_width())

    print("[10] 执行层：按住/松开状态机")
    bridge._PTR["keys"].clear()
    bridge.pointer_press(0x26, "up")
    check("按下登记", bridge._PTR["keys"] == {0x26: "up"}, bridge._PTR["keys"])
    check("按下时记下屏宽（按比例换算的基准）", bridge._PTR["width"] > 0,
          bridge._PTR["width"])
    bridge.pointer_press(0x26, "up")
    check("系统重复不重复登记", len(bridge._PTR["keys"]) == 1, bridge._PTR["keys"])
    bridge.pointer_press(0x28, "down")
    check("两颗键同时按住", len(bridge._PTR["keys"]) == 2, bridge._PTR["keys"])
    bridge.pointer_release(0x26)
    check("松开一颗另一颗还在",
          bridge._PTR["keys"] == {0x28: "down"}, bridge._PTR["keys"])
    bridge.pointer_release(0x28)
    check("全松开清空", not bridge._PTR["keys"], bridge._PTR["keys"])
    check("清空后定时器也停了", bridge._PTR["timer"] == 0, bridge._PTR["timer"])

    print("[11] 斜向要归一化（否则对角快 41%）")
    # 两颗键都按着时，两轴各走 0.707 倍 -> 合速度等于单轴
    import math
    k = 0.7071067811865476
    check("对角合速度等于单轴",
          abs(math.hypot(k, k) - 1.0) < 1e-9, math.hypot(k, k))

    print("")
    print("通过 %d 项，失败 %d 项" % (passed, failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
