"""Durable HTC production state shared by the two local Codex chats."""
import errno
import json
import os
import re
import socket
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from artifacts import artifact, digest, read, reference, require
from gallery_quality import IMAGE_TYPES, check_plan, check_review

if os.name == "nt":
    import msvcrt
else:
    import fcntl

STATE = "插件批次状态.json"
RESULTS = "批次结果"


@contextmanager
def exclusive(path):
    # SMB byte-range locks and local locks are released when the process exits.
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
    descriptor, filename = tempfile.mkstemp(prefix=".htc-", dir=path.parent)
    temp = Path(filename)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def describe(state, changed=False):
    return {**state, "next": next_actions(state), "changed": changed}


def start(product_dir, batch_id, image_thread):
    product = Path(product_dir).resolve(strict=True)
    require(product.is_dir() and isinstance(batch_id, str)
            and re.fullmatch(r"[\w.-]{1,120}", batch_id) and batch_id not in {".", ".."}
            and not batch_id.endswith(".") and isinstance(image_thread, str)
            and image_thread.strip(), "请提供商品目录、有效批次编号和图像对话 ID")
    results = product / RESULTS
    results.mkdir(exist_ok=True)
    require(results.resolve().parent == product, "批次目录须位于商品目录下")
    with exclusive(results / ".htc-production.lock"):
        batch = (results / batch_id).resolve()
        require(batch.parent == results.resolve(), "批次目录须位于当前商品目录")
        if (batch / STATE).is_file():
            return describe(read(batch / STATE))
        running = [read(p) for p in results.glob(f"*/{STATE}")
                   if p.parent.resolve().parent == results.resolve()]
        active = [state for state in running if "listing_final" not in state or state.get("cleanup_pending")]
        require(len(active) <= 1, "同一商品已有多个运行批次，请通过批次绝对路径恢复")
        if active:
            return describe(active[0])
        batch.mkdir(exist_ok=True)
        state = {
            "schema_version": 1, "revision": 0, "batch_id": batch_id,
            "product": product.name, "product_dir": str(product), "batch_dir": str(batch),
            "workstation": socket.gethostname(), "image_thread": image_thread,
            "titles": {
                "image": f"{product.name}｜轮播图、PSD 与套图",
                "listing": f"{product.name}｜SKU 命名、图片命名与上架表",
            },
            "export": {"mode": "cloud", "format": "jpg", "width": 1000, "height": 1000,
                       "quality": 80, "ppi": 72},
            "request_id": str(uuid4()),
        }
        save(batch / STATE, state)
        return describe(state, changed=True)


def status(batch_dir):
    return describe(read(Path(batch_dir).resolve() / STATE))


def role_actions(state, role):
    if state.get("production_paused"):
        return ["paused"]
    blocks = state.get("continuation_blocks", {})
    if "listing_final" in state:
        if state.get("cleanup_pending") and role == "image":
            return [] if "finish_cleanup" in blocks.get(role, {}) else ["finish_cleanup"]
        return ["complete"]
    listing_blocks = blocks.get("listing", {})
    actions = []
    if role == "listing":
        if "cloud" in state:
            actions.append("apply_cloud")
        if not state.get("listing_started"):
            actions.append("confirm_listing_start")
        if "mapping" not in state or "listing_draft" not in state:
            actions.append("prepare_listing")
        if not actions:
            actions.append("wait_image_handoff")
    else:
        if "listing_thread" not in state:
            actions.append("reconcile_listing" if state.get("listing_reservation") else "dispatch_listing")
        if ("gallery" not in state
                or state.get("gallery_plan", {}).get("version", 0) > state["gallery"]["version"]):
            actions.append("make_gallery")
        elif "approval" not in state:
            sent = state.get("gallery_review_sent") == state["gallery"]["version"]
            actions.append("wait_gallery_review" if sent else "send_gallery_review")
        elif "psd" not in state:
            actions.append("verify_psd")
        elif "mapping" not in state and "prepare_listing" not in listing_blocks:
            actions.append("wait_sku_mapping")
        elif "mapping" in state and "workbench_batch_id" not in state:
            actions.append("submit_workbench")
        elif "workbench_batch_id" in state and "cloud" not in state:
            actions.append("poll_workbench")
        elif "cloud" in state and "listing_thread" in state and "apply_cloud" not in listing_blocks:
            actions.append("wait_listing_final" if state.get("cloud_handoff_sent") else "notify_listing_cloud")
    return [action for action in actions if action not in blocks.get(role, {})]


def next_actions(state):
    return list(dict.fromkeys(role_actions(state, "image") + role_actions(state, "listing")))


def role_of(state, thread):
    if not thread:
        return None
    if thread == state.get("image_thread"):
        return "image"
    if thread == state.get("listing_thread"):
        return "listing"
    return None


