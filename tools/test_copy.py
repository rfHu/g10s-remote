"""「复制到本页」的自测（不碰真实配置）。

三件事各自验证：
  · 自定义页 → 自定义页：整份搬（bindings / 备注 / 图标 / 保留项），开关不搬
  · 固定模式 → 自定义页：只搬「程序接管过」的，其余留给原生（native 清单）
  · bridge 那一侧的现场转换：tuple 映射表 → 动作字典（唯一来源，不另抄对照表）

用法：python tools/test_copy.py
"""
import json
import os
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="g10s-copy-")
os.environ["APPDATA"] = TMP
sys.path.insert(0, ROOT)

import custom_mode  # noqa: E402  必须在 APPDATA 改完之后导入

TOKEN = "testtoken"
PORT = 0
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


def req(path, method="GET", body=None):
    import urllib.error
    import urllib.request
    url = "http://127.0.0.1:%d%s" % (PORT, path)
    h = {"X-G10S-Token": TOKEN}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def jget(body):
    try:
        return json.loads(body)
    except ValueError:
        return {}


def sig(page):
    """只比动作本身：label / mods 是派生字段，不算差异。"""
    return {k: ([{kk: a.get(kk) for kk in ("kind", "mods", "vk", "delta", "button")}
                 for a in (v.get("actions") or [])], v.get("note") or "")
            for k, v in (page.get("bindings") or {}).items()}


def key(mods, vk):
    return custom_mode.normalize_action({"kind": "key", "mods": mods, "vk": vk})


def fake_preset(mode):
    """替身：内容和 bridge 现场生成的一致，只是不依赖真实运行状态。"""
    if mode != "edit":
        return {"bindings": {}, "notes": []}
    return {"bindings": {
        "vk:0x5D": {"actions": [key([], 0x0D)], "note": ""},
        "vk:0xB3": {"actions": [key([0x11], 0x4E)], "note": ""},
        "vk:0xAC": {"actions": [custom_mode.normalize_action(
            {"kind": "button", "button": "right"})], "note": ""},
        "consumer:0xCF": {"actions": [custom_mode.normalize_action(
            {"kind": "voice", "mods": [0x11], "vk": 0x5B})], "note": ""},
    }, "notes": ["OK 键只复制为「按一次 Alt+Tab」"]}


