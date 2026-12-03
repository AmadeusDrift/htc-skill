"""Durable pairing, delivery receipts and operator notices for one product batch."""
import os
import re
import tempfile
import time
from pathlib import Path

from artifacts import digest, require


EXTERNAL = {"permission_denied", "authorization_missing", "tool_missing",
            "missing_material", "dependency_missing"}
ACK_GRACE = 90
PAIR_EVENTS = {"reserve_listing", "begin_listing_creation", "listing_creation_unknown",
               "listing_creation_absent", "bind_listing", "listing_started", "pairing_issue",
               "resolve_issue", "wake_attempt", "wake_result", "copy_received",
               "mapping_received", "cloud_received", "role_active", "listing_lookup_pending", "release_listing"}


def role_of(state, thread):
    if thread and thread == state.get("image_thread"):
        return "image"
    if thread and thread == state.get("listing_thread"):
        return "listing"
    return None


def actor(state, data, role=None):
    thread = data.get("thread_id") or data.get(f"{role}_thread")
    found = role_of(state, thread)
    require(found and (role is None or found == role), "请在本批已绑定的对应对话执行")
    return found


def issue_key(role, action):
    return f"{role}/{action}"


def report_issue(state, role, data):
    kind, action = data.get("kind"), data["action"]
    require(kind in EXTERNAL and isinstance(action, str) and action.strip(),
            "暂时等待请用原预约或原请求重试。外部依赖须写明类别")
    for key in ("detail", "owner", "remedy"):
        require(isinstance(data.get(key), str) and 0 < len(data[key].strip()) <= 2000,
                "请提供具体缺项、能处理的人和恢复步骤")
    issues = state.setdefault("issues", {})
    issues[issue_key(role, action)] = {k: data[k] for k in ("kind", "action", "detail", "owner", "remedy")}
    issues[issue_key(role, action)]["impact"] = str(data.get("impact") or state["batch_id"])


def clear_issue(state, role, action):
    state.get("issues", {}).pop(issue_key(role, action), None)


def blocked(state, role, action):
    return issue_key(role, action) in state.get("issues", {})


def bind(state, data):
    pairing = state["pairing"]
    target = data["listing_thread"]
    require(data.get("reservation") == state.get("listing_reservation") and state.get("listing_reservation")
            and data.get("id_kind") == "threadId" and isinstance(target, str) and target.strip()
            and target not in {state["image_thread"], pairing.get("client_thread_id")}
            and target not in state.get("prior_listing_threads", [])
            and data.get("host_id") == state["host_id"]
            and Path(data.get("project_dir") or ".").resolve() == Path(state["product_dir"]),
            "须核对同一宿主、商品目录、预约号及真实 threadId；排队的 clientThreadId 只用于查询")
    require(target == state.get("listing_thread", target), "本批已有上架写入者，请返回已绑定的对话")
    state["listing_thread"] = target
    if pairing["phase"] != "started":
        pairing["phase"] = "bound"
        pairing.setdefault("bound_at", time.time())
    clear_issue(state, "image", "create_listing")
    clear_issue(state, "image", "reconcile_listing")


def mail(state, kind):
    """The payload hash is the deduplication key. A send receipt is not a read receipt."""
    if kind == "start" and state.get("listing_thread") and not state.get("listing_started"):
        return ("image", "listing", state["listing_reservation"])
    if kind == "prepare" and state.get("listing_started") and not (state.get("mapping") and state.get("listing_draft")):
        return "image", "listing", state["listing_reservation"] + "/prepare"
    if kind == "resume_image" and state.get("listing_started") and not state.get("listing_final") and not (
            state.get("review_receipt") and not state.get("approval")):
        marker = state.get("psd") or state.get("gallery") or {}
        return "listing", "image", state["request_id"] + "/" + str(marker.get("sha256", "gallery"))
    for name, source, target in [("copy", "image", "listing"), ("mapping", "listing", "image"),
                                 ("cloud", "image", "listing"), ("cleanup", "listing", "image")]:
        value = state.get("listing_final" if name == "cleanup" else name)
        if kind == name and value and (name != "cleanup" or state.get("cleanup_pending")):
            return source, target, value["sha256"]
    return None