def review_psd(directory, data):
    psd = artifact(directory, data["psd"], {".psd"})
    review_file = artifact(directory, data["review"], {".json"})
    index_file = artifact(directory, review_file.parent / "evidence-index.json", {".json"})
    review, index = read(review_file), read(index_file)
    psd_ref = reference(psd)
    checksum = psd_ref["sha256"]
    require(review.get("quality_status") == "verified" and review.get("source_verified") is True
            and review.get("mapping_complete") is True and review.get("visual_pass") is True
            and review.get("psd_sha256") == index.get("psd_sha256") == checksum,
            "PSD 仍是候选、逐图验收未通过，或验收引用了其他版本")
    reviewed = review.get("results")
    require(isinstance(reviewed, list) and bool(reviewed)
            and all(row.get("prebuild") == row.get("actual_export") == "pass"
                    and row.get("observations") for row in reviewed), "PSD 缺逐实例原生实换结论")
    files = index.get("files")
    require(isinstance(files, dict) and bool(files), "PSD 缺实际导出证据")
    for filename, expected in files.items():
        require(digest(artifact(directory, review_file.parent / filename)) == expected,
                f"原生换图证据已变化：{filename}")
    trial_file = artifact(directory, data["workbench_trial"], {".json"})
    trial = read(trial_file)
    slots = trial.get("slots")
    required_slots = {str(row["scene"]) for row in reviewed}
    require(trial.get("psd_sha256") == checksum and trial.get("gray_layers_hidden") is True
            and isinstance(slots, dict) and bool(slots) and required_slots.issubset(slots),
            "PSD 缺当前版本的工作台图位试导或灰层检查")
    for slot, row in slots.items():
        require(re.fullmatch(r"[1-9][0-9]*", slot) and row.get("status") == "pass"
                and row.get("observations"), f"工作台试导图位 {slot} 需返修或补全复核")
        image = artifact(directory, trial_file.parent / row["path"], {".jpg", ".jpeg", ".png"})
        require(digest(image) == row.get("sha256"), f"工作台图位 {slot} 试导证据已变化")
    return {**psd_ref, "gallery_version": data["version"], "slots": sorted(map(int, slots)),
            "review": reference(review_file),
            "index": reference(index_file), "workbench_trial": reference(trial_file)}


def sku_keys(rows, with_urls=False):
    keys = set()
    require(isinstance(rows, list) and bool(rows), "SKU 图位清单为空")
    for row in rows:
        sku, slot = row.get("sku"), row.get("slot")
        require(isinstance(sku, str) and bool(sku.strip()) and type(slot) is int and slot > 0,
                "SKU 或图位格式无效")
        key = (sku, slot)
        require(key not in keys, f"重复的 SKU 图位：{sku} / {slot}")
        if with_urls:
            url = urlsplit(row.get("url") or "")
            require(url.scheme == "https" and url.hostname and url.username is None and url.password is None,
                    f"SKU 图位缺有效 HTTPS 图链：{sku} / {slot}")
        keys.add(key)
    return keys


def submission_inputs(state):
    psd, mapping = state.get("psd"), state.get("mapping")
    require(psd and mapping and digest(Path(psd["path"])) == psd["sha256"]
            and digest(Path(mapping["path"])) == mapping["sha256"], "须有未变化的 PSD 和 SKU 映射")
    keys = sku_keys(read(Path(mapping["path"])).get("items"))
    require({slot for _, slot in keys}.issubset(psd["slots"]), "SKU 图位包含尚未通过工作台试导的图位")
    return psd, keys


def validate_manifest(directory, state, filename):
    psd, expected = submission_inputs(state)
    file = artifact(directory, filename, {".json"})
    manifest = read(file)
    export = manifest["export"]
    settings = export["settings"]
    required = state["export"]
    require(export.get("mode") == required["mode"] and export.get("format") == required["format"]
            and all(settings.get(key) == required[key] for key in ("width", "height", "quality", "ppi")),
            "工作台清单须使用边套边传、JPG、1000×1000、质量 80 和 72 PPI")
    output = (file.parent / export["output"]).resolve()
    require(output.is_relative_to(directory) and output != directory, "套图输出路径须位于当前批次")
    template_slots = {}
    for template in manifest["templates"]:
        require(template["sha256"] == psd["sha256"] and template["template_id"] not in template_slots,
                "工作台模板须对应当前已通过实套的 PSD")
        template_slots[template["template_id"]] = [scene["slot"] for scene in template["scenes"]]
    rows = [{"sku": artwork["sku"], "slot": slot} for artwork in manifest["artworks"]
            for slot in template_slots[artwork["template_id"]]]
    require(sku_keys(rows) == expected, "工作台清单与本批 SKU 图位不一致")
    return file


