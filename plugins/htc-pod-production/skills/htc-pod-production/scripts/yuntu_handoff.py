"""Maintain the image role's per-batch takeover manifest. All source operations are read-only."""

import argparse
from contextlib import contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path, PureWindowsPath
import re
import sqlite3
import subprocess
import tempfile
from urllib.parse import urlsplit
import uuid

import taotu_source as source
from taotu_source import read, require


NAME = "云图接管清单.json"
DIGEST = re.compile("[a-f0-9]{64}")


@contextmanager
def writer(folder):
    folder.mkdir(exist_ok=True)
    with (folder / ".云图接管锁").open("a+b") as lock:
        lock.seek(0, os.SEEK_END)
        if lock.tell() == 0:
            lock.write(b"0")
            lock.flush()
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield
        finally:
            lock.seek(0)
            if os.name == "nt":
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def save(path, data):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
            temporary = Path(out.name)
            out.write((json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def key(row):
    sku, slot = row["sku"], row["slot"]
    require(isinstance(sku, str) and sku.strip() == sku and sku and type(slot) is int and 1 <= slot <= 9,
            "SKU 或平台图位无效")
    return sku, slot


def relative(value):
    require(isinstance(value, str), "缺少预期的成品相对路径")
    path = PureWindowsPath(value)
    require(not path.anchor and ".." not in path.parts and path.suffix.lower() in (".jpg", ".jpeg")
            and all(":" not in p for p in path.parts), "无效的成品相对路径")
    return path.as_posix()


def prepare(path, args):
    cap, preflight = read(args.capabilities), read(args.preflight)
    plan_id = preflight["plan_id"]
    require(isinstance(plan_id, str) and DIGEST.fullmatch(plan_id), "原预检 plan_id 无效")
    root = Path(cap["data_root"]).resolve(strict=True)
    plan = read(root / "automation-plans" / (plan_id + ".json"))
    explicit = plan["explicit"]
    require(explicit["mode"] == "cloud", "仅原有 cloud 任务需要备用传图清单")
    output = path.parent / "成品图"
    require(output.resolve() == output and Path(plan["output"]).is_absolute()
            and Path(plan["output"]).resolve() == output == Path(plan["cloud"]["localOutput"]).resolve(),
            "预检输出位置与本批成品图目录不符")
    api = read(args.cloud_config)["apiBase"].rstrip("/")
    origin = urlsplit(api)
    require(origin.scheme == "https" and origin.hostname and not (origin.username or origin.password or
            origin.path or origin.query or origin.fragment), "云图配置需要 HTTPS 服务源")
    results = []
    keys, paths = set(), set()
    for row in explicit["rows"]:
        sku, slot = key(row)
        rel = relative(row["file"])
        require((sku.casefold(), slot) not in keys and rel.casefold() not in paths, "预检的 SKU 图位或路径重复")
        keys.add((sku.casefold(), slot))
        paths.add(rel.casefold())
        results.append(dict(sku=sku, slot=slot, template_id=row["template_id"], scene_id=row["scene_id"],
                            expected_relative_path=rel, relative_path=rel, local_path=None, sha256=None, url=None))
    require(type(preflight["image_count"]) is int and len(results) == preflight["image_count"] > 0,
            "预检总数与完整计划不符")
    require(bool(args.request_id.strip()), "原提交号为空")
    header = dict(schema_version=1, plan_id=plan_id, source_request_id=args.request_id,
                  source_data_root=str(root), source_scope=source.scope(plan["cloud"]),
                  source_api_base=api, image_count=len(results), output_root=str(output))
    if path.exists():
        previous = read(path)
        require(all(previous[k] == v for k, v in header.items()), "已有清单归属其他请求、计划或权限")
        return previous
    ledger = dict(header, batch_id=None, render="planned", upload="waiting", handoff_state="observing",
                  request_id=str(uuid.uuid4()), confirmed_count=0, results=results)
    save(path, ledger)
    return ledger


def local_relative(root, value):
    require(isinstance(value, str) and Path(value).is_absolute(), "缺少本批成品的绝对路径")
    path = Path(value)
    require(root in path.parents and path.resolve() == path and root.resolve() == root,
            "成品路径越过本批输出目录或经过重定向")
    return relative(path.relative_to(root).as_posix())


def merge(ledger, page):
    require(ledger["handoff_state"] != "released", "已经交接给云图，须查询已登记的备用任务")
    require(ledger["batch_id"] and page["batch_id"] == ledger["batch_id"]
            and type(page["image_count"]) is int and page["image_count"] == ledger["image_count"]
            and page.get("total", page["image_count"]) == ledger["image_count"], "明细批次或总数不符")
    rows = page["results"]
    require(isinstance(rows, list), "工作台明细格式无效")
    indexed = {key(r): r for r in ledger["results"]}
    seen = set()
    root = Path(ledger["output_root"])
    for row in rows:
        position = key(row)
        require(position in indexed and position not in seen, "明细包含计划外或重复的 SKU 图位")
        seen.add(position)
        saved = indexed[position]
        require(relative(row["relative_path"]) == saved["expected_relative_path"]
                and all(row[k] == saved[k] for k in ("scene_id", "template_id")), "原图位映射或预期路径不符")
        digest, local, url = row.get("sha256"), row.get("local_path"), row.get("url")
        if digest is None and local is None and url is None:
            continue
        require(isinstance(digest, str) and DIGEST.fullmatch(digest) and local, "明细缺少成品路径或 SHA-256")
        actual = local_relative(root, local)
        expected = PureWindowsPath(saved["expected_relative_path"]).parts
        require(PureWindowsPath(actual).parts[-len(expected):] == expected, "实际路径与工作台的预期路径不符")
        if saved["sha256"]:
            require(saved["sha256"] == digest and Path(saved["local_path"]) == Path(local), "已登记的成品发生变化")
        if url is not None:
            prefix = ledger["source_api_base"] + "/img/"
            require(isinstance(url, str) and url.startswith(prefix) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", url[len(prefix):])
                    and saved["url"] in (None, url), "云图来源或已确认链接发生变化")
            saved["url"] = url
        saved.update(sha256=digest, local_path=str(Path(local)), relative_path=actual)
    count = page.get("confirmed_count", 0)
    require(type(count) is int and 0 <= count <= ledger["image_count"], "原工作台的已确认数无效")
    ledger["confirmed_count"] = max(ledger["confirmed_count"], count)
    ledger.update(render=page["render"], upload=page["upload"])
    if page["upload"] in source.PAUSED or page["render"] in source.PAUSED:
        ledger["handoff_state"] = "user_paused"


def refresh(path, ledger):
    record = source.live(ledger)
    total = ledger["image_count"]
    offset = 0
    while offset < total:
        page = source.request(record, "/api/automation/v1/get_batch",
                              dict(batch_id=ledger["batch_id"], summary_only=False, offset=offset, limit=200))
        if page.get("manifest_path"):
            source_file = Path(ledger["source_data_root"]) / "automation-batches" / ledger["batch_id"] / "results.json"
            require(Path(page["manifest_path"]).resolve(strict=True) == source_file.resolve(strict=True),
                    "工作台结果文件归属其他批次")
            full = read(source_file)
            require(len(full["results"]) == total, "工作台的完整清单截断")
            merge(ledger, full)
            save(path, ledger)
            break
        size = len(page["results"])
        require(page["offset"] == offset and 0 < size <= min(200, total - offset),
                "原任务分页中断或偏移不符")
        merge(ledger, page)
        save(path, ledger)
        offset += size


def verify_files(ledger):
    root = Path(ledger["output_root"])
    locations, urls = set(), set()
    for row in ledger["results"]:
        rel = local_relative(root, row["local_path"])
        require(rel == row["relative_path"] and rel.casefold() not in locations and row["sha256"],
                "图位缺少已登记的唯一成品或摘要")
        locations.add(rel.casefold())
        path = Path(row["local_path"])
        require(path.is_file() and 3 <= path.stat().st_size <= 50 * 1024**2, f"成品缺失或大小无效 {path}")
        with path.open("rb") as stream:
            require(stream.read(3) == bytes.fromhex("ff d8 ff"), f"成品 JPG 格式无效 {path}")
            stream.seek(0)
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        require(digest == row["sha256"], f"成品 SHA-256 不符 {row['sku']} / {row['slot']}")
        if row["url"]:
            require(row["url"] not in urls, "多个本批图位共用同一原上传回执")
            urls.add(row["url"])
    require(len(locations) == ledger["image_count"], "批次成品数量不符")
    return len(urls)


def release(path, ledger, args):
    require(ledger["handoff_state"] != "user_paused", "本批已暂停，等待用户继续")
    recovery = read(args.recovery)
    require(recovery["batch_id"] == ledger["batch_id"] and recovery["export_id"] == ledger["source_export_id"]
            and recovery["action"] in ("retry", "reconnect") and recovery["outcome"] in ("failed", "unavailable")
            and isinstance(recovery["detail"], str) and recovery["detail"].strip()
            and recovery["cloud_authorized"] is True and recovery["user_paused"] is False,
            "缺少同批原任务恢复失败及既有云图授权的依据")
    cap = read(args.yuntu_capabilities)
    account = cap["account_scope"]
    require(ledger["source_scope"] == source.PSD_SCOPE and cap["schema_version"] == 1
            and {"submit_upload", "get_upload"} <= set(cap["tools"])
            and cap["service"]["reachable"] is True and cap["service"]["upload_available"] is True
            and cap["service"]["api_base"].rstrip("/") == ledger["source_api_base"]
            and account["account"] == source.PSD_SCOPE["operator_id"] and account["group"] == source.PSD_SCOPE["group_id"],
            "备用服务不可用或账号、组、上传能力与本批不符")
    job = source.queue_job(ledger, ledger["batch_id"])
    status, _ = source.check_quiescent(ledger, job, args.offline)
    if ledger["handoff_state"] != "released":
        # Merge the stopped producer's last durable receipts, including writes after the last poll.
        rows = source.durable_results(ledger, job)
        merge(ledger, dict(batch_id=ledger["batch_id"], image_count=ledger["image_count"], render="done",
                           upload=status, results=rows))
        save(path, ledger)
    count = verify_files(ledger)
    status, confirmed = source.check_quiescent(ledger, source.queue_job(ledger, ledger["batch_id"]), args.offline)
    require(count >= max(confirmed, ledger["confirmed_count"]), "原任务已有回执尚未归集，请恢复最新明细")
    if ledger["handoff_state"] != "released":
        ledger.update(render="done", upload=status, confirmed_count=count, handoff_state="released",
                      recovery={k: recovery[k] for k in ("action", "outcome", "detail")})
        save(path, ledger)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("batch_dir", type=Path)
    commands = cli.add_subparsers(dest="action", required=True)
    prep = commands.add_parser("prepare")
    for name in ("preflight", "capabilities", "cloud-config"):
        prep.add_argument("--" + name, type=Path, required=True)
    prep.add_argument("--request-id", required=True)
    commands.add_parser("bind").add_argument("--batch-id", required=True)
    commands.add_parser("merge").add_argument("--page", type=Path, required=True)
    for name in ("refresh", "pause", "resume"):
        commands.add_parser(name)
    gate = commands.add_parser("release")
    gate.add_argument("--recovery", type=Path, required=True)
    gate.add_argument("--yuntu-capabilities", type=Path, required=True)
    gate.add_argument("--offline", action="store_true")
    args = cli.parse_args()
    try:
        root = args.batch_dir.resolve(strict=True)
        folder = root / "套图交付"
        require(folder.resolve() == folder, "本批套图交付目录经重定向")
        path = folder / NAME
        with writer(folder):
            if args.action == "prepare":
                ledger = prepare(path, args)
            else:
                ledger = read(path)
                require(ledger["schema_version"] == 1 and Path(ledger["output_root"]) == folder / "成品图",
                        "清单路径与当前批次目录不符")
                if args.action == "release":
                    release(path, ledger, args)
                else:
                    require(ledger["handoff_state"] != "released", "已接管，请操作已登记的云图任务")
                    if args.action == "bind":
                        require(ledger["batch_id"] in (None, args.batch_id), "清单已绑定其他批次")
                        job = source.queue_job(ledger, args.batch_id)
                        ledger.update(batch_id=args.batch_id, source_export_id=job["cloudId"])
                    elif args.action == "merge":
                        merge(ledger, read(args.page))
                    elif args.action == "refresh":
                        require(ledger["batch_id"], "请先绑定原任务")
                        refresh(path, ledger)
                    else:
                        ledger["handoff_state"] = "user_paused" if args.action == "pause" else "observing"
                    if args.action != "refresh":
                        save(path, ledger)
        print(json.dumps(dict(manifest_path=str(path), batch_id=ledger["batch_id"], request_id=ledger["request_id"],
                              handoff_state=ledger["handoff_state"], expected=ledger["image_count"],
                              rendered=sum(bool(r["sha256"]) for r in ledger["results"]),
                              confirmed=sum(bool(r["url"]) for r in ledger["results"])), ensure_ascii=True))
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError,
            http.client.HTTPException) as exc:
        cli.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