def pending_mail(state, kind):
    item = mail(state, kind)
    if not item or not state.get("listing_thread"):
        return False
    receipt = state.get("mailbox", {}).get(kind, {})
    return receipt.get("ack") != item[2]


def can_notify(state, kind, now=None):
    if not pending_mail(state, kind):
        return False
    source, _, token = mail(state, kind)
    now = time.time() if now is None else now
    if kind in {"resume_image", "prepare"}:
        target = "image" if kind == "resume_image" else "listing"
        last = state.get("last_active", {}).get(target, state["pairing"].get("since", now))
        if now - last < ACK_GRACE or any(k.startswith(target + "/") for k in state.get("issues", {})):
            return False
    if blocked(state, source, f"notify_{kind}"):
        return False
    slot = state.get("mailbox", {}).get(kind, {})
    if slot.get("token") != token:
        return True
    return now >= slot.get("retry_after", 0)


def acknowledge(state, kind, token):
    item = mail(state, kind)
    require(item and item[2] == token, "回执与当前交接文件或预约不一致")
    slot = state.setdefault("mailbox", {}).setdefault(kind, {})
    slot.update(token=token, ack=token)
    clear_issue(state, item[0], f"notify_{kind}")


def pairing_event(state, event, data):
    pair = state["pairing"]
    now = time.time()
    if event in {"reserve_listing", "begin_listing_creation", "listing_creation_unknown",
                 "listing_creation_absent", "listing_lookup_pending", "bind_listing"}:
        actor(state, data, "image")
        if event == "reserve_listing":
            if "listing_reservation" not in state:
                state["listing_reservation"] = f"{state['batch_id']}-{state['request_id']}-listing"
                pair.update(phase="reserved", since=now)
        elif event == "bind_listing":
            bind(state, data)
        else:
            require(data.get("reservation") == state.get("listing_reservation") and state.get("listing_reservation"),
                    "创建回执须引用本批原预约")
            if event == "begin_listing_creation":
                if pair["phase"] == "reserved":
                    pair.update(phase="creating", since=now, attempts=pair.get("attempts", 0) + 1)
                return
            if pair["phase"] in {"bound", "started"}:
                return  # A child can claim its reservation before the host responds.
            require(pair["phase"] in {"creating", "unknown"}, "请先查原预约的创建记录")
            if event in {"listing_creation_unknown", "listing_lookup_pending"}:
                pair.update(phase="unknown")
                pair["retry_after"] = now + 30
                if data.get("client_thread_id"):
                    pair["client_thread_id"] = data["client_thread_id"]
            else:
                require(data.get("confirmed_absent") is True and data.get("evidence")
                        and data.get("host_id") == state["host_id"],
                        "仅在原宿主确认创建未发生后才能再建，列表未找到或超时请继续核对")
                pair.update(phase="reserved", last_absence=str(data["evidence"]), since=now, retry_after=0)
                pair.pop("client_thread_id", None)
                clear_issue(state, "image", "create_listing")
                clear_issue(state, "image", "reconcile_listing")
    elif event == "release_listing":
        writer = actor(state, data)
        old = state.get("listing_thread")
        require(old and data["old_listing_thread"] == old and data["reservation"] == state["listing_reservation"],
                "只可移交本批当前上架写入者")
        if writer != "listing":
            home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
            require(data.get("host_id") == state["host_id"] and re.fullmatch(r"[\w-]+", old)
                    and any((home / "archived_sessions").glob(f"**/*-{old}.jsonl")),
                    "请在原上架对话主动移交，或由原宿主核实它已归档；临时离线沿用原对话")
        state.setdefault("prior_listing_threads", []).append(old)
        state.pop("listing_thread")
        state.pop("listing_started", None)
        serial = len(state["prior_listing_threads"]) + 1
        state["listing_reservation"] = f"{state['batch_id']}-{state['request_id']}-listing-{serial}"
        state["pairing"] = {"phase": "reserved", "since": now}
        for key in ("start", "prepare", "copy", "cloud", "resume_image"):
            state.get("mailbox", {}).pop(key, None)
        for key in list(state.get("issues", {})):
            if key.split("/", 1)[1].startswith("notify_"):
                state["issues"].pop(key)
    elif event == "listing_started":
        if not state.get("listing_thread"):
            bind(state, data)
        actor(state, data, "listing")
        require(data.get("reservation") == state.get("listing_reservation") and state.get("listing_reservation"),
                "开工回执须确认同批预约")
        if not state.get("listing_started"):
            acknowledge(state, "start", state["listing_reservation"])
            state["listing_started"] = True
            pair.update(phase="started", started_at=now)
    elif event in {"wake_attempt", "wake_result"}:
        kind, token = data["kind"], data["token"]
        item = mail(state, kind)
        if not item and state.get("mailbox", {}).get(kind, {}).get("ack") == token:
            actor(state, data)
            return
        require(item and item[2] == token and state.get(f"{item[1]}_thread") == data.get("target_thread"),
                "唤醒须使用本批持久交接号和已绑定的目标对话")
        actor(state, data, item[0])
        slot = state.setdefault("mailbox", {}).setdefault(kind, {})
        if not pending_mail(state, kind):
            return
        if event == "wake_attempt":
            if can_notify(state, kind):
                attempts = (slot.get("attempts", 0) if slot.get("token") == token else 0) + 1
                slot.update(token=token, attempts=attempts, status="sending", at=now,
                            retry_after=now + min(300, 15 * 2 ** min(attempts, 5)))
        else:
            require(slot.get("token") == token and data.get("result") in {"sent", "unknown", "unavailable"},
                    "请先登记本次唤醒，再记录宿主返回结果")
            slot["status"] = data["result"]
            slot["detail"] = str(data.get("detail", ""))[:2000]
    elif event.endswith("_received"):
        kind = event.removesuffix("_received")
        item = mail(state, kind)
        require(item, "没有可接收的交接")
        actor(state, data, item[1])
        ref = state[kind]
        require(Path(ref["path"]).is_file() and digest(Path(ref["path"])) == ref["sha256"], "交接文件已变化，请恢复原版")
        acknowledge(state, kind, data["sha256"])
    elif event in {"pairing_issue", "resolve_issue"}:
        role = actor(state, data)
        if event == "resolve_issue":
            clear_issue(state, role, data["action"])
        else:
            action = data["action"]
            require((action in {"create_listing", "reconcile_listing"} and role == "image" and not state.get("listing_thread"))
                    or (action.startswith("notify_") and pending_mail(state, action[7:])
                        and mail(state, action[7:])[0] == role), "此配对问题与当前对话和交接不符")
            report_issue(state, role, data)
    else:
        role = actor(state, data)
        state.setdefault("last_active", {})[role] = now


