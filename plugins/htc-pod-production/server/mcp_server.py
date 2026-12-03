"""Local stdio MCP entry point. The transport uses one JSON-RPC message per line."""
import json
import subprocess
import sys
from zipfile import BadZipFile

from continuation import wait_progress
from production import record, start, status
from workbench import submit_workbench, sync_cloud
from installation import inspect_host


def open_batch(product_dir, batch_id, image_thread, host_id=None):
    state = start(product_dir, batch_id, image_thread, host_id)
    if image_thread not in (state["image_thread"], state.get("listing_thread")):
        return state | {"current_role": None, "resume_message":
            f"这批已绑定图像对话 {state['image_thread']} 和上架对话 {state.get('listing_thread', '待接手')}。"
            f"请在已绑定的对话恢复 {state['batch_dir']}，保留原 SKU 和请求。"}
    if state.get("listing_final") or image_thread != state["image_thread"]:
        return state
    return record(state["batch_dir"], "installation_checked", {
        "image_thread": image_thread, "result": inspect_host(state["product_dir"])})


def check_workbench():
    from workbench import check_capabilities
    return check_capabilities()


def trial(batch_dir, template_id, source):
    from production_inputs import capture_workbench_trial
    return capture_workbench_trial(batch_dir, template_id, source)


def submit(batch_dir, manifest):
    state = submit_workbench(batch_dir, manifest)
    progress = state.get("workbench_progress", {})
    if progress.get("status") == "external_dependency" and "submit_workbench" in state["next_by_role"]["image"]:
        state = record(batch_dir, "continuation_blocked", {"thread_id": state["image_thread"],
            "action": "submit_workbench", "kind": "dependency_missing", "detail": progress["detail"],
            "owner": "原工作台安装或账户负责人", "remedy": "恢复同一工作台的注册、资料或授权，然后从原请求重试。"})
    return state | ({"workbench_progress": progress} if progress else {})


def tool(name, description, properties, handler, read_only=False, external=False, optional=()):
    return ({
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object", "additionalProperties": False, "required": [p for p in properties if p not in optional],
            "properties": {key: {"type": kind} for key, kind in properties.items()},
        },
        "annotations": {"readOnlyHint": read_only, "openWorldHint": external,
                        "destructiveHint": False, "idempotentHint": True},
    }, handler)


tools = dict()
for definition, handler in (
    tool("start_batch", "登记或恢复商品批次，返回固定对话标题、工作台请求号及下一步。",
         {"product_dir": "string", "batch_id": "string", "image_thread": "string", "host_id": "string"}, open_batch, optional=("host_id",)),
    tool("check_installation", "核对当前商品项目实际加载的插件版本、Skill 路径与 Stop Hook 信任。", {"product_dir": "string"}, inspect_host, True),
    tool("get_batch_state", "读取两个角色、醒目提醒、实际回执和可运行的下一步。", {"batch_dir": "string"}, status),
    tool("record_batch_event", "登记本批的分发、轮播策划和成图自查、轮播审核、PSD 验收及上架事件。",
         {"batch_dir": "string", "event": "string", "data": "object"}, record),
    tool("check_workbench", "实际检查已注册的 taotu 和备用 yuntu 及各自能力和依赖。", {}, check_workbench, True),
    tool("capture_workbench_trial", "按同一模板和原图实际试导，重试返回同一操作。", {"batch_dir":"string","template_id":"string","source":"string"}, trial),
    tool("submit_workbench_batch", "校验清单、调用工作台预检，用原请求号提交边套边传。",
         {"batch_dir": "string", "manifest": "string"}, submit, external=True),
    tool("sync_workbench_cloud", "查询原工作台任务。云图齐全后落盘同批结果，下一步返回回填。",
         {"batch_dir": "string"}, sync_cloud),
    tool("wait_batch_progress", "有界跟进 SKU 映射、原工作台队列或正式上架回执。",
         {"batch_dir": "string", "action": "string", "thread_id":"string"}, wait_progress, optional=("thread_id",)),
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
            "serverInfo": {"name": "htc-production", "version": "0.1.5"},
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
            if not isinstance(args, dict) or not set(schema["required"]) <= args.keys() <= schema["properties"].keys() or any(
                not isinstance(args[key], {"string": str, "object": dict}[spec["type"]])
                for key, spec in schema["properties"].items() if key in args
            ):
                raise ValueError("MCP 工具参数不符合声明的字段")
            result = handler(**args)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OSError, ImportError, BadZipFile, subprocess.SubprocessError) as exc:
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
