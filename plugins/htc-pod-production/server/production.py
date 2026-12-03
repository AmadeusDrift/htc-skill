"""Persistent state and transitions for the two HTC production chats."""
import copy
import errno
import json
import os
import re
import socket
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
from zipfile import ZipFile

from artifacts import artifact, digest, read, reference, require
from batches import LEGACY, RESULTS, SCHEMA, STATE, find_records, import_old, legacy_closed, old_identity, product_root, upgrade
from gallery_messages import approved_reply, messages, sent_receipt
from gallery_quality import IMAGE_TYPES, check_plan, check_review
from pairing import (PAIR_EVENTS, acknowledge, actor, blocked, can_notify, clear_issue, mail, notices,
                     pairing_event, pending_mail, report_issue, role_of)

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextmanager
def exclusive(path):
    with path.open("ab+") as handle:
        until = time.monotonic() + 8
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                if time.monotonic() >= until:
                    raise TimeoutError("另一对话正在更新本批次，请重试原操作") from exc
                time.sleep(0.05)
        yield


def save(path, value):
    fd, filename = tempfile.mkstemp(prefix=".htc-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(filename, path)
    finally:
        Path(filename).unlink(missing_ok=True)


def discover(state):
    from listing_delivery import discover_template, freeze_template
    try:
        template = discover_template(Path(state["product_dir"]))
    except (ValueError, FileNotFoundError) as error:
        report_issue(state, "listing", {"action": "template", "kind": "missing_material",
            "detail": str(error), "owner": "商品资料负责人", "impact": "首 SKU、父子变体和正式上架表",
            "remedy": "将正确的原始类目工作簿放到商品的上架样板或上架表模板目录，在原批次刷新资料。"})
    else:
        previous = state.get("template")
        require(not previous or previous["sha256"] == template["sha256"] or "mapping" not in state,
                "正式 SKU 已登记，请恢复原样板或核对批次变更")
        state["template"] = freeze_template(Path(state["batch_dir"]), template)
        clear_issue(state, "listing", "template")


def template_stamp(product):
    from listing_delivery import TEMPLATE_DIRS
    candidates = []
    for path in product.iterdir():
        if path.is_dir() and path.name != "01_上架表" and re.sub(r"^\d+[_. -]*", "", path.name).casefold() in TEMPLATE_DIRS:
            candidates.extend(path.rglob("*.xls*"))
        elif path.is_file() and path.suffix.lower() in {".xlsm", ".xlsx"}:
            candidates.append(path)
    return sorted([str(p), p.stat().st_mtime_ns, p.stat().st_size] for p in candidates if p.is_file() and not p.name.startswith("~$"))


def active(state):
    return not state.get("finalized") if state.get("schema_version") == SCHEMA else (
        not state.get("listing_final") or state.get("cleanup_pending"))


def describe(state, changed=False, write_notices=False):
    by_role = {role: role_actions(state, role) for role in ("image", "listing")}
    handoffs = {}
    for kind in ("start", "prepare", "resume_image", "copy", "mapping", "cloud", "cleanup"):
        info = mail(state, kind)
        if info and pending_mail(state, kind):
            source, target, token = info
            handoffs[kind] = {"sender": source, "target_thread": state[target + "_thread"], "token": token}
    return {**state, "next": list(dict.fromkeys(by_role["image"] + by_role["listing"])),
            "next_by_role": by_role, "handoffs": handoffs, "notices": notices(state, write_notices), "changed": changed}


def start(product_dir, batch_id, image_thread, host_id=None):
    product = product_root(product_dir)
    require(isinstance(batch_id, str) and re.fullmatch(r"[\w.-]{1,120}", batch_id)
            and batch_id not in {".", ".."} and not batch_id.endswith(".")
            and isinstance(image_thread, str) and image_thread.strip(), "请提供有效批次编号和图像对话 ID")
    results = product / RESULTS
    results.mkdir(exist_ok=True)
    require(results.resolve().parent == product, "批次目录须位于商品目录下")
    with exclusive(results / ".htc-production.lock"):
        saved = [(p.parent, read(p)) for p in results.glob("*/" + STATE) if p.parent.resolve().parent == results]
        legacy = [(p, *old_identity(p)) for p in find_records(product)]
        selected = [(p, s) for p, s in saved if batch_id in (p.name, s.get("batch_id"))]
        old = [(p, s) for p, ident, s in legacy if batch_id in (p.parent.name, ident)]
        if not selected and not old:
            selected = [(p, s) for p, s in saved if active(s)]
            old = [(p, s) for p, _, s in legacy if not legacy_closed(s)]
        require(len(selected) + len(old) <= 1, "同商品有多个运行记录，请指定原批次编号")
        if selected:
            directory, _ = selected[0]
            return status(str(directory))
        if old:
            directory = old[0][0].parent
            state = import_old(old[0][0], product, socket.gethostname(), image_thread)
        else:
            directory = (results / batch_id).resolve()
            require(directory.parent == results, "此批次位于商品目录之外")
            require(not directory.exists() or not any(directory.iterdir()), "同名目录已有文件，请先核对原批次")
            directory.mkdir(exist_ok=True)
            state = {"revision": 0, "batch_id": batch_id, "product": product.name, "product_dir": str(product),
                     "batch_dir": str(directory), "workstation": socket.gethostname(), "image_thread": image_thread,
                     "request_id": str(uuid4())}
        if host_id:
            state["host_id"] = host_id
        upgrade(state, product, directory)
        discover(state)
        save(directory / STATE, state)
        return describe(state, changed=True, write_notices=True)


def load(directory):
    require(directory.parent.name == RESULTS, "请选择原商品目录内的插件批次")
    state = read(directory / STATE)
    require(Path(state["batch_dir"]).resolve() == directory, "批次目录与原记录不一致")
    if upgrade(state, directory.parent.parent, directory):
        discover(state)
        save(directory / STATE, state)
    return state


def status(batch_dir):
    directory = Path(batch_dir).resolve(strict=True)
    require((directory / STATE).is_file(), "请选择有插件批次状态的原目录")
    with exclusive(directory / ".htc-production.lock"):
        state = load(directory)
        if not state.get("template") and blocked(state, "listing", "template"):
            stamp = template_stamp(Path(state["product_dir"]))
            if stamp != state.get("last_template_scan", []):
                discover(state)
                state["last_template_scan"] = stamp
                state["revision"] += 1
                save(directory / STATE, state)
        if state.get("listing_final"):
            from listing_delivery import check_publication_receipt, verify_organized
            try:
                check_publication_receipt(directory, state)
                if state.get("finalized"):
                    verify_organized(directory, state)
            except (ValueError, OSError) as exc:
                state["delivery_problem"] = str(exc)
                try:
                    check_publication_receipt(directory, state)
                    state["cleanup_problem"] = True
                except (ValueError, OSError):
                    pass
                state["finalized"] = False
        return describe(state, write_notices=True)


def role_actions(state, role):
    if state.get("production_paused"):
        return ["paused"]
    if role == "listing" and not state.get("listing_thread"):
        return []
    if state.get("cleanup_problem"):
        return ["finish_cleanup"] if role == "image" else []
    if state.get("delivery_problem"):
        return ["repair_delivery"] if role == "listing" else []
    if state.get("finalized"):
        return ["complete"]
    actions = []
    if state.get("listing_final"):
        if role == "image":
            actions.append("finish_cleanup")
        elif can_notify(state, "cleanup"):
            actions.append("notify_cleanup")
        elif not blocked(state, "listing", "notify_cleanup") and not blocked(state, "image", "finish_cleanup"):
            actions.append("wait_cleanup")
    else:
        if role == "image":
            if not state.get("listing_thread"):
                phase = state["pairing"]["phase"]
                if not blocked(state, role, "create_listing"):
                    if state["pairing"].get("retry_after", 0) > time.time():
                        actions.append("wait_pairing")
                    else:
                        actions.append({"new": "dispatch_listing", "reserved": "create_listing"}.get(phase, "reconcile_listing"))
            elif not state.get("listing_started") and can_notify(state, "start"):
                actions.append("notify_start")
            elif not state.get("listing_started") and not blocked(state, role, "notify_start"):
                actions.append("wait_pairing")
            if can_notify(state, "prepare"):
                actions.append("notify_prepare")
            if state.get("legacy_reconcile"):
                actions.append("reconcile_legacy")
            if state.get("legacy_native_mapping") and not state.get("cloud"):
                actions.append("poll_workbench")
            if not state.get("gallery"):
                actions.append("make_gallery")
            elif not state.get("approval"):
                actions.append("wait_gallery_review" if state.get("review_receipt") else "send_gallery_review")
            elif not state.get("psd"):
                actions.append("verify_psd")
            elif not state.get("mapping"):
                if state.get("listing_started") and not blocked(state, "listing", "template") and not blocked(
                    state, "listing", "prepare_listing") and not blocked(state, "image", "notify_prepare"):
                    actions.append("wait_sku_mapping")
            elif not state.get("workbench_batch_id") and not state.get("legacy_reconcile"):
                actions.append("submit_workbench")
            elif state.get("workbench_batch_id") and not state.get("cloud") and not state.get("legacy_reconcile") and not state.get("legacy_native_mapping"):
                actions.append("poll_workbench")
            if state.get("gallery") and not state.get("copy"):
                actions.append("publish_copy")
            for kind in ("copy", "cloud"):
                if can_notify(state, kind):
                    actions.append("notify_" + kind)
            if pending_mail(state, "mapping"):
                actions.append("receive_mapping")
            if state.get("cloud") and state.get("copy") and state.get("listing_started") and not any(
                blocked(state, "listing", a) for a in ("template", "prepare_listing", "apply_cloud")):
                if not any(blocked(state, "image", "notify_" + k) and pending_mail(state, k) for k in ("copy", "cloud")):
                    actions.append("wait_listing_final")
        else:
            if not state.get("listing_started"):
                return ["confirm_listing_start"]
            if not state.get("mapping") or not state.get("listing_draft"):
                if not blocked(state, role, "template"):
                    actions.append("prepare_listing")
            if pending_mail(state, "copy"):
                actions.append("receive_copy")
            if pending_mail(state, "cloud"):
                actions.append("receive_cloud")
            if can_notify(state, "mapping"):
                actions.append("notify_mapping")
            if can_notify(state, "resume_image"):
                actions.append("notify_resume_image")
            if all(state.get(k) for k in ("approval", "psd", "copy", "cloud", "mapping", "listing_draft")) and not any(
                pending_mail(state, k) for k in ("copy", "cloud")):
                actions.append("apply_cloud")
            if not actions and not state.get("issues") and not (
                    state.get("review_receipt") and not state.get("approval")):
                actions.append("wait_image_handoff")
    return [a for a in actions if not blocked(state, role, a)]


def next_actions(state):
    return list(dict.fromkeys(role_actions(state, "image") + role_actions(state, "listing")))


def validate_manifest(directory, state, filename):
    from production_inputs import validate_manifest as check
    require(not state.get("legacy_reconcile"), "先核对此批历史工作台请求")
    require_current_review(directory, state)
    return check(directory, state, filename)


def verify_gallery_review(directory, gallery):
    require(digest(artifact(directory, gallery["path"], IMAGE_TYPES)) == gallery["sha256"], "轮播总览已变化")
    review = check_review(directory, gallery["version"], gallery["plan"], Path(gallery["path"]), gallery["review"]["path"])
    require(review == gallery["review"], "轮播自查或图像证据已变化，请重做自查")


def require_current_review(directory, state):
    gallery = state.get("gallery", {})
    version = gallery.get("version")
    require(version and state.get("approval", {}).get("version") == version
            and state.get("review_receipt", {}).get("version") == version
            and state["gallery_plan"]["version"] == version, "须先实际发出并通过当前轮播审核版本")
    verify_gallery_review(directory, gallery)


def reserve_skus(directory, state, mapping):
    rows = read(Path(mapping["path"]))["items"]
    skus = {str(s).casefold() for row in rows for s in (row["sku"], row.get("parent_sku")) if s}
    product = Path(state["product_dir"])
    registry = Path(os.environ.get("HTC_SKU_REGISTRY_DIR") or product.parent / ".htc-sku")
    registry.mkdir(exist_ok=True, parents=True)
    owner = state["request_id"]
    with exclusive(registry / "allocation.lock"):
        path = registry / "allocation.json"
        claims = read(path) if path.exists() else {}
        require(not any(s in claims and claims[s] != owner for s in skus), "SKU 已被其他批次占用，请核对原批次和起号")
        for p in directory.parent.glob("*/" + STATE):
            if p.parent == directory:
                continue
            other = read(p)
            prior = other.get("mapping") or other.get("previous_evidence", {}).get("mapping")
            if prior and Path(prior["path"]).is_file():
                used = {str(r[k]).casefold() for r in read(Path(prior["path"])).get("items", [])
                        for k in ("sku", "parent_sku") if r.get(k)}
                require(not used & skus, "同商品历史批次已使用这些 SKU")
        claims.update(dict.fromkeys(skus, owner))
        save(path, claims)


def apply(directory, state, event, data):
    if event == "installation_checked":
        actor(state, data, "image")
        info = data["result"]
        state["installation"] = info
        if info.get("ready") is False:
            report_issue(state, "image", {"kind": "authorization_missing", "action": "hook_setup",
                "detail": "此项目的自动续跑 Hook 尚未启用或信任", "owner": "本机 Codex 用户或项目管理员",
                "remedy": "打开 Codex 设置的 Hooks 或输入 /hooks，核对 HTC 插件后信任 Stop Hook，回到原商品对话恢复。"})
        elif info.get("ready"):
            clear_issue(state, "image", "hook_setup")
        return
    if event in PAIR_EVENTS:
        pairing_event(state, event, data)
        return
    if event in {"pause_batch", "resume_batch", "continuation_blocked", "refresh_inputs"}:
        role = actor(state, data)
        if event == "pause_batch":
            state["production_paused"] = True
        elif event == "resume_batch":
            state.pop("production_paused", None)
            if data.get("action"):
                clear_issue(state, role, data["action"])
        elif event == "refresh_inputs":
            discover(state)
        else:
            require(data["action"] in role_actions(state, role) or blocked(state, role, data["action"]),
                    "请选择本角色正在执行的阶段")
            report_issue(state, role, data)
        return
    require(not state.get("production_paused"), "批次已暂停，在原对话恢复后继续")
    listing_events = {"sku_mapping", "listing_draft_ready", "listing_finished"}
    if event in listing_events:
        actor(state, data, "listing")
        require(state.get("listing_started"), "请先登记本批上架对话的开工回执")
    if event in {"gallery_plan", "gallery", "gallery_review_sent", "approve_gallery", "psd_verified",
                 "copy_published", "production_finalized", "legacy_recovered"}:
        actor(state, data, "image")
    if event in {"gallery_plan", "gallery"}:
        version = data["version"]
        require(type(version) is int and version > 0, "轮播版本须为正整数")
        if event == "gallery_plan":
            file, _ = check_plan(directory, data["plan"], version)
            value = reference(file) | {"version": version}
            if value == state.get("gallery_plan"):
                return
        else:
            overview = artifact(directory, data["overview"], IMAGE_TYPES)
            plan = state.get("gallery_plan")
            require(plan and plan["version"] == version, "请先登记同版轮播策划")
            review = check_review(directory, version, plan, overview, data.get("review"))
            if state.get("mapping"):
                variants = {row["variant"] for row in read(Path(state["mapping"]["path"]))["items"]}
                require(variants == set(review["contact_sheets"]), "完整首套须覆盖 SKU 映射的每一种规格")
            value = reference(overview) | {"version": version, "plan": plan, "review": review}
            if state.get("gallery") and all(state["gallery"].get(k) == v for k,v in value.items()):
                return
        recovering = bool(state.get("legacy_reconcile") or (state.get("legacy_native_mapping") and not state.get("psd")))
        require(recovering or (not state.get("workbench_submit_intent") and not state.get("workbench_batch_id")),
                "原工作台提交已开始，请继续原请求，不能替换当前批次版本")
        threshold = state.get("gallery_plan" if event == "gallery_plan" else "gallery", {}).get("version", 0)
        require(version > threshold, "轮播改版须使用更高的新版本")
        if not recovering:
            state.pop("workbench_plan", None)
        for key in ("approval", "psd", "review_receipt", "gallery_review_sent", "gallery"):
            state.pop(key, None)
        if event == "gallery_plan":
            state[event] = value
        else:
            try:
                cursor = len(messages(state))
            except ValueError:
                cursor = 0  # The host may still be creating this new rollout.
            state[event] = value | {"registered_at": time.time(), "message_cursor": cursor}
    elif event == "gallery_review_sent":
        gallery = state.get("gallery", {})
        require(data["version"] == gallery.get("version") == state["gallery_plan"]["version"], "请发出当前轮播审核版本")
        verify_gallery_review(directory, gallery)
        state["review_receipt"] = sent_receipt(state)
        state["gallery_review_sent"] = data["version"]
    elif event == "approve_gallery":
        require(state.get("gallery") and data["version"] == state["gallery"]["version"], "请登记当前轮播审核版本")
        verify_gallery_review(directory, state["gallery"])
        if not state.get("approval"):
            state["approval"] = approved_reply(state, data["approval"])
    elif event == "psd_verified":
        from production_inputs import review_psd
        require_current_review(directory, state)
        require(data["version"] == state["gallery"]["version"], "请验证当前轮播版本的 PSD")
        value = review_psd(directory, data, state["gallery"])
        if state.get("legacy_native_mapping") and not state.get("psd"):
            original = {t["template_id"]:t["sha256"] for t in read(Path(state["workbench_plan"]["path"]))["templates"]}
            require(original == {t["template_id"]:t["sha256"] for t in value["templates"].values()}, "历史任务须验收原模板和 PSD")
        else:
            require(not state.get("workbench_submit_intent") or state.get("psd") == value, "提交后请沿用原 PSD")
        state["psd"] = value
    elif event == "copy_published":
        file = artifact(directory, data["copy"], {".json"})
        payload = read(file)
        # Use the validator shipped in this release's coordination skill.
        from packaged import copy_version
        version = copy_version(payload, state["batch_id"])
        value = reference(file) | {"version": version}
        require(value == state.get("copy") or version > state.get("copy", {}).get("version", 0), "文案换版须提高版本号")
        state["copy"] = value
    elif event == "sku_mapping":
        from production_inputs import validate_mapping
        from listing_delivery import validate_template_mapping
        require(state.get("template"), "请先登记有效上架样板")
        value = validate_mapping(directory, data["mapping"], Path(state["product_dir"]))
        from packaged import check_keyword
        mapping = read(Path(value["path"]))
        for row in (*mapping.get("products", []), *mapping["items"]):
            if row.get("keyword"):
                check_keyword(row["keyword"])
        validate_template_mapping(directory, state, mapping_path=value["path"])
        if state.get("legacy_native_mapping") and not state.get("mapping"):
            from legacy_recovery import match_mapping
            match_mapping(directory, state, value)
        else:
            require(not state.get("workbench_submit_intent") or value == state.get("mapping"), "原请求已锁定 SKU 映射")
        reserve_skus(directory, state, value)
        state["mapping"] = value
        gallery = state.get("gallery")
        if gallery and set(gallery["review"]["contact_sheets"]) != {
                row["variant"] for row in read(Path(value["path"]))["items"]}:
            require(not state.get("workbench_submit_intent"), "原任务的规格已冻结")
            for key in ("gallery", "approval", "psd", "workbench_plan", "review_receipt", "gallery_review_sent"):
                state.pop(key, None)
    elif event == "listing_draft_ready":
        draft = artifact(directory, data["workbook"], {".xlsx", ".xlsm"})
        with ZipFile(draft) as archive:
            require("xl/workbook.xml" in archive.namelist(), "草稿不是有效的 Excel 工作簿")
        require(state.get("template") and draft.suffix.lower() == Path(state["template"]["path"]).suffix.lower(),
                "草稿须使用本批样板格式")
        if state.get("mapping"):
            from listing_delivery import validate_template_mapping
            validate_template_mapping(directory, state, draft_path=draft)
        state["listing_draft"] = reference(draft)
        clear_issue(state, "listing", "apply_cloud")
    elif event == "workbench_planned":
        file = validate_manifest(directory, state, data["manifest"])
        value = reference(file) | {"plan_id": data["plan_id"]}
        require(re.fullmatch(r"[0-9a-f]{64}", value["plan_id"]) and state.get("workbench_plan", value) == value,
                "工作台计划与当前批次不符")
        state["workbench_plan"] = value
    elif event == "workbench_replanned":
        from workbench import check_plan_refresh
        state["workbench_plan"] = check_plan_refresh(directory, state, data)
        state.pop("workbench_submit_intent", None)
    elif event == "workbench_submit_intent":
        from workbench import already_accepted, request_for
        plan = state["workbench_plan"]
        if not already_accepted(directory, state, data):
            validate_manifest(directory, state, plan["path"])
            require(plan["sha256"] == digest(Path(plan["path"])), "工作台清单已变更")
        require(data["plan_id"] == plan["plan_id"] and data["request_id"] == request_for(state), "工作台原请求已变更")
        state["workbench_submit_intent"] = {k: data[k] for k in ("plan_id", "request_id")}
    elif event == "workbench_submitted":
        from workbench import check_submission
        require(state.get("workbench_submit_intent"), "请通过原生工作台提交已冻结的原请求")
        check_submission(directory, state, data["batch_id"])
        require(state.get("workbench_batch_id", data["batch_id"]) == data["batch_id"], "请恢复原工作台任务")
        state["workbench_batch_id"] = data["batch_id"]
    elif event == "cloud_ready":
        from workbench import check_cloud_receipt
        value = check_cloud_receipt(directory, state, artifact(directory, data["manifest"], {".json"}))
        require(state.get("cloud", value) == value, "本批已有其他云图回执")
        state["cloud"] = value
    elif event == "listing_finished":
        from listing_delivery import validate_and_publish, MissingRequired
        require_current_review(directory, state)
        require(state.get("psd"), "正式表须有本批通过的 PSD 与实套")
        require(not state.get("legacy_reconcile") and all(k in state for k in ("cloud", "copy", "listing_draft", "mapping"))
                and not pending_mail(state, "cloud") and not pending_mail(state, "copy"), "请先接收本批文案与云图回执")
        try:
            state["listing_final"] = validate_and_publish(directory, state, data)
        except MissingRequired as exc:
            report_issue(state, "listing", {"kind": "missing_material", "action": "apply_cloud",
                "detail": str(exc)[:2000], "impact": "、".join(dict.fromkeys(item["sku"] for item in exc.items)),
                "owner": "商品资料负责人", "remedy": "按列出的 SKU、字段和行补原始资料，上架对话填入原草稿并重新登记 listing_draft_ready。"})
            state["missing_required"] = exc.items
            return
        clear_issue(state, "listing", "apply_cloud")
        state.pop("missing_required", None)
        state["cleanup_pending"] = True
    elif event == "production_finalized":
        from listing_delivery import organize_delivery, check_publication_receipt
        require(state.get("listing_final"), "请先实际发布正式表")
        state["organized"] = organize_delivery(directory, state)
        check_publication_receipt(directory, state)
        acknowledge(state, "cleanup", state["listing_final"]["sha256"])
        state.pop("cleanup_pending", None)
        state["finalized"] = True
        state["issues"] = {}
    elif event == "legacy_recovered":
        from legacy_recovery import recover
        recover(directory, state, data)
    else:
        raise ValueError(f"未知的批次事件：{event}")


def record(batch_dir, event, data):
    directory = Path(batch_dir).resolve(strict=True)
    require((directory / STATE).is_file() and directory.parent.name == RESULTS, "请选择插件登记的批次")
    if event == "legacy_recovered":
        from legacy_recovery import prepare
        snapshot = status(directory)
        actor(snapshot, data, "image")
        data = dict(data, _verified_legacy=prepare(directory, snapshot, data))
    with exclusive(directory / ".htc-production.lock"):
        current = load(directory)
        if event == "listing_finished" and current.get("listing_final"):
            actor(current, data, "listing")
            from listing_delivery import check_publication_receipt
            try:
                check_publication_receipt(directory, current)
            except FileNotFoundError:
                pass  # Rebuild a lost file only against the original custody record.
            else:
                return describe(current, write_notices=True)
        if current.get("listing_final") and event not in (PAIR_EVENTS | {"listing_finished", "production_finalized",
                "pause_batch", "resume_batch", "continuation_blocked"}):
            raise ValueError("本批已有正式表，请核对本批收口状态")
        require(event != "release_listing" or not current.get("listing_final"), "上架已完成，请在原批次收口")
        if event == "production_finalized" and current.get("finalized"):
            from listing_delivery import verify_published, verify_organized
            verify_published(directory, current)
            try:
                verify_organized(directory, current)
            except (ValueError, OSError):
                actor(current, data, "image")
                current["cleanup_pending"] = True
            else:
                return describe(current, write_notices=True)
        updated = copy.deepcopy(current)
        apply(directory, updated, event, data)
        if event == "listing_finished" and current.get("finalized") and updated.get("cleanup_pending"):
            updated.pop("finalized", None)
        changed = updated != current
        if changed:
            thread = data.get("thread_id") or data.get("image_thread") or data.get("listing_thread")
            writer = role_of(updated, thread)
            if writer:
                updated.setdefault("last_active", {})[writer] = time.time()
            updated["revision"] += 1
            save(directory / STATE, updated)
        return describe(updated, changed, write_notices=True)

