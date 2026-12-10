"""两页配置与本机服务的自测（不碰真实配置）。

把 APPDATA 指到临时目录再 import custom_mode，所以跑多少次都不会动
%APPDATA%\\G10S-Remote 里用户的真配置。

用法：python tools/test_pages.py
"""
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="g10s-test-")
os.environ["APPDATA"] = TMP
sys.path.insert(0, ROOT)

import custom_mode  # noqa: E402  必须在 APPDATA 改完之后导入

PORT = 0
TOKEN = "testtoken"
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


def req(path, method="GET", body=None, raw=None, headers=None):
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
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Content-Type")


def main():
    global PORT
    tmp_help = os.path.join(TMP, "help.html")
    with open(tmp_help, "w", encoding="utf-8") as f:
        f.write("<html>{{SESSION_TOKEN}}</html>")

    srv = custom_mode.ControlServer(tmp_help, on_event=lambda m: None,
                                    on_set_mode=lambda m: True,
                                    on_get_mode=lambda: "edit",
                                    port=0, token=TOKEN)
    srv.start()
    PORT = srv.port
    print("测试目录 %s  端口 %d" % (TMP, PORT))

    print("[1] 默认配置是 schema 2 + 两页")
    code, body, _ = req("/api/config")
    cfg = json.loads(body)["config"]
    check("GET /api/config 200", code == 200, code)
    check("schema=2", cfg.get("schema") == 2, cfg.get("schema"))
    check("两页", len(cfg["pages"]) == 2, len(cfg["pages"]))
    check("页 1 默认关", cfg["pages"][0]["enabled"] is False)
    check("页 2 空白默认关",
          cfg["pages"][1]["enabled"] is False and cfg["pages"][1]["bindings"] == {})

    print("[2] 保存页面 1 的绑定，页面 2 不能受影响")
    cfg["pages"][0]["enabled"] = True
    cfg["pages"][0]["bindings"] = {
        "vk:0x22": {"actions": [{"kind": "key", "mods": [17], "vk": 90}], "note": "甲"}
    }
    cfg["pages"][1]["bindings"] = {
        "vk:0x21": {"actions": [{"kind": "key", "mods": [], "vk": 0x77}], "note": "乙"}
    }
    code, body, _ = req("/api/config", "POST", {"config": cfg})
    saved = json.loads(body)["config"]
    check("POST /api/config 200", code == 200, code)
    check("页 1 保留", "vk:0x22" in saved["pages"][0]["bindings"])
    check("页 2 保留", "vk:0x21" in saved["pages"][1]["bindings"])
    check("页 1 开关为开", saved["pages"][0]["enabled"] is True)
    check("落盘文件是 schema 2",
          json.load(open(custom_mode.CONFIG_PATH, encoding="utf-8")).get("schema") == 2)

    print("[2b] voice_focus 逃生字段要活过整份保存")
    check("默认是开", cfg.get("voice_focus") is True, cfg.get("voice_focus"))
    cfg["voice_focus"] = False
    code, body, _ = req("/api/config", "POST", {"config": cfg})
    check("提交 false 后仍是 false",
          json.loads(body)["config"].get("voice_focus") is False, body[:80])
    check("落盘也是 false",
          json.load(open(custom_mode.CONFIG_PATH, encoding="utf-8")).get("voice_focus") is False)
    check("voice_focus_enabled() 读到 false",
          custom_mode.voice_focus_enabled() is False)
    check("手写 null 按开处理（只认明确的 false）",
          custom_mode.voice_focus_enabled({"voice_focus": None}) is True)
    check("页 1 的绑定没被这个字段牵连",
          "vk:0x22" in custom_mode.load_config()["pages"][0]["bindings"])
    cfg["voice_focus"] = True
    code, body, _ = req("/api/config", "POST", {"config": cfg})
    check("改回 true 生效", custom_mode.voice_focus_enabled() is True)

    print("[2c] 不认识的页面级字段要原样留住（回滚旧版不丢）")
    ahead = json.loads(json.dumps(custom_mode.load_config()))
    # 用真正不认识的字段名举例：pointer 现在是认识的（鼠标移动的手感参数）
    ahead["pages"][0]["future_page_field"] = {"step": 3, "interval_ms": 16}
    code, body, _ = req("/api/config", "POST", {"config": ahead})
    j = json.loads(body)
    check("保存 200", code == 200, body[:80])
    p1 = j["config"]["pages"][0]
    check("未知页面字段进 unrecognized.page",
          (p1.get("unrecognized") or {}).get("page", {}).get("future_page_field")
          == {"step": 3, "interval_ms": 16}, p1.get("unrecognized"))
    check("不认识的字段不混进正常页面字段", "future_page_field" not in p1, list(p1))
    check("绑定没被牵连", "vk:0x22" in p1["bindings"], list(p1["bindings"]))
    # 说明页会把它连同 unrecognized 原样带回去，再存一次也不能丢
    again = json.loads(json.dumps(j["config"]))
    code, body, _ = req("/api/config", "POST", {"config": again})
    p1b = json.loads(body)["config"]["pages"][0]
    check("再存一次仍在",
          (p1b.get("unrecognized") or {}).get("page", {}).get("future_page_field") is not None,
          p1b.get("unrecognized"))
    # 到最后清掉，后面的用例按干净配置跑
    cleaned = json.loads(json.dumps(p1b))
    cleaned.pop("unrecognized", None)
    req("/api/config", "POST", {"config": {"schema": 2, "pages": [cleaned, j["config"]["pages"][1]]}})
    check("清掉后不再保留",
          "unrecognized" not in custom_mode.load_config()["pages"][0])

    print("[3] 改名")
    code, body, _ = req("/api/page/rename", "POST", {"page": 1, "name": "打游戏"})
    j = json.loads(body)
    check("正常改名 200", code == 200 and j.get("name") == "打游戏", body[:80])
    check("改名后页 1 名字", j["config"]["pages"][0]["name"] == "打游戏")
    code, body, _ = req("/api/page/rename", "POST", {"page": 2, "name": "打游戏"})
    check("重名被拒 400", code == 400 and "同名" in json.loads(body).get("error", ""), body[:80])
    code, body, _ = req("/api/page/rename", "POST", {"page": 2, "name": "一二三四五六七八九"})
    check("超长被拒 400", code == 400 and "8" in json.loads(body).get("error", ""), body[:80])
    code, body, _ = req("/api/page/rename", "POST", {"page": 2, "name": "   "})
    check("空名被拒 400", code == 400, body[:80])
    code, body, _ = req("/api/page/rename", "POST", {"page": 3, "name": "越界"})
    check("越界页被拒 400", code == 400, body[:80])

    print("[4] 图标上传 / 读取 / 恢复默认")
    png = open(os.path.join(ROOT, "app-preview-custom2.png"), "rb").read()
    code, body, _ = req("/api/icon?page=2", "POST", raw=png,
                        headers={"Content-Type": "application/octet-stream"})
    check("上传 png 200", code == 200, body[:80])
    name = json.loads(body)["icon"]
    check("文件名 page-2.png", name == "page-2.png", name)
    check("文件已落盘", os.path.exists(os.path.join(custom_mode.ICON_DIR, name)))
    code, data, ctype = req("/api/icon?page=2")
    check("读回同一张图", code == 200 and data == png, (code, len(data)))
    check("Content-Type 是 png", ctype == "image/png", ctype)
    code, body, _ = req("/api/icon?page=2", "POST", raw=b"not an image",
                        headers={"Content-Type": "application/octet-stream"})
    check("非法内容被拒 400", code == 400, body[:80])
    code, body, _ = req("/api/icon/reset", "POST", {"page": 2})
    check("恢复默认 200", code == 200, body[:80])
    check("配置里 icon 清空", json.loads(body)["config"]["pages"][1]["icon"] == "")
    code, body, _ = req("/api/icon?page=2")
    check("恢复后读不到图片 404", code == 404, code)

    print("[5] 捕获带页码")
    req("/api/capture/start", "POST", {"source": "vk:0x22", "page": 2})
    custom_mode.CaptureState.key(srv.state, 0x41)      # 模拟按下 A
    time.sleep(0.05)
    code, body, _ = req("/api/capture/result")
    res = json.loads(body)["result"]
    check("结果 state=done", res.get("state") == "done", res)
    check("结果带 page=1（0 起算，对应页 2）", res.get("page") == 1, res)

    print("[6] 旧配置迁移")
    old = {"schema": 1, "custom_enabled": True,
           "bindings": {"vk:0x5D": {"mods": [], "vk": 0x0D}}}
    with open(custom_mode.CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(old, f)
    cfg = custom_mode.load_config()
    check("旧 bindings 进页 1", "vk:0x5D" in cfg["pages"][0]["bindings"])
    check("旧开关进页 1", cfg["pages"][0]["enabled"] is True)
    check("页 2 仍空白", cfg["pages"][1]["bindings"] == {})
    tbl = custom_mode.build_tables(cfg, 0)[0]
    check("页 1 动作表可用", tbl.get(0x5D) == ("chord", ((), 0x0D), "灯泡 → Enter"),
          tbl.get(0x5D))
    check("页 2 动作表为空", custom_mode.build_tables(cfg, 1)[0] == {})

    print("[7] DEL 键：设备实际发的是退格码（实测 0x08 / sc 0x0E）")
    src = custom_mode.SOURCE_BY_ID["vk:0x2E"]
    check("SOURCES 里 DEL 的 code 已改成 0x08", src["code"] == 0x08, src["code"])
    cfg = custom_mode.normalize_config({"schema": 2, "pages": [
        {"name": "白板模式", "enabled": True,
         "bindings": {"vk:0x2E": {"actions": [
             {"kind": "key", "mods": [], "vk": 0x2E}]}}},
        {"name": "自定义 2", "enabled": False, "bindings": {}},
    ]})
    tbl = custom_mode.build_tables(cfg, 0)[0]
    check("配了 DEL 以后动作落在 0x08 上", 0x08 in tbl, sorted(tbl))
    check("不再挂在写错的 0x2E 上", 0x2E not in tbl, sorted(tbl))
    check("动作内容对得上", tbl.get(0x08) == ("chord", ((), 0x2E), "DEL → Delete"),
          tbl.get(0x08))
    binds, _ = custom_mode._normalize_bindings(
        {"vk:0x08": {"actions": [{"kind": "key", "mods": [], "vk": 0x2E}]}})
    check("导入时 vk:0x08 也认成同一颗（规范 6.5）", "vk:0x2E" in binds, list(binds))

    srv.stop()
    print()
    print("通过 %d 项，失败 %d 项" % (ok_count, len(fail)))
    for f in fail:
        print("  - " + f)
    return 1 if fail else 0


if __name__ == "__main__":
    raise SystemExit(main())
