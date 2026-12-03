"""Turn-end scheduling for the image and listing chats."""
import json
import time
from pathlib import Path

from production import RESULTS, STATE, active, read, record, role_actions, role_of, status
from workbench import sync_cloud


STEPS = {
    "dispatch_listing": "先 reserve_listing，再按原批预约查重。",
    "create_listing": "核对宿主权限，begin_listing_creation 返回 changed=true 后发起一次创建；无权限立即登记 pairing_issue。",
    "reconcile_listing": "按原宿主、预约和批次查原创建结果。排队的 clientThreadId 不能绑定；暂未查到登记 listing_lookup_pending。",
    "make_gallery": "制作或修订完整首套轮播，实际检查每个图位与实套。",
    "send_gallery_review": "逐行向运营嵌入本版 display_paths 的每张图，发出后登记 gallery_review_sent。",
    "verify_psd": "完成原生 Photoshop 实换、工作台导入和逐图试套。",
    "publish_copy": "校验并发布本批名称、标题、五点、描述，登记 copy_published。",
    "submit_workbench": "预检并按本批原请求提交。",
    "poll_workbench": "用 wait_batch_progress 跟踪原工作台任务。",
    "reconcile_legacy": "读取 previous_evidence 和 legacy_review，找回原请求与任务，重验原产物并用 legacy_recovered 接回。",
    "finish_cleanup": "登记 production_finalized，核对正式上架表、库存补充表和已整理文件。",
    "repair_delivery": "按原始输入和发布回执恢复正式表，重验后收口。",
    "confirm_listing_start": "用本对话实际 ID 和原预约登记 listing_started。",
    "prepare_listing": "从原样板取首 SKU、父子关系和机读列，登记不可变 mapping 和实际草稿。",
    "apply_cloud": "用 listing_finished 从本批草稿、定稿和云图写出并核验正式上架表和库存补充表。",
}
WAITING = {"wait_sku_mapping", "wait_listing_final", "wait_image_handoff", "wait_cleanup", "wait_pairing", "poll_workbench", "submit_workbench"}
for action in WAITING - {"poll_workbench", "submit_workbench"}:
    STEPS[action] = "调用 wait_batch_progress 有界等待；返回时检查本角色可做的工作和对方回执。"
for kind in ("start", "copy", "cloud", "mapping", "cleanup", "prepare", "resume_image"):
    STEPS["notify_" + kind] = "按 mailbox 中的同一交接号查原通知，登记 wake_attempt，获准后唤醒已绑定的目标对话并登记 wake_result。"
for kind in ("copy", "cloud", "mapping"):
    STEPS["receive_" + kind] = f"读取当前 {kind} 的文件并校验 SHA-256，登记 {kind}_received。"


def bound_batch(cwd, thread):
    location = Path(cwd)
    if not location.is_absolute():
        return None
    matches = {}
    for workspace in (location, *location.parents):
        results = workspace / RESULTS
        if not results.is_dir():
            continue
        for path in results.glob("*/" + STATE):
            try:
                state = read(path)
            except (ValueError, OSError):
                continue
            if role_of(state, thread) and active(state):
                matches[str(path.parent)] = state
    if len(matches) == 1:
        directory, saved = next(iter(matches.items()))
        try:
            return status(directory)
        except (TimeoutError, PermissionError) as exc:
            return {**saved, "read_wait": str(exc)}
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
    if state.get("read_wait"):
        return {"decision": "block", "reason": f"同批对话正在写入或资料盘暂不可读。稍后用 get_batch_state 重读 {state['batch_dir']}，继续原角色。"}
    role = role_of(state, thread)
    actions = state["next_by_role"][role]
    runnable = [a for a in actions if a in STEPS]
    if not runnable:
        return {}
    tasks = " ".join(f"{a}　{STEPS[a]}" for a in runnable)
    return {"decision": "block", "reason": f"继续本批 {role} 角色 {state['batch_dir']}。{tasks} "
            "本轮有可执行步骤，请实际调用。首次轮播已发审、只剩用户回复时交回。权限或真实缺项请把 notices 的处理提示明确发给运营。"}


def wait_progress(batch_dir, action, thread_id=None):
    if action not in WAITING:
        raise ValueError("请指定本角色正在等待的阶段")
    state = status(batch_dir)
    role = role_of(state, thread_id)
    if thread_id and not role:
        raise ValueError("此对话未绑定该批")
    def actions(s):
        return s["next_by_role"][role] if role else s["next"]
    if action not in actions(state):
        return state
    if role and time.time() - state.get("last_active", {}).get(role, 0) > 30:
        state = record(batch_dir, "role_active", {"thread_id": thread_id})
    if action == "submit_workbench":
        from workbench_recovery import Diary
        deadline = Diary(Path(batch_dir), state).data.get("submit_wait", {}).get("next", 0)
        remaining = deadline - time.time()
        if remaining > 0:
            time.sleep(min(16, remaining))
        return status(batch_dir)
    if action == "poll_workbench":
        try:
            current = sync_cloud(batch_dir)
        except (TimeoutError, ConnectionError) as exc:
            current = state | {"workbench_progress": {"status": "recovery_wait", "detail": str(exc), "retry_after_seconds": 8}}
        progress = current.get("workbench_progress", {})
        if not progress or "cloud" in current:
            return current
        if progress.get("status") in {"external_dependency", "external_pause"}:
            detail = str(progress.get("detail") or "原生工作台显示外部依赖或暂停")
            return record(batch_dir, "continuation_blocked", {"thread_id": state["image_thread"],
                "action": action, "kind": "dependency_missing", "detail": detail,
                "owner": "原工作台或云图账户负责人", "remedy": "按工作台详情恢复原任务，然后在原对话恢复此阶段。"}) | {"workbench_progress": progress}
        time.sleep(min(16, max(2, progress.get("retry_after_seconds", 8))))
        latest = status(batch_dir)
        return latest | {"workbench_progress": progress}
    for _ in range(6):
        time.sleep(2)
        latest = status(batch_dir)
        if latest["revision"] != state["revision"] or actions(latest) != actions(state):
            return latest
    return latest

