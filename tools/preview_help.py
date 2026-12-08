"""起一个带示例配置的说明页服务，只用于肉眼检查页面。

用临时 APPDATA，不碰用户的真配置。
用法：python tools/preview_help.py   （会打印地址，Ctrl+C 结束）
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="g10s-preview-")
os.environ["APPDATA"] = TMP
sys.path.insert(0, ROOT)

import custom_mode  # noqa: E402

SAMPLE = {
    "schema": 2,
    "pages": [
        {"name": "躺床追剧", "enabled": True, "icon": "", "bindings": {
            "vk:0x22": {"actions": [{"kind": "key", "mods": [17], "vk": 0xBB}]},
            "consumer:0xCF": {"actions": [{"kind": "voice", "mods": [17], "vk": 0x5B}]},
            "vk:0x21": {"actions": [{"kind": "key", "mods": [], "vk": 0x0D}]},
        }},
        {"name": "自定义 2", "enabled": False, "icon": "", "bindings": {
            "vk:0x5D": {"actions": [{"kind": "wheel", "mods": [], "delta": 120}]},
        }},
    ],
}


def main():
    custom_mode.save_config(SAMPLE)
    help_path = os.path.join(ROOT, "help.html")
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    srv = custom_mode.ControlServer(help_path, on_event=lambda m: print(m, flush=True),
                                    on_set_mode=lambda m: True,
                                    on_get_mode=lambda: "custom1",
                                    port=port, token="previewtoken")
    srv.start()
    print("打开： http://127.0.0.1:%d/help.html?t=previewtoken" % srv.port, flush=True)
    print("配置目录： %s" % TMP, flush=True)
    try:
        while True:
            import time
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()


if __name__ == "__main__":
    raise SystemExit(main())
