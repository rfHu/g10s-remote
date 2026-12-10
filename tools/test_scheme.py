"""方案导出 / 导入 / 撤销的自测（不碰真实配置）。

把 APPDATA 指到临时目录再 import custom_mode，跑多少次都不会动
%APPDATA%\\G10S-Remote 里用户的真配置。

用法：python tools/test_scheme.py
"""
import base64
import hashlib
import http.client
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="g10s-scheme-")
os.environ["APPDATA"] = TMP
sys.path.insert(0, ROOT)

import custom_mode  # noqa: E402  必须在 APPDATA 改完之后导入

TOKEN = "testtoken"
PORT = 0
ok_count = 0
fail = []
saved_calls = []


def check(name, cond, detail=""):
    global ok_count
    if cond:
        ok_count += 1
        print("  ok   %s" % name)
    else:
        fail.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


def req(path, method="GET", body=None, raw=None, headers=None):
    import urllib.error
    import urllib.request
    url = "http://127.0.0.1:%d%s" % (PORT, path)
    h = {"X-G10S-Token": TOKEN}
    if headers:
        h.update(headers)
    data = None
    if raw is not None:
        data = raw
    elif body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    r = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def actions_of(binding):
    """只比动作本身：label / mods / vk 是派生字段，不算差异。"""
    return [{k: v for k, v in a.items() if k in ("kind", "mods", "vk", "delta", "button")}
            for a in binding.get("actions", [])]


def bindings_sig(page):
    return {k: (actions_of(v), v.get("note") or "")
            for k, v in (page.get("bindings") or {}).items()}


def jget(body):
    try:
        return json.loads(body)
    except ValueError:
        return {}


