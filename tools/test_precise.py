"""「精准鼠标模式」（内置固定模式）的自测。不碰真实配置。

验四件事：
  · 模式表接好了：MODE_ORDER / 显示名 / 快捷切换圈里有它
  · 预设键位表形状正确：每个动作都能被 run_action 认、方向都合法
  · 「复制到本页」能把精准鼠标整套搬成自定义页（含手感参数）
  · 执行层取手感参数时不会串到自定义页去

用法：python tools/test_precise.py
"""
import json
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="g10s-precise-")
os.environ["APPDATA"] = TMP
sys.path.insert(0, ROOT)

import custom_mode  # noqa: E402  必须在 APPDATA 改完之后导入

ok_count = 0
fail = []


def check(name, cond, detail=""):
    global ok_count
    if cond:
        ok_count += 1
        print("  ok   %s" % name)
    else:
        fail.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


def main():
    import bridge

    print("[1] 模式表")
    check("MODE_ORDER 里有 precise", "precise" in bridge.MODE_ORDER,
          bridge.MODE_ORDER)
    check("显示名叫「精准鼠标模式」",
          bridge.MODE_LABEL.get("precise") == "精准鼠标模式", bridge.MODE_LABEL)
    # 快捷切换圈：自定义页都关着时，也必须有它
    bridge.CUSTOM_CFG = custom_mode.default_config()
    for i in range(custom_mode.PAGE_COUNT):
        bridge.CUSTOM_CFG["pages"][i]["enabled"] = False
    modes = bridge.allowed_modes()
    check("快捷切换圈包含 precise", "precise" in modes, modes)
    check("圈里顺序 = 对话 → 观看 → 精准鼠标",
          list(modes[:3]) == ["edit", "watch", "precise"], modes)

    print("[2] 预设键位表")
    keys = bridge.PRESET_PRECISE_KEYS
    check("10 颗键", len(keys) == 10, sorted(keys))
    kinds = {k: v[0] for k, v in keys.items()}
    check("四颗方向键都是 mouse_move",
          all(kinds.get(vk) == "mouse_move"
              for vk in (bridge.VK_UP, bridge.VK_DOWN, bridge.VK_LEFT, bridge.VK_RIGHT)),
          kinds)
    dirs = {keys[vk][1] for vk in (bridge.VK_UP, bridge.VK_DOWN,
                                   bridge.VK_LEFT, bridge.VK_RIGHT)}
    check("方向名都在 MOUSE_DIRS 里", dirs <= set(custom_mode.MOUSE_DIRS), dirs)
    legal = {"key", "chord", "wheel", "button", "right_click", "mouse_move"}
    check("没有 run_action 不认识的种类",
          {v[0] for v in keys.values()} <= legal, {v[0] for v in keys.values()})
    check("返回键 → Esc",
          keys[bridge.VK_BROWSER_BACK][0] == "key"
          and keys[bridge.VK_BROWSER_BACK][1] == bridge.VK_ESCAPE,
          keys[bridge.VK_BROWSER_BACK])
    check("长按返回 → 右键", keys[bridge.VK_BROWSER_HOME][0] == "right_click")
    check("PgUp/PgDn 滚轮方向相反",
          keys[bridge.VK_PRIOR][1][1] == -keys[bridge.VK_NEXT][1][1],
          (keys[bridge.VK_PRIOR], keys[bridge.VK_NEXT]))

    print("[3] 手感参数：写死的三个数，范围合法")
    p = bridge.PRESET_PRECISE_POINTER
    lo, hi = custom_mode.POINTER_RANGE["speed"]
    check("初始速度在范围内", lo <= p["speed"] <= hi, p)
    check("最终速度在范围内",
          custom_mode.POINTER_RANGE["speed_max"][0] <= p["speed_max"]
          <= custom_mode.POINTER_RANGE["speed_max"][1], p)
    check("加速时间在范围内",
          custom_mode.POINTER_RANGE["accel_ms"][0] <= p["accel_ms"]
          <= custom_mode.POINTER_RANGE["accel_ms"][1], p)
    norm = custom_mode.normalize_pointer(p)
    check("过一遍规整后一字不改", norm == p, norm)

    print("[4] 现场转换：整页搬成自定义页能表达的动作")
    bridge.CFG = types.SimpleNamespace(voice=True, ok_mode="alt-tab")
    got = bridge.preset_copy_bindings("precise")
    check("有结果", isinstance(got, dict) and bool(got.get("bindings")), got)
    b = got["bindings"] if got else {}
    check("搬了 10 条（表里 9 颗 + OK）", len(b) >= 9, sorted(b))
    check("方向键搬成 mouse_move",
          [a for a in b.get("vk:0x26", {}).get("actions", [])][0].get("direction")
          == "up", b.get("vk:0x26"))
    check("PgUp 搬成滚轮",
          b.get("vk:0x21", {}).get("actions", [{}])[0].get("kind") == "wheel",
          b.get("vk:0x21"))
    check("返回键搬成 Esc",
          b.get("vk:0xA6", {}).get("actions", [{}])[0].get("vk") == bridge.VK_ESCAPE,
          b.get("vk:0xA6"))
    check("OK 搬成左键",
          b.get("consumer:0x41", {}).get("actions", [{}])[0].get("button") == "left",
          b.get("consumer:0x41"))
    check("麦克风搬成语音",
          b.get("consumer:0xCF", {}).get("actions", [{}])[0].get("kind") == "voice",
          b.get("consumer:0xCF"))

    print("[5] 复制到本页：含手感参数、开关不搬")
    cfg = custom_mode.normalize_config({
        "schema": 2, "pages": [{"bindings": {}, "enabled": False},
                               {"bindings": {}, "enabled": True}]})
    plan = custom_mode.copy_plan(cfg, 0, "precise", preset=got)
    check("计划里有 4 个移动键",
          sum(1 for a in plan["bindings"].values()
              if a["actions"][0].get("kind") == "mouse_move") == 4,
          list(plan["bindings"]))
    check("手感参数跟着过来",
          (plan.get("pointer") or {}).get("speed") == p["speed"], plan.get("pointer"))
    copied, _summ = custom_mode.copy_page(cfg, 0, "precise", preset=got)
    check("落库后页 1 有移动动作",
          any(a.get("kind") == "mouse_move"
              for e in copied["pages"][0]["bindings"].values()
              for a in e.get("actions") or []), sorted(copied["pages"][0]["bindings"]))
    check("页 1 的开关没被打开", copied["pages"][0]["enabled"] is False,
          copied["pages"][0]["enabled"])
    check("页 2 不受影响", copied["pages"][1]["bindings"] == {}, copied["pages"][1])

    print("[6] 执行层取手感参数：不串到自定义页")
    bridge.KEY_MODE = "precise"
    check("精准鼠标用内置参数",
          bridge.pointer_params_now() == p, bridge.pointer_params_now())
    bridge.CUSTOM_CFG = custom_mode.normalize_config({
        "schema": 2, "pages": [
            {"bindings": {}, "pointer": {"speed": 33, "speed_max": 66}},
            {"bindings": {}}]})
    bridge.KEY_MODE = "custom1"
    got2 = bridge.pointer_params_now()
    check("自定义页用自己的页面参数",
          got2["speed"] == 33 and got2["speed_max"] == 66, got2)
    bridge.KEY_MODE = "edit"
    got3 = bridge.pointer_params_now()
    check("其它固定模式给默认值，不借用页 1 的速度",
          got3 == custom_mode.POINTER_DEFAULTS, got3)

    print("")
    print("通过 %d 项，失败 %d 项" % (ok_count, len(fail)))
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
