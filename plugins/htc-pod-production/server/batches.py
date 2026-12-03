"""Resolve prepared products and recover durable identity before allocating new work."""
import re
import time
from datetime import date
from pathlib import Path
from uuid import uuid4

from artifacts import digest, read, require


STATE = "插件批次状态.json"
RESULTS = "批次结果"
LEGACY = "批次记录.json"
SCHEMA = 3


def product_root(location):
    from listing_delivery import TEMPLATE_DIRS
    path = Path(location).resolve(strict=True)
    require(path.is_dir(), "请选择已准备好的商品目录")
    for folder in (path, *path.parents):
        if any((folder / key).is_dir() for key in ("上架样板", "上架表模板", "上架模板", "产品资料", "印花", RESULTS)):
            return folder
        if any(p.name != "01_上架表" and p.is_dir() and re.sub(r"^\d+[_. -]*", "", p.name).casefold() in TEMPLATE_DIRS
               for p in folder.iterdir()):
            return folder
        if folder == path and any(p.is_file() and p.suffix.lower() in {".xlsx", ".xlsm"} for p in folder.iterdir()):
            from listing_delivery import discover_template
            discover_template(folder)
            return folder
    raise ValueError("找不到商品资料目录。请在有上架样板、产品资料或印花的商品目录启动")


def visible_directory(product, batch):
    today = date.today().strftime("%y%m%d")
    for path in product.glob("*第*批"):
        marker = path / "其他相关资料" / ".htc-batch"
        if marker.is_file() and marker.read_text(encoding="utf-8") == str(batch):
            return str(path)
    index = 1
    while True:
        folder = product / f"{today}第{index}批"
        try:
            folder.mkdir()
            break
        except FileExistsError:
            index += 1
    other = folder / "其他相关资料"
    other.mkdir()
    (other / ".htc-batch").write_text(str(batch), encoding="utf-8")
    return str(folder)


def get_any(obj, *keys):
    if isinstance(obj, dict):
        return next((obj[k] for k in keys if obj.get(k)), None)


def legacy_closed(old):
    status = str(old.get("status", "")).lower()
    cleanup = old.get("cleanup")
    return status in {"complete", "completed", "done", "已完成"} and (
        get_any(cleanup, "status") in {"done", "complete", "已完成"} or old.get("cleanup_done") is True)


def old_identity(path):
    old = read(path)
    return (str(get_any(old, "batch_id", "batchId", "id") or path.parent.name), old)


def import_old(file, product, hostname, image_thread):
    batch_id, old = old_identity(file)
    pair = old.get("pairing", {})
    wb = get_any(old, "workbenchJob", "workbench_job", "workbench", "taotu") or {}
    if not isinstance(wb, dict):
        wb = {"original": wb}
    job = (get_any(old, "workbench_batch_id", "workbenchBatchId") or
           get_any(wb, "batch_id", "batchId", "job_id", "jobId"))
    source_thread = get_any(old, "image_thread", "imageThread", "imageThreadId") or get_any(pair, "image_thread")
    listing = get_any(old, "listing_thread", "listingThread", "listingThreadId") or get_any(pair, "listing_thread")
    request = get_any(wb, "request_id", "requestId") or get_any(old, "source_request_id", "request_id", "requestId")
    state = {"batch_id": batch_id, "batch_dir": str(file.parent), "product": product.name, "product_dir": str(product),
             "workstation": hostname, "image_thread": source_thread or image_thread, "revision": 0,
             "request_id": request or str(uuid4()), "legacy_source": {"path": str(file), "sha256": digest(file)},
             "legacy_review": {"original_request_id": request, "first_sku": get_any(old, "firstSku", "first_sku", "sku"),
                               "sku_range": get_any(old, "skuRange", "sku_range"),
                               "mapping": get_any(old, "skuMapping", "sku_mapping", "mapping"),
                               "approval": get_any(old, "approval", "review"), "workbench": wb,
                               "final": get_any(old, "listingFinal", "listing_final"), "closed": legacy_closed(old)}}
    if listing and listing != state["image_thread"]:
        state["listing_thread"] = listing
    if job:
        state["workbench_batch_id"] = str(job)
    if wb or job or state["legacy_review"]["final"] or state["legacy_review"]["closed"]:
        state["legacy_reconcile"] = True
    return state


def upgrade(state, product, directory):
    if state.get("schema_version") == SCHEMA:
        return False
    require(int(state.get("schema_version", 0)) < SCHEMA, "此批次由较新版本写入，请用对应插件恢复")
    require(Path(state["batch_dir"]).resolve() == directory and Path(state["product_dir"]).resolve() == product,
            "批次原路径不符，请核对原记录")
    state["host_id"] = state.get("host_id") or state["workstation"]
    state["titles"] = {"image": f"{product.name}｜轮播图、PSD 与套图", "listing": f"{product.name}｜SKU 命名、图片命名与上架表"}
    state.setdefault("export", {"mode": "cloud", "format": "jpg", "width": 1000, "height": 1000,
                                "quality": 80, "ppi": 72})
    if not state.get("delivery_dir"):
        state["delivery_dir"] = visible_directory(product, directory)
    if state.get("listing_thread"):
        state.setdefault("listing_reservation", f"{state['batch_id']}-{state['request_id']}-listing")
    phase = "bound" if state.get("listing_thread") else "unknown" if state.get("listing_reservation") else "new"
    state["pairing"] = {"phase": phase, "since": time.time()}
    if phase == "bound":
        state["pairing"]["bound_at"] = time.time()
    old_evidence = {}
    for key in ("gallery", "gallery_plan", "approval", "gallery_review_sent", "psd", "mapping",
                "listing_draft", "cloud", "cloud_handoff_sent", "listing_final", "cleanup_pending", "listing_started"):
        if key in state:
            old_evidence[key] = state.pop(key)
    if old_evidence:
        state["previous_evidence"] = old_evidence
    if state.get("workbench_batch_id") or state.get("workbench_plan") or old_evidence.get("listing_final"):
        state["legacy_reconcile"] = True
    state.pop("continuation_blocks", None)  # Old free-text waits cannot suppress runnable work.
    state["schema_version"] = SCHEMA
    return True


def find_records(product):
    results = product / RESULTS
    return [p for p in results.glob("*/" + LEGACY)
            if p.parent.resolve().parent == results.resolve() and not (p.parent / STATE).exists()]