def main():
    global PORT
    tmp_help = os.path.join(TMP, "help.html")
    with open(tmp_help, "w", encoding="utf-8") as f:
        f.write("<html>{{SESSION_TOKEN}}</html>")

    srv = custom_mode.ControlServer(
        tmp_help, on_event=lambda m: None, on_set_mode=lambda m: True,
        on_get_mode=lambda: "edit", port=0, token=TOKEN,
        on_config_saved=lambda cfg: saved_calls.append(cfg))
    srv.start()
    PORT = srv.port
    print("测试目录 %s  端口 %d" % (TMP, PORT))

    png = open(os.path.join(ROOT, "app-preview-custom2.png"), "rb").read()
    jpg = open(os.path.join(ROOT, "assets", "remote-crop.jpg"), "rb").read()
    ico = open(os.path.join(ROOT, "app-custom-1.ico"), "rb").read()

    print("[1] 准备页 1：6 条绑定（含备注）+ 自定义图标")
    cfg = custom_mode.load_config()
    cfg["pages"][0]["name"] = "白板模式"
    cfg["pages"][0]["enabled"] = True
    cfg["pages"][1]["name"] = "股市模式"
    cfg["pages"][1]["enabled"] = False
    cfg["pages"][0]["bindings"] = {
        "vk:0x22": {"actions": [{"kind": "wheel", "mods": [17], "delta": 120}], "note": "缩放"},
        "vk:0x21": {"actions": [{"kind": "key", "mods": [17], "vk": 0x5A}], "note": "撤销"},
        "vk:0x5D": {"actions": [{"kind": "key", "mods": [], "vk": 0x0D}], "note": ""},
        "consumer:0xCF": {"actions": [{"kind": "voice", "mods": [17], "vk": 0x5B}], "note": "语音"},
        "vk:0x26": {"actions": [{"kind": "button", "mods": [], "button": "left"}], "note": ""},
        "vk:0x28": {"actions": [{"kind": "key", "mods": [17, 16], "vk": 0x74}], "note": "新建标签"},
    }
    code, body = req("/api/config", "POST", {"config": cfg})
    check("保存配置 200", code == 200, code)
    code, body = req("/api/icon?page=1", "POST", raw=png,
                     headers={"Content-Type": "application/octet-stream"})
    check("上传图标 200", code == 200, code)

    print("[2] 导出页 1")
    code, body = req("/api/scheme/export?page=1")
    j = jget(body)
    check("导出 200", code == 200, body[:120])
    scheme = j.get("scheme") or {}
    check("format/version", scheme.get("format") == "g10s-scheme"
          and scheme.get("format_version") == 1, scheme.get("format"))
    check("文件名是 .g10s.json", str(j.get("filename")).endswith(".g10s.json"),
          j.get("filename"))
    check("不带 page 字段", "page" not in scheme, list(scheme))
    check("不带 page 字段（bindings 里也没有）",
          all("page" not in b for b in scheme.get("bindings", {}).values()))
    check("6 条绑定", len(scheme.get("bindings") or {}) == 6,
          len(scheme.get("bindings") or {}))
    check("不写 label", all("label" not in a
                            for b in scheme["bindings"].values() for a in b["actions"]))
    check("备注带过来了",
          scheme["bindings"]["vk:0x22"]["note"] == "缩放",
          scheme["bindings"]["vk:0x22"].get("note"))
    icon = scheme.get("icon") or {}
    check("图标内嵌", bool(icon.get("data")), icon.keys())
    raw_icon = base64.b64decode(icon.get("data") or "")
    check("图标 sha256 对得上",
          hashlib.sha256(raw_icon).hexdigest() == icon.get("sha256"))
    check("小 PNG 原样带走（字节相同）", raw_icon == png, len(raw_icon))
    check("导出文件 < 800 KB", len(json.dumps(scheme)) < 800 * 1024,
          len(json.dumps(scheme)))

    print("[3] 导入到页 2")
    before = custom_mode.load_config()
    code, body = req("/api/scheme/import?page=2", "POST", raw=json.dumps(scheme).encode(),
                     headers={"Content-Type": "application/json"})
    j = jget(body)
    check("导入 200", code == 200, body[:160])
    cfg2 = j.get("config") or {}
    # 方案名跟着文件走，但两页不许同名：页 1 已叫「白板模式」，导进页 2 会自动加后缀
    check("摘要带自动改后的名字", j.get("summary", {}).get("name") == "白板模式2"
          and j.get("summary", {}).get("count") == 6, j.get("summary"))
    check("页 2 绑定与页 1 一致",
          bindings_sig(cfg2["pages"][1]) == bindings_sig(before["pages"][0]))
    check("页 2 名字跟着来（撞名加后缀）", cfg2["pages"][1]["name"] == "白板模式2",
          cfg2["pages"][1]["name"])
    check("页 2 图标落盘", cfg2["pages"][1]["icon"] == "page-2.png",
          cfg2["pages"][1]["icon"])
    check("页 2 图标字节一致",
          open(os.path.join(custom_mode.ICON_DIR, "page-2.png"), "rb").read() == png)
    check("页 2 开关没被改（仍关）", cfg2["pages"][1]["enabled"] is False)
    check("页 1 一个字节没动", bindings_sig(cfg2["pages"][0]) == bindings_sig(before["pages"][0]))
    check("备份文件已生成", os.path.exists(custom_mode.BACKUP_PATH))
    check("on_config_saved 被调用", len(saved_calls) >= 1, len(saved_calls))

    print("[4] 往返：页 2 再导回页 1")
    code, body = req("/api/scheme/export?page=2")
    scheme2 = jget(body).get("scheme") or {}
    check("页 2 导出成功", code == 200 and len(scheme2.get("bindings") or {}) == 6, code)
    code, body = req("/api/scheme/import?page=1", "POST", raw=json.dumps(scheme2).encode(),
                     headers={"Content-Type": "application/json"})
    cfg3 = jget(body).get("config") or {}
    check("导回页 1 后内容不变",
          bindings_sig(cfg3["pages"][0]) == bindings_sig(before["pages"][0]))
    check("往返后页 1 图标仍在", cfg3["pages"][0]["icon"] == "page-1.png",
          cfg3["pages"][0]["icon"])

    print("[5] 名字冲突自动加后缀")
    conflict = json.loads(json.dumps(scheme))
    conflict["name"] = "股市模式"          # 与页 2 现在同名（页 2 此刻叫白板模式）
    custom_mode.save_config({"schema": 2, "pages": [
        {"name": "白板模式", "enabled": True, "bindings": {}},
        {"name": "股市模式", "enabled": False, "bindings": {}}]})
    code, body = req("/api/scheme/import?page=1", "POST", raw=json.dumps(conflict).encode(),
                     headers={"Content-Type": "application/json"})
    cfg4 = jget(body).get("config") or {}
    check("撞名导入 200", code == 200, body[:120])
    check("自动改名且 8 字内",
          cfg4["pages"][0]["name"] == "股市模式2" and len(cfg4["pages"][0]["name"]) <= 8,
          cfg4["pages"][0]["name"])
    check("另一页没被改", cfg4["pages"][1]["name"] == "股市模式")

    print("[6] 三种图片格式都能导入")
    for kind, data in (("png", png), ("jpg", jpg), ("ico", ico)):
        one = json.loads(json.dumps(scheme))
        one["icon"] = {"mime": "image/png", "size": len(data),
                       "sha256": hashlib.sha256(data).hexdigest(),
                       "data": base64.b64encode(data).decode()}
        code, body = req("/api/scheme/import?page=2", "POST", raw=json.dumps(one).encode(),
                         headers={"Content-Type": "application/json"})
        j = jget(body)
        name = (j.get("config", {}).get("pages") or [{}, {}])[1].get("icon")
        check("%s 导入 200 且落盘为 page-2.%s" % (kind, kind),
              code == 200 and name == "page-2.%s" % kind, (code, name))

    print("[7] 坏文件：配置一字不动")
    snap = custom_mode.load_config()
    code, body = req("/api/scheme/import?page=2", "POST", raw=b'{"format":"g10s-sch',
                     headers={"Content-Type": "application/json"})
    check("截断 JSON 400", code == 400 and "方案文件" in jget(body).get("error", ""),
          (code, body[:80]))
    code, body = req("/api/scheme/import?page=2", "POST", raw=b'{"format":"other"}',
                     headers={"Content-Type": "application/json"})
    check("format 不对 400", code == 400, body[:80])
    fut = json.loads(json.dumps(scheme))
    fut["format_version"] = 2
    code, body = req("/api/scheme/import?page=2", "POST", raw=json.dumps(fut).encode(),
                     headers={"Content-Type": "application/json"})
    check("更高版本 400 且提示升级",
          code == 400 and "升级" in jget(body).get("error", ""), body[:80])
    check("以上三次都没动配置",
          bindings_sig(custom_mode.load_config()["pages"][1])
          == bindings_sig(snap["pages"][1]))

    print("[7b] 缺 format_version 的手改文件按第 1 版读")
    old = json.loads(json.dumps(scheme))
    old.pop("format_version", None)
    old["name"] = "手改版本"
    code, body = req("/api/scheme/import?page=2", "POST", raw=json.dumps(old).encode(),
                     headers={"Content-Type": "application/json"})
    o2 = (jget(body).get("config") or {}).get("pages", [{}, {}])[1]
    check("缺字段仍 200", code == 200, body[:120])
    check("内容照导（6 条）", len(o2.get("bindings") or {}) == 6,
          len(o2.get("bindings") or {}))

    print("[8] 内容越界：坏源键/未知动作被保留但不执行，坏字段丢弃")
    weird = json.loads(json.dumps(scheme))
    weird["bindings"]["vk:0x9999"] = {"actions": [{"kind": "key", "mods": [], "vk": 65}]}
    weird["bindings"]["vk:0x26"]["actions"] = [{"kind": "what", "mods": []}]
    weird["bindings"]["vk:0x5D"]["note"] = "长" * 300
    code, body = req("/api/scheme/import?page=2", "POST", raw=json.dumps(weird).encode(),
                     headers={"Content-Type": "application/json"})
    jw = jget(body)
    p2 = (jw.get("config") or {}).get("pages", [{}, {}])[1]
    check("越界导入 200", code == 200, body[:120])
    check("坏源键不进执行视图", "vk:0x9999" not in p2["bindings"], list(p2["bindings"]))
    check("坏源键原样保留", "vk:0x9999" in (p2.get("unrecognized") or {}).get("bindings", {}),
          list((p2.get("unrecognized") or {}).get("bindings", {})))
    check("未知动作不进执行视图（该键整条消失）", "vk:0x26" not in p2["bindings"],
          list(p2["bindings"]))
    check("未知动作原样保留",
          (p2.get("unrecognized") or {}).get("actions", {}).get("vk:0x26")
          == [{"kind": "what", "mods": []}],
          (p2.get("unrecognized") or {}).get("actions"))
    check("摘要报了保留条数", (jw.get("summary") or {}).get("future") == 2,
          jw.get("summary"))
    check("备注截到 80 字",
          len(p2["bindings"].get("vk:0x5D", {}).get("note", "")) == 80,
          len(p2["bindings"].get("vk:0x5D", {}).get("note", "")))

    print("[9] 图标校验 / 超限")
    bad = json.loads(json.dumps(scheme))
    bad["icon"]["sha256"] = "0" * 64
    code, body = req("/api/scheme/import?page=2", "POST", raw=json.dumps(bad).encode(),
                     headers={"Content-Type": "application/json"})
    j = jget(body)
    check("sha256 不匹配仍导入成功", code == 200, body[:120])
    check("只丢图标", j.get("summary", {}).get("icon") is False
          and "图标" in (j.get("summary", {}).get("note") or ""), j.get("summary"))
    check("其余按键仍在（这份文件本身是 6 条）",
          len(j["config"]["pages"][1]["bindings"]) == 6,
          len(j["config"]["pages"][1]["bindings"]))
    big = json.loads(json.dumps(scheme))
    big_data = b"\x89PNG\r\n\x1a\n" + b"0" * (2 * 1024 * 1024 + 10)
    big["icon"] = {"sha256": hashlib.sha256(big_data).hexdigest(),
                   "data": base64.b64encode(big_data).decode()}
    snap2 = custom_mode.load_config()
    code, body = req("/api/scheme/import?page=2", "POST", raw=json.dumps(big).encode(),
                     headers={"Content-Type": "application/json"})
    check("图标超 2 MB 拒绝整份 400",
          code == 400 and "2 MB" in jget(body).get("error", ""), (code, body[:90]))
    check("此时配置未变",
          bindings_sig(custom_mode.load_config()["pages"][1]) == bindings_sig(snap2["pages"][1]))

    print("[10] 空方案 / 无图标 / 无名字")
    empty = {"format": "g10s-scheme", "format_version": 1, "bindings": {}}
    code, body = req("/api/scheme/import?page=2", "POST", raw=json.dumps(empty).encode(),
                     headers={"Content-Type": "application/json"})
    j = jget(body)
    check("空方案 200", code == 200, body[:120])
    check("页 2 被清空", j["config"]["pages"][1]["bindings"] == {})
    check("空名字用「导入的方案」", j["config"]["pages"][1]["name"] == "导入的方案",
          j["config"]["pages"][1]["name"])
    check("无图标则恢复默认", j["config"]["pages"][1]["icon"] == "",
          j["config"]["pages"][1]["icon"])
    check("默认图标时旧文件已删",
          not os.path.exists(os.path.join(custom_mode.ICON_DIR, "page-2.png")))

    print("[11] 撤销")
    custom_mode.save_config({"schema": 2, "pages": [
        {"name": "白板模式", "enabled": True, "icon": "", "bindings":
            {"vk:0x22": {"actions": [{"kind": "key", "mods": [17], "vk": 90}], "note": "甲"}}},
        {"name": "股市模式", "enabled": False, "icon": "", "bindings": {}}]})
    req("/api/icon?page=1", "POST", raw=png,
        headers={"Content-Type": "application/octet-stream"})
    before11 = custom_mode.load_config()
    code, body = req("/api/scheme/import?page=1", "POST", raw=json.dumps(scheme).encode(),
                     headers={"Content-Type": "application/json"})
    check("导入前快照已存", code == 200 and 0 in srv._undo, code)
    check("导入后确实变了", len(custom_mode.load_config()["pages"][0]["bindings"]) == 6)
    code, body = req("/api/scheme/undo?page=1", "POST", {})
    j = jget(body)
    check("撤销 200", code == 200, body[:120])
    check("撤销后绑定回到导入前",
          bindings_sig(j["config"]["pages"][0]) == bindings_sig(before11["pages"][0]))
    check("撤销后名字回到导入前", j["config"]["pages"][0]["name"] == "白板模式")
    check("撤销后图标字节一致",
          open(os.path.join(custom_mode.ICON_DIR, "page-1.png"), "rb").read() == png)
    code, body = req("/api/scheme/undo?page=1", "POST", {})
    check("再撤一次 400", code == 400 and "没有可撤销" in jget(body).get("error", ""),
          (code, body[:80]))
    # 只回一层：导两次后撤销应回到第一次导入后的状态
    req("/api/scheme/import?page=1", "POST", raw=json.dumps(empty).encode(),
        headers={"Content-Type": "application/json"})
    req("/api/scheme/import?page=1", "POST", raw=json.dumps(scheme).encode(),
        headers={"Content-Type": "application/json"})
    code, body = req("/api/scheme/undo?page=1", "POST", {})
    after = (jget(body).get("config") or {}).get("pages", [{}])[0]
    check("只回一层（回到第一次导入的空白页）", after.get("bindings") == {},
          len(after.get("bindings") or {}))

    print("[12] 8 MB 以上的 body：413，且同一连接的下一个请求不受污染")
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    payload = b"x" * (9 * 1024 * 1024)
    conn.request("POST", "/api/scheme/import?page=2&t=" + TOKEN, body=payload,
                 headers={"X-G10S-Token": TOKEN, "Content-Type": "application/json",
                          "Content-Length": str(len(payload))})
    r = conn.getresponse()
    r.read()
    check("超大 body 413", r.status == 413, r.status)
    conn.request("GET", "/api/config?t=" + TOKEN, headers={"X-G10S-Token": TOKEN})
    r2 = conn.getresponse()
    ok_json = False
    try:
        ok_json = json.loads(r2.read()).get("ok") is True
    except ValueError:
        pass
    check("同连接下一个请求正常", r2.status == 200 and ok_json, r2.status)
    conn.close()

    print("[13] 文件名与路径安全")
    check("非法字符被替换", "/" not in custom_mode.scheme_filename("a/b:c"),
          custom_mode.scheme_filename("a/b:c"))
    check("空名字有兜底",
          custom_mode.scheme_filename("")
          == "G10S 方案-%s.g10s.json" % custom_mode.PLATFORM_TAG,
          custom_mode.scheme_filename(""))
    check("文件名带平台后缀",
          custom_mode.scheme_filename("白板模式")
          == "白板模式-%s.g10s.json" % custom_mode.PLATFORM_TAG,
          custom_mode.scheme_filename("白板模式"))

    print("[14] 版本兼容：未知条目保留 / 改过即弃 / 导出一并带走")
    # 一份「更新版本」才有的配置：未知动作 + 未知源键 + 一条坏字段
    newer = {"schema": 2, "pages": [
        {"name": "白板模式", "enabled": True, "bindings": {
            "vk:0x21": {"actions": [
                {"kind": "key", "mods": [17], "vk": 90},
                {"kind": "mouse_move", "direction": "up"}], "note": "撤销"},
            "vk:0x9999": {"actions": [{"kind": "key", "mods": [], "vk": 65}], "note": "未来键"},
            "vk:0x22": {"actions": [{"kind": "key", "mods": [], "vk": "abc"}]},
        }},
        {"name": "股市模式", "enabled": False, "bindings": {}}]}
    rep = {}
    c_n = custom_mode.save_config(newer, rep)
    p1 = c_n["pages"][0]
    check("未知动作进 unrecognized",
          "vk:0x21" in (p1.get("unrecognized") or {}).get("actions", {}), p1.get("unrecognized"))
    check("未知源键进 unrecognized",
          "vk:0x9999" in (p1.get("unrecognized") or {}).get("bindings", {}))
    check("坏字段计为丢弃", rep.get("dropped") == 1, rep)
    check("保留条数 = 2", rep.get("future") == 2, rep)

    # 说明页保存：只提交它渲染得出的动作，备注改了 → 未知动作必须还在。
    # 这里走真实接口，提交的 config 就是说明页会把 GET 拿到的那份原样带回的形状。
    ui = json.loads(json.dumps(c_n))
    ui["pages"][0]["bindings"] = {"vk:0x21": {
        "actions": [{"kind": "key", "mods": [17], "vk": 90}], "note": "改了备注"}}
    ui["pages"][0]["enabled"] = True
    code, body = req("/api/config", "POST", {"config": ui})
    j_ui = jget(body)
    c_ui = j_ui.get("config") or {}
    check("说明页保存 200", code == 200, body[:120])
    check("接口回了统计", (j_ui.get("report") or {}).get("future") == 2, j_ui.get("report"))
    check("说明页保存后备注生效",
          c_ui["pages"][0]["bindings"]["vk:0x21"]["note"] == "改了备注")
    check("说明页保存后未知动作仍在",
          any(a.get("kind") == "mouse_move"
              for a in (c_ui["pages"][0].get("unrecognized") or {})
              .get("actions", {}).get("vk:0x21", [])),
          (c_ui["pages"][0].get("unrecognized") or {}).get("actions"))
    check("未知源键也还在（这一轮没碰它）",
          "vk:0x9999" in (c_ui["pages"][0].get("unrecognized") or {}).get("bindings", {}))

    # 用户改同一个键 → 未知动作随之作废，且报给前端
    ui2 = json.loads(json.dumps(c_ui))
    ui2["pages"][0]["bindings"]["vk:0x21"] = {
        "actions": [{"kind": "key", "mods": [], "vk": 88}], "note": ""}
    rep3 = {}
    c_edit = custom_mode.save_config(ui2, rep3)
    check("改该键后未知动作作废",
          "vk:0x21" not in (c_edit["pages"][0].get("unrecognized") or {}).get("actions", {}),
          (c_edit["pages"][0].get("unrecognized") or {}).get("actions"))
    check("作废条数报出来", rep3.get("replaced") == 1, rep3)
    check("未知源键不受影响（没动它）",
          "vk:0x9999" in (c_edit["pages"][0].get("unrecognized") or {}).get("bindings", {}))

    # 导出：未知条目一起走，文件里不出现内部字段，平台字段写上
    fresh_n = custom_mode.save_config(newer)
    ex = custom_mode.export_scheme(fresh_n, 0)
    check("导出带 platform", ex.get("platform") == custom_mode.PLATFORM_NAME, ex.get("platform"))
    check("导出文件里没有 unrecognized",
          "unrecognized" not in json.dumps(ex, ensure_ascii=False))
    check("未知源键被带出去", "vk:0x9999" in ex["bindings"], list(ex["bindings"]))
    check("未知动作被带出去",
          any(a.get("kind") == "mouse_move" for a in ex["bindings"]["vk:0x21"]["actions"]),
          ex["bindings"]["vk:0x21"]["actions"])

    # 再导入回来 → 语义等价（往返不变性）
    code, body = req("/api/scheme/import?page=2", "POST", raw=json.dumps(ex).encode(),
                     headers={"Content-Type": "application/json"})
    back = (jget(body).get("config") or {}).get("pages", [{}, {}])[1]
    check("往返后执行视图一致",
          bindings_sig(back) == bindings_sig(fresh_n["pages"][0]))
    check("往返后未知条目仍在",
          "vk:0x9999" in (back.get("unrecognized") or {}).get("bindings", {})
          and any(a.get("kind") == "mouse_move"
                  for a in (back.get("unrecognized") or {})
                  .get("actions", {}).get("vk:0x21", [])),
          back.get("unrecognized"))

    # 平台不同：只提示、不拒绝
    other = json.loads(json.dumps(ex))
    other["platform"] = "macos"
    code, body = req("/api/scheme/import?page=2", "POST", raw=json.dumps(other).encode(),
                     headers={"Content-Type": "application/json"})
    jo = jget(body)
    check("跨平台导入不拒绝", code == 200, body[:120])
    check("跨平台导入给了提示",
          "macos" in ((jo.get("summary") or {}).get("platform_note") or ""),
          jo.get("summary"))

    srv.stop()
    print()
    print("通过 %d 项，失败 %d 项" % (ok_count, len(fail)))
    for f in fail:
        print("  - " + f)
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
