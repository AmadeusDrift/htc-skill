"""Read a native Workbench batch through the workstation's registered MCP."""
import json
import os
import queue
import subprocess
import threading
from pathlib import Path

from production import digest, read, record, save, status, validate_manifest


def call(name, arguments):
    config = subprocess.run(["codex", "mcp", "get", "taotu", "--json"], check=True,
                            cwd=Path.home(), capture_output=True, encoding="utf-8", timeout=15)
    server = json.loads(config.stdout)
    transport = server.get("transport", {})
    if not server.get("enabled") or transport.get("type") != "stdio":
        raise ValueError("本机须先注册并启用原生 taotu MCP")
    env = os.environ.copy()
    env.update(transport.get("env") or {})
    command = [transport["command"], *transport.get("args", [])]
    with subprocess.Popen(command, cwd=transport.get("cwd"), env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8", bufsize=1) as process:
        incoming = queue.Queue()

        def read_stdout():
            for line in process.stdout:
                incoming.put(line)
            incoming.put(None)

        threading.Thread(target=read_stdout, daemon=True).start()

        def send(message):
            process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            process.stdin.flush()

        def request(ident, method, params):
            send({"id": ident, "method": method, "params": params})
            while (line := incoming.get(timeout=35)) is not None:
                response = json.loads(line)
                if response.get("id") == ident:
                    if "error" in response:
                        raise ValueError(response["error"].get("message", "工作台 MCP 调用失败"))
                    return response["result"]
            raise ValueError("工作台 MCP 提前断开")

        try:
            request(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "htc-pod-production", "version": "0.1.2"}})
            send({"method": "notifications/initialized"})
            result = request(2, "tools/call", {"name": name, "arguments": arguments})
            if result.get("isError"):
                message = next((item.get("text") for item in result.get("content", [])
                                if item.get("type") == "text"), "工作台 MCP 调用失败")
                raise ValueError(message)
            if isinstance(result.get("structuredContent"), dict):
                return result["structuredContent"]
            return json.loads(next(item["text"] for item in result["content"] if item["type"] == "text"))
        except queue.Empty as error:
            raise TimeoutError("工作台 MCP 查询超时，下一次用原批次继续查询") from error
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=8)


def sync_cloud(batch_dir):
    current = status(batch_dir)
    if "cloud" in current or "workbench_batch_id" not in current:
        return current
    ident = current["workbench_batch_id"]
    progress = call("get_batch", {"batch_id": ident, "summary_only": True})
    if not progress.get("ready_to_fill"):
        return current | {"workbench_progress": progress}
    if not progress.get("manifest_path"):
        progress = call("get_batch", {"batch_id": ident, "limit": 1})
    if not progress.get("manifest_path"):
        raise ValueError("工作台报告云图就绪，但没有可读取的完整清单")
    receipt = read(Path(progress["manifest_path"]))
    if receipt.get("batch_id") != ident:
        raise ValueError("工作台返回的是其他批次回执")
    directory = Path(current["batch_dir"])
    delivery = directory / "套图交付"
    delivery.mkdir(exist_ok=True)
    if delivery.resolve().parent != directory:
        raise ValueError("套图交付目录须位于当前批次")
    checksum = digest(Path(progress["manifest_path"]))
    target = delivery / f"工作台云图回执-{checksum}.json"
    if not target.is_file():
        save(target, receipt)
    return record(batch_dir, "cloud_ready", {"manifest": str(target)})


def submit_workbench(batch_dir, manifest):
    current = status(batch_dir)
    if "workbench_batch_id" in current:
        return current
    directory = Path(current["batch_dir"])
    file = validate_manifest(directory, current, manifest)
    plan = current.get("workbench_plan")
    if plan is None:
        checksum = digest(file)
        response = call("plan_batch", {"manifest_path": str(file)})
        if digest(file) != checksum or response["image_count"] != current["mapping"]["images"]:
            raise ValueError("工作台预检后清单已变化或图片数量不符")
        current = record(batch_dir, "workbench_planned", {"manifest": str(file), "plan_id": response["plan_id"]})
        plan = current["workbench_plan"]
    if plan["path"] != str(file) or plan["sha256"] != digest(file):
        raise ValueError("使用原工作台清单继续，避免重复提交或混入新版素材")
    result = call("submit_batch", {"plan_id": plan["plan_id"], "request_id": current["request_id"]})
    return record(batch_dir, "workbench_submitted", {"batch_id": result["batch_id"]})