def main():
    global PORT
    tmp_help = os.path.join(TMP, "help.html")
    with open(tmp_help, "w", encoding="utf-8") as f:
        f.write("<html>{{SESSION_TOKEN}}</html>")

    srv = custom_mode.ControlServer(
        tmp_help, on_event=lambda m: None, on_set_mode=lambda m: True,
        on_get_mode=lambda: "edit", on_preset_copy=fake_preset,
        port=0, token=TOKEN)
    srv.start()
    PORT = srv.port
    print("测试目录 %s  端口 %d" % (TMP, PORT))

    png = open(os.path.join(ROOT, "app-preview-custom2.png"), "rb").read()

    print("[1] 准备页 1：3 条绑定 + 备注 + 自定义图标")
    cfg = custom_mode.load_config()
    cfg["pages"][0]["name"] = "白板模式"
    cfg["pages"][0]["enabled"] = True
    cfg["pages"][0]["bindings"] = {
        "vk:0xB3": {"actions": [key([0x11], 0x4E)], "note": "新建对话"},
        "vk:0xAC": {"actions": [custom_mode.normalize_action(
            {"kind": "button", "button": "right"})], "note": "右键"},
        "vk:0x21": {"actions": [custom_mode.normalize_action(
            {"kind": "wheel", "delta": 120})], "note": ""},
    }
    cfg["pages"][1]["enabled"] = False
    cfg = custom_mode.save_config(cfg)
    custom_mode.save_page_icon(0, png)
    cfg = custom_mode.load_config()
    cfg["pages"][0]["icon"] = "page-1.png"
    cfg = custom_mode.save_config(cfg)

    print("[2] 预览：数字、逐条映射、名字")
    code, body = req("/api/page/copy/preview?page=2&from=page")
    j = jget(body)
    plan = j.get("plan") or {}
    check("预览 200", code == 200, body[:120])
    check("目标页现有 0 条", plan.get("old_count") == 0, plan.get("old_count"))
    check("来源 3 条", plan.get("count") == 3, plan.get("count"))
    # label 只放名字，说明页统一加「」包裹（叠两层会变成「自定义页「白板模式」」）
    check("来源标签就是页名", plan.get("label") == "白板模式", plan.get("label"))
    # 另一页已经叫「白板模式」，撞名照导入那套规则加后缀
    check("页名会被复制（撞名加后缀）", plan.get("name") == "白板模式2", plan.get("name"))
    check("图标会一起过来", (plan.get("icon") or {}).get("copy") is True, plan.get("icon"))

    print("[3] 页面 → 页面：整份覆盖")
    code, body = req("/api/page/copy", "POST", {"page": 2, "from": "page"})
    j = jget(body)
    check("复制 200", code == 200, body[:160])
    after = custom_mode.load_config()
    check("bindings 一致", sig(after["pages"][1]) == sig(after["pages"][0]),
          sig(after["pages"][1]))
    check("页名带过来", after["pages"][1]["name"] == "白板模式2",
          after["pages"][1]["name"])
    check("开关没被复制（目标页仍关）", after["pages"][1]["enabled"] is False)
    check("图标文件换了", after["pages"][1]["icon"] == "page-2.png",
          after["pages"][1]["icon"])
    check("图标字节一致",
          open(os.path.join(custom_mode.ICON_DIR, "page-2.png"), "rb").read() == png)

    print("[4] 撤销回到复制前")
    code, body = req("/api/scheme/undo?page=2", "POST", {})
    check("撤销 200", code == 200, body[:120])
    back = custom_mode.load_config()
    check("目标页清回原样", back["pages"][1]["bindings"] == {}, back["pages"][1]["bindings"])
    check("图标也回到默认", back["pages"][1]["icon"] == "", back["pages"][1]["icon"])
    check("源页没被动", sig(back["pages"][0]) == sig(cfg["pages"][0]))

    print("[5] 出厂名不带过去（否则会得到「自定义 12」这种名字）")
    cfg = custom_mode.load_config()
    cfg["pages"][0]["name"] = custom_mode.DEFAULT_PAGE_NAMES[0]
    custom_mode.save_config(cfg)
    code, body = req("/api/page/copy/preview?page=2&from=page")
    plan = jget(body).get("plan") or {}
    check("目标页保留自己的出厂名", plan.get("name") == custom_mode.DEFAULT_PAGE_NAMES[1],
          plan.get("name"))

    print("[6] 保留项（unrecognized）一起搬")
    cfg = custom_mode.load_config()
    cfg["pages"][0]["name"] = "白板模式"
    ahead = cfg["pages"][0]
    ahead["unrecognized"] = {
        "bindings": {"vk:0x9999": {"actions": [key([], 0x41)], "note": ""}},
        "actions": {"vk:0xB3": [
            {"kind": "key", "mods": [0x11], "vk": 0x4E},
            {"kind": "mouse_move", "direction": "up"}]},
    }
    custom_mode.save_config(cfg)
    code, body = req("/api/page/copy", "POST", {"page": 2, "from": "page"})
    after = custom_mode.load_config()
    u = after["pages"][1].get("unrecognized") or {}
    check("未知源键跟着搬", "vk:0x9999" in (u.get("bindings") or {}), u.get("bindings"))
    check("未知动作跟着搬",
          any(a.get("kind") == "mouse_move"
              for a in (u.get("actions") or {}).get("vk:0xB3", [])),
          u.get("actions"))
    check("执行视图里没有未知源键", "vk:0x9999" not in after["pages"][1]["bindings"])

    print("[7] 固定模式 → 自定义页：只搬程序接管过的")
    code, body = req("/api/page/copy/preview?page=1&from=edit")
    plan = jget(body).get("plan") or {}
    check("预览 200", code == 200, body[:120])
    check("4 条过来", plan.get("count") == 4, plan.get("count"))
    labels = [i.get("source") for i in (plan.get("items") or [])]
    check("逐条映射按遥控器顺序",
          labels == ["播放", "返回（长按）", "灯泡", "麦克风"], labels)
    acts = [i.get("action") for i in (plan.get("items") or [])]
    check("播放 → Ctrl+N", acts and acts[0] == "Ctrl+N", acts)
    check("返回长按 → 鼠标右键", len(acts) > 1 and acts[1] == "鼠标右键", acts)
    check("降级说明带过来", any("Alt+Tab" in n for n in (plan.get("notes") or [])),
          plan.get("notes"))
    native = plan.get("native") or []
    check("其余 12 颗键留在原生",
          len(native) == len(custom_mode.SOURCES) - 4, native)
    check("上/下在原生清单里", "上" in native and "下" in native, native)
    check("语音关掉时麦克风会在原生清单里（本例语音开着，故不在）",
          "麦克风" not in native, native)

    code, body = req("/api/page/copy", "POST", {"page": 1, "from": "edit"})
    check("复制 200", code == 200, body[:160])
    after = custom_mode.load_config()
    p1 = after["pages"][0]
    check("页名不变（固定模式没有页名）", p1["name"] == "白板模式", p1["name"])
    check("图标不变", p1["icon"] == "page-1.png", p1["icon"])
    check("4 条落盘", set(p1["bindings"]) == {"vk:0xB3", "vk:0xAC", "vk:0x5D",
                                              "consumer:0xCF"}, list(p1["bindings"]))
    check("播放是 Ctrl+N",
          p1["bindings"]["vk:0xB3"]["actions"][0].get("vk") == 0x4E)
    check("麦克风是语音",
          p1["bindings"]["consumer:0xCF"]["actions"][0].get("kind") == "voice")

    print("[8] 未知来源与缺 provider")
    code, body = req("/api/page/copy/preview?page=1&from=nope")
    check("未知来源 400", code == 400, code)
    check("错误文案可读", "来源" in (jget(body).get("error") or ""), jget(body))
    code, body = req("/api/page/copy", "POST", {"page": 1, "from": "page"})
    check("缺页码/坏来源不落盘", code in (200, 400), code)

    print("[9] bridge 现场转换：tuple 表 → 动作字典")
    import bridge  # noqa: E402  （APPDATA 已指向临时目录）
    bridge.CFG = types.SimpleNamespace(voice=True, ok_mode="alt-tab")
    tbl = bridge.KEY_ACTIONS_BY_MODE["edit"]
    tbl.clear()
    tbl[bridge.VK_APPS] = ("key", bridge.VK_RETURN, "灯泡键 → 回车")
    tbl[bridge.VK_MEDIA_PLAY_PAUSE] = ("chord", ((bridge.VK_CONTROL,), bridge.VK_N),
                                      "播放键 → Ctrl+N")
    tbl[bridge.VK_BROWSER_HOME] = ("right_click", None, "长按返回 → 鼠标右键")
    res = bridge.preset_copy_bindings("edit") or {}
    got = {k: v["actions"][0] for k, v in (res.get("bindings") or {}).items()}
    check("key → key",
          got.get("vk:0x5D", {}).get("kind") == "key"
          and got["vk:0x5D"].get("vk") == bridge.VK_RETURN, got.get("vk:0x5D"))
    check("chord → key + mods",
          got.get("vk:0xB3", {}).get("mods") == [bridge.VK_CONTROL]
          and got["vk:0xB3"].get("vk") == bridge.VK_N, got.get("vk:0xB3"))
    check("right_click → button right",
          got.get("vk:0xAC", {}).get("kind") == "button"
          and got["vk:0xAC"].get("button") == "right", got.get("vk:0xAC"))
    check("麦克风 → 语音 Ctrl+Win",
          got.get("consumer:0xCF", {}).get("kind") == "voice"
          and got["consumer:0xCF"].get("mods") == [bridge.VK_CONTROL],
          got.get("consumer:0xCF"))
    check("OK → Alt+Tab 并带降级说明",
          got.get("consumer:0x41", {}).get("vk") == bridge.VK_TAB
          and any("Alt+Tab" in n for n in (res.get("notes") or [])), res.get("notes"))

    print("[10] bridge：观看模式的上/下键变成滚轮；语音关掉则没有麦克风")
    wt = bridge.KEY_ACTIONS_BY_MODE["watch"]
    wt.clear()
    res = bridge.preset_copy_bindings("watch") or {}
    w = {k: v["actions"][0] for k, v in (res.get("bindings") or {}).items()}
    check("上 → 滚轮 +120", w.get("vk:0x26", {}).get("delta") == 120, w.get("vk:0x26"))
    check("下 → 滚轮 -120", w.get("vk:0x28", {}).get("delta") == -120, w.get("vk:0x28"))
    bridge.CFG = types.SimpleNamespace(voice=False, ok_mode="off")
    res = bridge.preset_copy_bindings("watch") or {}
    w = {k: v["actions"][0] for k, v in (res.get("bindings") or {}).items()}
    check("语音关：没有麦克风", "consumer:0xCF" not in w, list(w))
    check("OK 关：没有 OK，且有说明",
          "consumer:0x41" not in w and any("不处理" in n for n in (res.get("notes") or [])),
          res.get("notes"))
    bridge.CFG = None
    check("CFG 未就绪时返回 None", bridge.preset_copy_bindings("edit") is None)

    print("[11] 非固定模式不提供服务")
    bridge.CFG = types.SimpleNamespace(voice=True, ok_mode="alt-tab")
    check("custom1 没有现场映射", bridge.preset_copy_bindings("custom1") is None)

    srv.stop()
    print("\n通过 %d 项，失败 %d 项" % (ok_count, len(fail)))
    for f in fail:
        print("  ✗ %s" % f)
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
