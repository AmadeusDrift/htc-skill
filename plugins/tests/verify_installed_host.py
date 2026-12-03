"""Windows acceptance smoke for a staged marketplace. Uses a disposable Codex home and a loopback-only model."""
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def inspect(cwd, env):
    proc = subprocess.Popen(["codex", "app-server"], cwd=cwd, env=env, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
    messages = queue.Queue()
    def reader():
        for line in proc.stdout:
            messages.put(json.loads(line))
    reader_thread = threading.Thread(target=reader, daemon=True)
    reader_thread.start()
    def send(msg):
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()
    def rpc(ident, method, params):
        send({"id": ident, "method": method, "params": params})
        while True:
            msg = messages.get(timeout=20)
            if msg.get("id") == ident:
                return msg["result"]
    try:
        rpc(1, "initialize", {"clientInfo": {"name": "htc_local_acceptance", "version": "1"},
                              "capabilities": {"experimentalApi": True}})
        send({"method": "initialized"})
        entry = rpc(2, "hooks/list", {"cwds": [str(cwd)]})["data"][0]
        hooks = [h for h in entry["hooks"] if h["pluginId"] == "htc-pod-production@htc-local" and h["eventName"] == "stop"]
        assert len(hooks) == 1, entry
        return hooks[0]
    finally:
        proc.kill()
        proc.wait()
        reader_thread.join(timeout=3)


def check(stage, root):
    home = root / "home"
    product = root / "样例商品"
    home.mkdir()
    (product / "印花").mkdir(parents=True)
    historical = home / "skills/htc-listing-workflow/SKILL.md"
    historical.parent.mkdir(parents=True)
    historical.write_text("---\nname: htc-listing-workflow\ndescription: unrelated personal copy\n---\nHistorical fixture.", encoding="utf-8")
    env = dict(os.environ, CODEX_HOME=str(home), NO_PROXY="127.0.0.1,localhost")
    for key in ("OPENAI_API_KEY", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"):
        env.pop(key, None)
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                    str(stage / "Install-HtcProduction.ps1")], cwd=root, env=env, check=True, timeout=60)
    hook = inspect(product, env)
    assert hook["trustStatus"] == "untrusted", hook
    plugin = Path(hook["sourcePath"]).parents[1]
    sys.path.insert(0, str(plugin / "server"))
    from production import record, start

    ready = threading.Event()
    context = {"calls": 0, "alias": False}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            context["alias"] |= "HTC production packaged alias" in body
            context["calls"] += 1
            number = context["calls"]
            assert ready.wait(8)
            if number == 2:
                record(context["batch"], "pause_batch", {"thread_id": context["thread"]})
            msg = {"id": f"msg_{number}", "type": "message", "role": "assistant", "status": "completed",
                   "content": [{"type": "output_text", "text": "ok"}]}
            response = {"id": f"resp_{number}", "object": "response", "model": "fixture", "status": "completed",
                        "output": [msg], "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}
            events = [{"type": "response.created", "response": dict(response, status="in_progress", output=[])},
                      {"type": "response.output_item.added", "item": dict(msg, content=[])},
                      {"type": "response.output_text.delta", "delta": "ok", "item_id": msg["id"], "output_index": 0, "content_index": 0},
                      {"type": "response.output_item.done", "item": msg},
                      {"type": "response.completed", "response": response}]
            stream = "".join("data: " + json.dumps(e) + "\n\n" for e in events).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(stream)))
            self.end_headers()
            self.wfile.write(stream)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        hashes = hook["currentHash"].split("/")
        with (home / "config.toml").open("a", encoding="utf-8") as config:
            config.write(f'\n[hooks.state."{hook["key"]}"]\ntrusted_hash = "{hashes[0]}"\ntrusted_content_hash = "{hashes[-1]}"\n')
            config.write(f"[projects.'{product}']\ntrust_level = \"trusted\"\n")
            config.write(f'[model_providers.fixture]\nname = "fixture"\nbase_url = "http://127.0.0.1:{server.server_port}/v1"\n'
                         'wire_api = "responses"\nrequires_openai_auth = false\nsupports_websockets = false\n')
        assert inspect(product, env)["trustStatus"] == "trusted"
        args = ["codex", "exec", "--ephemeral", "--skip-git-repo-check", "--json", "-C", str(product),
                "-c", 'model_provider="fixture"', "-m", "fixture", "-s", "workspace-write", "$htc-production"]
        with (root / "stderr.log").open("w", encoding="utf-8") as stderr:
            proc = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=stderr, encoding="utf-8")
            timer = threading.Timer(45, proc.kill)
            timer.start()
            try:
                for line in proc.stdout:
                    event = json.loads(line)
                    if event.get("type") == "thread.started":
                        context["thread"] = event["thread_id"]
                        context["batch"] = start(product, "isolated", context["thread"])["batch_dir"]
                        ready.set()
                assert proc.wait() == 0
            finally:
                timer.cancel()
                proc.kill()
                proc.wait()
        assert context["calls"] == 2 and context["alias"], context
        assert "MCP server startup failed" not in (root / "stderr.log").read_text(encoding="utf-8")
        assert historical.read_text(encoding="utf-8").endswith("Historical fixture.")
        print("PASS: existing personal skill preserved; short alias loaded; one reviewed Stop Hook continued the turn exactly once.")
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


if __name__ == "__main__":
    stage = Path(sys.argv[1]).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="htc-host-") as temp:
        check(stage, Path(temp))