def signals(state):
    pair = state["pairing"]
    batch, name = state["batch_dir"], state["titles"]["listing"]
    operator = []
    for key, issue in state.get("issues", {}).items():
        action = issue["action"]
        stage = {"create_listing": "上架对话创建受阻", "reconcile_listing": "创建结果未知，原预约待核对",
                 "hook_setup": "本机自动续跑尚未启用", "template": "缺可用上架样板",
                 "prepare_listing": "上架预填缺资料", "apply_cloud": "正式上架表缺必填资料",
                 "poll_workbench": "原工作台任务需要处理"}.get(action, action)
        extra = ""
        if action.startswith("notify_") and (item := mail(state, action[7:])):
            target = state[item[1] + "_thread"]
            stage = "上架对话已建，消息无法送达" if item[1] == "listing" else "图像对话已建，消息无法送达"
            extra = (f"\n目标对话　{target}\n在该对话复制发送：请用 $htc-production 恢复 {batch}，"
                     f"接收这次交接 {item[2]}，读取自己的下一步继续。"
                     "\n运营也没有发消息权限时，请将这份提示交给项目管理员或能打开该对话的同事。")
        operator.append((issue["kind"], f"{stage}\n卡在哪里　{issue['detail']}\n影响　{issue['impact']}\n谁能处理　{issue['owner']}\n怎么恢复　{issue['remedy']}{extra}"))
    pending = None
    if pair["phase"] in {"reserved", "creating", "unknown", "bound"} or blocked(state, "image", "create_listing"):
        bound = state.get("listing_thread")
        phase = ("上架对话已建，尚未收到开工回执" if bound else
                 "创建结果待核对，请查原预约" if pair["phase"] in {"creating", "unknown"} else "上架对话等待创建")
        if bound:
            target = f"原上架对话 {bound}"
        elif pair["phase"] in {"creating", "unknown"}:
            target = f"在原宿主 {state['host_id']} 查预约及「{name}」，查清结果前保留原预约。"
        else:
            target = f"有创建权限的同事在商品目录找到或建立「{name}」"
        pending = (f"{phase}\n目标　{target}\n商品目录　{state['product_dir']}\n"
                   f"预约号　{state.get('listing_reservation', '')}\n"
                   f"若一直没有回执，打开目标对话发送下句。没有创建或发消息权限，请把本文件交给项目管理员或有权限的同事。\n"
                   f"请用 $htc-production 接手上架角色，读取 {batch}，核对预约号，登记开工回执并继续。")
        if bound and time.time() - pair.get("bound_at", time.time()) >= ACK_GRACE:
            operator.append(("follow_up", pending))
    for kind, slot in state.get("mailbox", {}).items():
        if kind != "start" and pending_mail(state, kind) and slot.get("attempts", 0) >= 3:
            source, target, token = mail(state, kind)
            operator.append(("follow_up", f"已多次联系，对话尚未签收 {kind}\n目标对话　{state[target+'_thread']}\n"
                             f"请在该对话发送：用 $htc-production 读取 {batch}，接收交接 {kind} {token} 并继续。"
                             "\n无法发消息时，请把此提示交给有该项目对话权限的同事。"))
    return pending, operator


