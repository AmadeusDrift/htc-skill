"""Local stdio MCP entry point. The transport uses one JSON-RPC message per line."""
import json
import subprocess
import sys

from continuation import wait_progress
from production import record, start, status
from workbench import call, submit_workbench, sync_cloud


def tool(name, description, properties, handler, read_only=False, external=False):
    return ({
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": list(properties),
            "properties": {key: {"type": kind} for key, kind in properties.items()},
        },
        "annotations": {"readOnlyHint": read_only, "openWorldHint": external,
                        "destructiveHint": False, "idempotentHint": True},
    }, handler)


tools = dict()
for definition, handler in (
    tool("start_batch", "登记或恢复商品批次，返回固定对话标题、工作台请求号及下一步。",
         {"product_dir": "string", "batch_id": "string", "image_thread": "string"}, start),
    tool("get_batch_state", "读批次持久状态和可运行的下一步。", {"batch_dir": "string"}, status, True),
    tool("record_batch_event", "登记本批的分发、轮播策划和成图自查、轮播审核、PSD 验收及上架事件。",
         {"batch_dir": "string", "event": "string", "data": "object"}, record),
    tool("check_workbench", "检查本机已注册 taotu MCP 的实际能力。", {},
         lambda: call("get_capabilities", {}), True),
    tool("submit_workbench_batch", "校验清单、调用工作台预检，用原请求号提交边套边传。",
         {"batch_dir": "string", "manifest": "string"}, submit_workbench, external=True),
    tool("sync_workbench_cloud", "查询原工作台任务。云图齐全后落盘同批结果，下一步返回回填。",
         {"batch_dir": "string"}, sync_cloud),
    tool("wait_batch_progress", "有界跟进 SKU 映射、原工作台队列或正式上架回执。",
         {"batch_dir": "string", "action": "string"}, wait_progress),
):
    tools[definition["name"]] = (definition, handler)

VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}


def handle(message):
    method = message.get("method")
    params = message.get("params", {})
    if not isinstance(params, dict):
        raise ValueError("params must be an object")
    if method == "initialize":
        requested = params.get("protocolVersion")
        return {
            "protocolVersion": requested if requested in VERSIONS else "2025-06-18",
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "htc-production", "version": "0.1.2"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [item[0] for item in tools.values()]}
    if method == "tools/call":
        try:
            definition, handler = tools[params["name"]]
            args = params.get("arguments", {})
            schema = definition["inputSchema"]
            if not isinstance(args, dict) or args.keys() != schema["properties"].keys() or any(
                not isinstance(args[key], {"string": str, "object": dict}[spec["type"]])
                for key, spec in schema["properties"].items()
            ):
                raise ValueError("MCP 工具参数不符合声明的字段")
            result = handler(**args)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError, subprocess.SubprocessError) as exc:
            return {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        return {"structuredContent": result, "content": [{"type": "text",
                 "text": json.dumps(result, ensure_ascii=False)}]}
    raise LookupError(method)


def main():
    for line in sys.stdin.buffer:
        ident = None
        try:
            message = json.loads(line)
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                error = {"code": -32600, "message": "Invalid Request"}
            elif "id" not in message:
                continue
            else:
                ident = message["id"]
                result = handle(message)
                print(json.dumps({"jsonrpc": "2.0", "id": ident, "result": result}), flush=True)
                continue
        except json.JSONDecodeError:
            error = {"code": -32700, "message": "Parse error"}
        except (ValueError, TypeError):
            error = {"code": -32602, "message": "Invalid params"}
        except LookupError:
            error = {"code": -32601, "message": "Method not found"}
        print(json.dumps({"jsonrpc": "2.0", "id": ident, "error": error}), flush=True)


if __name__ == "__main__":
    main()
