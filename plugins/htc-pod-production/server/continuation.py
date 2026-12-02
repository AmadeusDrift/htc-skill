"""Keep a paired Codex actor moving using the persisted product batch."""
import json
import time
from pathlib import Path

from production import RESULTS, STATE, read, role_actions, role_of, status
from workbench import sync_cloud


STEPS = {
    "dispatch_listing": "登记或复用上架对话，同时继续轮播。",
    "reconcile_listing": "核对已有创建预约，复用对应对话；先完成其他能做的步骤。",
    "make_gallery": "按不同买家问题策划完整轮播，实际成图并排自查卖点、场景、构图和画面证据后登记。",
    "send_gallery_review": "将完整轮播和实套效果发给用户，然后登记 gallery_review_sent。",
    "verify_psd": "继续制作或复用 PSD，完成 Photoshop 与工作台实套自检。",
    "wait_sku_mapping": "使用 wait_batch_progress 跟进 SKU 映射，保持同一批次。",
    "submit_workbench": "继续预检和提交原工作台，复用本批请求号。",
    "poll_workbench": "使用 wait_batch_progress 查询原工作台批次，先恢复可重试问题。",
    "notify_listing_cloud": "自动唤醒已绑定的上架对话回填，发出后登记 cloud_handoff_sent。",
    "wait_listing_final": "使用 wait_batch_progress 跟进正式表回执，收到后做完工整理。",
    "finish_cleanup": "按完工清理规则保留正式交付和必要记录，整理完成后登记 production_finalized。",
    "confirm_listing_start": "登记上架角色开工回执。",
    "prepare_listing": "继续 SKU、图片命名和表格可填内容，保存上架草稿。",
    "apply_cloud": "直接回填同批已验证云图、校验正式表并登记应用回执。",
}
WAITING = {"poll_workbench", "wait_sku_mapping", "wait_listing_final"}
WORKBENCH_WAITING = {"queued", "waiting", "pending", "ready", "running", "rendering", "uploading"}


def bound_batch(cwd, thread):
    location = Path(cwd)
    if not location.is_absolute():
        return None
    for workspace in (location, *location.parents):
        results = workspace / RESULTS
        if not results.is_dir():
            continue
        matching = []
        for path in results.glob(f"*/{STATE}"):
            try:
                state = read(path)
            except (ValueError, OSError):
                continue
            if role_of(state, thread):
                matching.append(state)
        active = [state for state in matching if "listing_final" not in state or state.get("cleanup_pending")]
        return active[0] if len(active) == 1 else None
    return None


def stop_decision(event):
    if event.get("hook_event_name") != "Stop" or event.get("permission_mode") == "plan":
        return {}
    cwd, thread = event.get("cwd"), event.get("session_id")
    if not isinstance(cwd, str) or not isinstance(thread, str) or not thread:
        return {}
    state = bound_batch(cwd, thread)
    if state is None:
        return {}
    role = role_of(state, thread)
    actions = role_actions(state, role)
    if "wait_gallery_review" in actions:
        return {}
    runnable = [action for action in actions if action in STEPS]
    if not runnable:
        return {}
    tasks = " ".join(f"{action}：{STEPS[action]}" for action in runnable)
    return {"decision": "block", "reason": (
        f"HTC 本批仍有后续工作。继续使用 $htc-production，从 {json.dumps(state['batch_dir'], ensure_ascii=False)} "
        f"恢复 {role} 角色。{tasks} 阶段结果只作进度汇报，接着执行。"
        "无需请求用户批准后续步骤。轮播待审核、用户明确暂停或相关恢复办法用尽时，登记实际状态。"
    )}


def wait_progress(batch_dir, action):
    if action not in WAITING:
        raise ValueError("请指定当前的自动跟进阶段")
    state = status(batch_dir)
    if action not in state["next"]:
        return state
    if action == "poll_workbench":
        current = sync_cloud(batch_dir)
        progress = current.get("workbench_progress", {})
        if not progress or progress.get("status") not in WORKBENCH_WAITING:
            return current
        # Return the latest Workbench counters after a short interval so the agent can
        # service either chat without a tight polling loop.
        time.sleep(8)
        latest = status(batch_dir)
        return latest if latest["revision"] != current["revision"] else current
    for _ in range(8):
        time.sleep(2)
        current = status(batch_dir)
        if current["revision"] != state["revision"] or action not in current["next"]:
            return current
    return current