def update_notice(path, text):
    if text is None:
        path.unlink(missing_ok=True)
        return
    content = (text.strip() + "\n").encode("utf-8-sig")
    if path.is_file() and path.read_bytes() == content:
        return
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".htc-notice-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def notices(state, write=False):
    pending, problems = signals(state)
    groups = {"【双对话进度】": [pending] if pending and not state.get("listing_thread") else [],
              "【待接手·上架对话】": [pending] if pending and state.get("listing_thread") else [],
              "【需处理·对话权限或接手】": [v for k, v in problems if k not in {"missing_material", "dependency_missing"}],
              "【需补资料】": [v for k, v in problems if k == "missing_material"],
              "【需处理·外部依赖】": [v for k, v in problems if k == "dependency_missing"]}
    result = []
    for prefix, entries in groups.items():
        batch_label = re.sub(r'[^\w. -]', '_', str(state['batch_id']))[:120]
        path = Path(state["product_dir"]) / f"{prefix}{batch_label}.txt"
        if entries:
            entries = [*entries, f"批次　{state['batch_dir']}\n图像对话　{state['image_thread']}\n"
                       f"上架对话　{state.get('listing_thread', '尚未绑定')}\n上架标题　{state['titles']['listing']}"]
            if pending and prefix == "【需处理·对话权限或接手】" and pending not in entries:
                entries.append(pending)
            if prefix == "【需补资料】" and state.get("missing_required"):
                entries.append("\n".join(f"{r['sku']}　{r['sheet']}!{r['cell']}　{r['label'] or r['field']}"
                                         for r in state["missing_required"]))
            result.append({"file": str(path), "message": "\n\n".join(entries),
                           "level": "progress" if prefix in {"【双对话进度】", "【待接手·上架对话】"} else "action"})
        if write:
            update_notice(path, "\n\n".join(entries) if entries else None)
    return result
