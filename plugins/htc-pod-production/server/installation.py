"""Inspect the installed host's actual Stop Hook without creating or messaging chats."""
import json
import queue
import subprocess
import threading
from pathlib import Path

from artifacts import read


def inspect_host(product_dir):
    root = Path(__file__).resolve().parents[1]
    manifest = read(root / ".codex-plugin/plugin.json")
    result = {"version": manifest["version"], "plugin_root": str(root),
              "skills": {p.parent.name: str(p) for p in (root / "skills").glob("*/SKILL.md")}}
    try:
        with subprocess.Popen(["codex", "app-server"], cwd=product_dir, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                              encoding="utf-8") as process:
            incoming = queue.Queue()
            def receive():
                for line in process.stdout:
                    incoming.put(line)
                incoming.put(None)
            threading.Thread(target=receive, daemon=True).start()
            def send(message):
                process.stdin.write(json.dumps(message) + "\n")
                process.stdin.flush()
            def rpc(ident, method, params):
                send({"id": ident, "method": method, "params": params})
                while (line := incoming.get(timeout=8)) is not None:
                    msg = json.loads(line)
                    if msg.get("id") == ident:
                        if msg.get("error"):
                            raise ValueError(str(msg["error"]))
                        return msg["result"]
                raise ValueError("宿主在返回检查结果前退出")
            try:
                rpc(1, "initialize", {"clientInfo": {"name": "htc_health", "version": manifest["version"]},
                                      "capabilities": {"experimentalApi": True}})
                send({"method": "initialized"})
                response = rpc(2, "hooks/list", {"cwds": [str(product_dir)]})
            finally:
                process.kill()
            hooks = [h for entry in response["data"] for h in entry["hooks"]
                     if h.get("eventName") == "stop" and h.get("pluginId") == "htc-pod-production@htc-local"
                     and Path(h["sourcePath"]).resolve() == root / "hooks/hooks.json"]
            if hooks:
                hook = hooks[0]
                result["hook"] = {"enabled": hook["enabled"], "trust": hook["trustStatus"]}
                result["ready"] = hook["enabled"] and hook["trustStatus"] == "trusted"
            else:
                result.update(ready=False, detail="当前项目尚未发现此版本的 Stop Hook")
    except (KeyError, ValueError, OSError, queue.Empty, subprocess.SubprocessError) as err:
        result.update(ready=None, detail=str(err) or "宿主状态查询暂未返回，请自动重试")
    return result
