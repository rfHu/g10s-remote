import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="g10s-state-")
os.environ["APPDATA"] = TMP
sys.path.insert(0, ROOT)

import custom_mode  # noqa: E402
import bridge       # noqa: E402

CFG_DIR = custom_mode.CONFIG_DIR
os.makedirs(CFG_DIR, exist_ok=True)
STATE = bridge.STATE_PATH
fails = []


def check(name, got, want):
    ok = got == want
    print(("  ok   " if ok else "  FAIL ") + name + ("  got=%r want=%r" % (got, want) if not ok else ""))
    if not ok:
        fails.append(name)


def write_state(obj):
    with open(STATE, "w", encoding="utf-8") as f:
        if isinstance(obj, str):
            f.write(obj)
        else:
            json.dump(obj, f)


def read_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f).get("last_mode")
    except Exception:
        return "<unreadable>"


def fresh(bridge_mod, cfg):
    """重置成「刚启动」的状态：模式回到 edit、装好配置。"""
    bridge_mod.KEY_MODE = "edit"
    bridge_mod.install_custom_actions(cfg)


base = custom_mode.default_config()
base["pages"][0]["enabled"] = True
base["pages"][1]["enabled"] = True
base["pages"][1]["name"] = "股市模式"

cfg = custom_mode.normalize_config(base)
custom_mode.save_config(cfg)
bridge.install_custom_actions(custom_mode.load_config())

print("allowed:", bridge.allowed_modes())
check("两个自定义页都在可选模式里", ("custom1" in bridge.allowed_modes(), "custom2" in bridge.allowed_modes()),
      (True, True))

print("\n1) 上次停在页面 2 → 恢复")
write_state({"last_mode": "custom2"})
fresh(bridge, cfg)
bridge.restore_last_mode()
check("KEY_MODE", bridge.KEY_MODE, "custom2")
check("模式文案跟着页名", bridge.mode_text(), "股市模式")

print("\n2) set_mode 落盘")
bridge.set_mode("watch")
check("写进 state.json", read_state(), "watch")
bridge.set_mode("edit")
check("再切一次也跟着变", read_state(), "edit")

print("\n3) 上次停在页面 2，但这一页被关了 → 回到对话模式，且记录被拨回")
off = custom_mode.normalize_config(base)
off["pages"][1]["enabled"] = False
custom_mode.save_config(off)
bridge.install_custom_actions(custom_mode.load_config())
write_state({"last_mode": "custom2"})
fresh(bridge, custom_mode.load_config())
bridge.restore_last_mode()
check("KEY_MODE", bridge.KEY_MODE, "edit")
check("state 已改回 edit", read_state(), "edit")

print("\n4) 文件不存在 / 内容坏 / 未知模式 → 不崩、保持默认")
bridge.install_custom_actions(cfg)
for label, payload in (("文件不存在", None), ("不是 JSON", "{oops"), ("不是对象", "[1,2]"),
                       ("没有 last_mode", {"x": 1}), ("未知模式", {"last_mode": "custom9"})):
    try:
        os.remove(STATE)
    except OSError:
        pass
    if payload is not None:
        write_state(payload)
    fresh(bridge, cfg)
    bridge.restore_last_mode()
    check("%s → 保持对话模式" % label, bridge.KEY_MODE, "edit")

print("\n5) state 目录被删（首次运行）→ 保存时自己建回来")
shutil.rmtree(CFG_DIR, ignore_errors=True)
bridge.KEY_MODE = "custom1"
bridge.save_last_mode()
check("目录重建并写入", read_state(), "custom1")

shutil.rmtree(TMP, ignore_errors=True)
print("\n%s" % ("全部通过" if not fails else "失败 %d 项：%s" % (len(fails), fails)))
sys.exit(1 if fails else 0)