def apply(directory, state, event, data):
    if event in {"pause_batch", "resume_batch", "continuation_blocked"}:
        role = role_of(state, data["thread_id"])
        require(role, "此对话没有绑定本批次")
        blocks = dict(state.get("continuation_blocks", {}))
        if event == "pause_batch":
            state["production_paused"] = True
        elif event == "resume_batch":
            state.pop("production_paused", None)
            if role in blocks:
                del blocks[role]
                state["continuation_blocks"] = blocks
        else:
            action, detail = data["action"], data["detail"]
            existing = blocks.get(role, {})
            require(isinstance(detail, str) and 0 < len(detail.strip()) <= 2000
                    and action not in {"paused", "complete", "wait_gallery_review", "wait_image_handoff"}
                    and (action in role_actions(state, role) or existing.get(action) == detail),
                    "请登记当前真实受阻的阶段及已尝试的恢复动作")
            blocks[role] = {**existing, action: detail}
            state["continuation_blocks"] = blocks
        return

    if event in {"reserve_listing", "bind_listing"}:
        require(data["image_thread"] == state["image_thread"], "当前对话不是该批次图像角色")
        if event == "reserve_listing":
            state.setdefault("listing_reservation", f"{state['batch_id']}-listing-start-v1")
        else:
            target = data["listing_thread"]
            require(state.get("listing_reservation") and isinstance(target, str) and target.strip()
                    and target != state["image_thread"], "请先登记分发，并使用真实上架对话 ID")
            require(state.get("listing_thread", target) == target, "本批次已绑定其他上架对话")
            state["listing_thread"] = target
        return

    if event in {"listing_started", "sku_mapping", "listing_draft_ready", "listing_finished"}:
        require(state.get("listing_thread") and data["listing_thread"] == state["listing_thread"],
                "当前对话不是该批次上架角色")

    if event == "listing_started":
        state["listing_started"] = True
    elif event == "listing_draft_ready":
        draft = artifact(directory, data["workbook"], {".xlsx", ".xlsm"})
        state["listing_draft"] = reference(draft)
    elif event == "gallery_plan":
        version = data["version"]
        require(type(version) is int and version > 0, "轮播策划版本须为正整数")
        file, _ = check_plan(directory, data["plan"], version)
        value = reference(file) | {"version": version}
        if value == state.get("gallery_plan"):
            return
        require("workbench_plan" not in state and "workbench_batch_id" not in state
                and version > state.get("gallery", {}).get("version", 0)
                and version >= state.get("gallery_plan", {}).get("version", 0), "请登记最新且尚未发审的轮播策划")
        state["gallery_plan"] = value
    elif event == "gallery":
        version = data["version"]
        require(type(version) is int and version > 0, "轮播版本须为正整数")
        overview = artifact(directory, data["overview"], IMAGE_TYPES)
        plan = state.get("gallery_plan")
        review = check_review(directory, version, plan, overview, data.get("review"))
        value = reference(overview) | {"version": version, "plan": plan, "review": review}
        if value == state.get("gallery"):
            return
        require("workbench_plan" not in state and "workbench_batch_id" not in state
                and version > state.get("gallery", {}).get("version", 0),
                "请使用新轮播版本。已提交工作台的批次需保留原版本")
        state["gallery"] = value
        state.pop("approval", None)
        state.pop("psd", None)
        state.pop("gallery_review_sent", None)
    elif event == "gallery_review_sent":
        gallery = state.get("gallery", {})
        require(data["image_thread"] == state["image_thread"]
                and type(data["version"]) is int and gallery.get("version") == data["version"]
                and state.get("gallery_plan", {}).get("version", data["version"]) == data["version"],
                "只能登记图像对话发出的当前轮播审核版本")
        if "review" in gallery:
            verify_gallery_review(directory, gallery)
        state["gallery_review_sent"] = data["version"]
    elif event == "approve_gallery":
        gallery = state.get("gallery", {})
        require(type(data["version"]) is int and gallery.get("version") == data["version"]
                and digest(Path(gallery["path"])) == gallery["sha256"] and isinstance(data.get("approval"), str)
                and data["approval"].strip()
                and state.get("gallery_plan", {}).get("version", data["version"]) == data["version"],
                "请登记当前轮播审核版本及用户的回复")
        if "review" in gallery and "approval" not in state:
            verify_gallery_review(directory, gallery)
        state.setdefault("approval", {"version": data["version"], "reply": data["approval"]})
    elif event == "psd_verified":
        require(type(data["version"]) is int and state.get("approval", {}).get("version") == data["version"],
                "当前轮播须先通过审核，再登记正式 PSD")
        value = review_psd(directory, data)
        require(("workbench_plan" not in state and "workbench_batch_id" not in state) or value == state.get("psd"),
                "工作台已提交，须保留已登记的 PSD")
        state["psd"] = value
    elif event == "sku_mapping":
        file = artifact(directory, data["mapping"], {".json"})
        keys = sku_keys(read(file).get("items"))
        value = reference(file) | {"images": len(keys)}
        require(("workbench_plan" not in state and "workbench_batch_id" not in state) or value == state.get("mapping"),
                "工作台已提交，须保留原 SKU 映射")
        state["mapping"] = value
    elif event == "workbench_planned":
        manifest = validate_manifest(directory, state, data["manifest"])
        value = reference(manifest) | {"plan_id": data["plan_id"]}
        require(re.fullmatch(r"[0-9a-f]{64}", value["plan_id"]) and state.get("workbench_plan", value) == value,
                "工作台计划无效或与原请求不同")
        state["workbench_plan"] = value
    elif event == "workbench_submitted":
        submission_inputs(state)
        batch_id = data["batch_id"]
        require(isinstance(batch_id, str) and batch_id.strip(), "须有实际工作台批次 ID")
        require(state.get("workbench_batch_id", batch_id) == batch_id, "本批已提交，继续查询原工作台批次")
        state["workbench_batch_id"] = batch_id
    elif event == "cloud_ready":
        file = artifact(directory, data["manifest"], {".json"})
        receipt = read(file)
        require(state.get("workbench_batch_id") and state["workbench_batch_id"] == receipt.get("batch_id")
                and receipt.get("ready_to_fill") is True and receipt.get("status") == "done",
                "云图回执须来自本批工作台且已完成")
        mapping = state["mapping"]
        require(digest(Path(mapping["path"])) == mapping["sha256"], "原 SKU 映射已变化")
        expected = sku_keys(read(Path(mapping["path"])).get("items"))
        actual = sku_keys(receipt.get("results"), with_urls=True)
        require(actual == expected, "云图明细的 SKU 与图位和本批映射不一致")
        value = reference(file) | {"images": len(actual)}
        require(state.get("cloud", value) == value, "本批已有其他云图回执")
        state["cloud"] = value
    elif event == "cloud_handoff_sent":
        cloud = state.get("cloud")
        require(data["image_thread"] == state["image_thread"]
                and role_of(state, data["listing_thread"]) == "listing"
                and cloud and data["manifest_sha256"] == cloud["sha256"], "云图通知必须绑定同批上架对话与已核对清单")
        state["cloud_handoff_sent"] = cloud["sha256"]
    elif event == "listing_finished":
        cloud = state.get("cloud")
        require(cloud and cloud["sha256"] == data.get("manifest_sha256")
                and digest(Path(cloud["path"])) == cloud["sha256"]
                and cloud["images"] == data.get("applied_count")
                and data.get("missing_required") == [], "缺少对应本批云图的完整应用回执或必填字段校验")
        workbook = artifact(directory, data["workbook"], {".xlsx", ".xlsm"})
        require(re.fullmatch(r"\S+-\S+ .+ \d{6}", workbook.stem), "正式表须使用 SKU 范围、品名和六位日期")
        value = reference(workbook) | {"applied_count": cloud["images"]}
        if "listing_final" not in state:
            state["cleanup_pending"] = True
        state["listing_final"] = value
    elif event == "production_finalized":
        require(data["image_thread"] == state["image_thread"] and "listing_final" in state,
                "正式表确认后由图像对话登记批次收口")
        state.pop("cleanup_pending", None)
    else:
        raise ValueError(f"未知的批次事件：{event}")


def verify_gallery_review(directory, gallery):
    require(digest(artifact(directory, gallery["path"], IMAGE_TYPES)) == gallery["sha256"],
            "轮播总览已变化，请重做自查")
    review = check_review(directory, gallery["version"], gallery["plan"], Path(gallery["path"]), gallery["review"]["path"])
    require(review == gallery["review"], "轮播自查报告已变化，请重做自查")


def record(batch_dir, event, data):
    directory = Path(batch_dir).resolve(strict=True)
    path = directory / STATE
    require(path.is_file() and directory.parent.name == RESULTS, "此目录没有插件登记的批次")
    with exclusive(directory / ".htc-production.lock"):
        current = read(path)
        require(current["batch_dir"] == str(directory), "批次目录与登记路径不一致")
        updated = dict(current)
        apply(directory, updated, event, data)
        changed = updated != current
        if changed:
            closing = current.get("cleanup_pending") and event in {
                "pause_batch", "resume_batch", "continuation_blocked", "production_finalized"
            }
            require("listing_final" not in current or closing, "此批已经收口，请在新批次继续")
            updated["revision"] += 1
            save(path, updated)
        return describe(updated, changed)
