"""Read the original workbench's batch identity, queue and durable upload receipts."""

import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from contextlib import closing


TERMINAL = {"failed", "interrupted", "stopped", "transfer_failed"}
PAUSED = {"paused", "upload_paused", "pausing"}
PSD_SCOPE = {"owner_id": "mockup-psd", "operator_id": "mockup-psd", "group_id": "mockup-carousel"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def scope(cloud):
    return dict(owner_id=cloud["owner"], operator_id=cloud["operatorId"], group_id=cloud["groupId"])


def queue_job(ledger, batch_id):
    root = Path(ledger["source_data_root"])
    jobs = [j for j in read(root / "task-queue.json") if j["id"] == batch_id]
    require(len(jobs) == 1, "原工作台的队列中未找到唯一本批任务")
    job = jobs[0]
    require(job["contract"] == {"plan_id": ledger["plan_id"], "request_id": ledger["source_request_id"]},
            "工作台批次与原计划或提交号不符")
    export_id = job["cloudId"]
    require(isinstance(export_id, str) and re.fullmatch(r"[a-f0-9]{32}", export_id)
            and export_id == ledger.get("source_export_id", export_id), "本批的原上传任务号不一致")
    # TaskQueue.finished removes the large plan from a completed queue entry.
    plan = job.get("plan") or read(root / "cloud-exports" / export_id / "plan.json")
    cloud = plan["cloud"]
    require(plan["explicit"]["mode"] == "cloud" and plan["explicit"]["batch_id"] == batch_id
            and job["images"] == ledger["image_count"]
            and Path(cloud["localOutput"]).resolve() == Path(ledger["output_root"])
            and scope(cloud) == ledger["source_scope"], "原任务的模式、图数、输出位置或账号与预检不同")
    require(export_id == cloud["exportId"], "原上传计划归属其他任务")
    return job | {"plan": plan}


def backend_record(ledger):
    root = Path(ledger["source_data_root"])
    record = read(root / "server.json")
    require(Path(record["dataRoot"]).resolve() == root and type(record["pid"]) is int and record["pid"] > 0
            and re.fullmatch(r"[a-f0-9]{32}", record["instanceId"])
            and re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", record["url"]),
            "无法核实原工作台实例和本机地址")
    return record


def request(record, route, payload=None):
    # The source workbench exposes these reads on its existing loopback API.
    # A direct connection neither follows redirects nor starts a new backend.
    with closing(http.client.HTTPConnection("127.0.0.1", int(record["url"].rsplit(":", 1)[1]), timeout=120)) as conn:
        headers = {"X-Workbench": "1", "X-Workbench-Instance": record["instanceId"],
                   "Content-Type": "application/json; charset=utf-8"}
        body = json.dumps(payload).encode() if payload is not None else None
        conn.request("POST" if body else "GET", route, body=body, headers=headers)
        res = conn.getresponse()
        require(res.status == 200, f"原工作台查询 {route} 返回 HTTP {res.status}")
        return json.load(res)


def live(ledger):
    record = backend_record(ledger)
    health = request(record, "/api/health")
    require(all(health[k] == record[k] for k in ("url", "instanceId", "dataRoot", "pid"))
            and not health["stopping"], "原工作台实例已更换或正在退出")
    return record


def check_terminal(status, ledger, job):
    require(job["status"] == "done" and not job.get("paused_pending")
            and status["queueId"] == ledger["batch_id"] and status["exportId"] == job["cloudId"]
            and status["render"] == "complete" and status["imageCount"] == ledger["image_count"]
            and status["generated"] == ledger["image_count"], "原批次的渲染还未核实完成")
    require(status["upload"] in TERMINAL and status.get("retryAt") is None,
            "原上传仍可能活动、重试或由用户暂停")


def check_quiescent(ledger, job, offline):
    folder = Path(ledger["source_data_root"]) / "cloud-exports" / job["cloudId"]
    saved = read(folder / "status.json")
    check_terminal(saved, ledger, job)
    if offline:
        # A stale 'running' on disk is automatically requeued on source startup.
        # Only a durable terminal job and a departed producer can be released.
        confirm_exit(backend_record(ledger)["pid"], job["cloudId"])
        return "offline_confirmed", saved["confirmed"]
    record = live(ledger)
    progress = request(record, "/api/state")
    queue = progress["cloudUploadQueue"]
    require(queue["activeId"] != job["cloudId"] and job["cloudId"] not in queue["waitingIds"],
            "原上传任务正在运行、排队或收尾")
    matches = [s for s in progress["cloudJobs"] if s["exportId"] == job["cloudId"]]
    require(len(matches) == 1, "当前工作台未返回原上传的唯一状态")
    check_terminal(matches[0], ledger, job)
    require(matches[0]["upload"] == saved["upload"], "原上传状态正在变化")
    return saved["upload"], max(saved["confirmed"], matches[0]["confirmed"])


def confirm_exit(pid, export_id):
    require(os.name == "nt", "断联时需要 Windows 原机核验原后台和上传子进程已退出")
    # Inspect matching processes in memory only. Return a count, never command lines.
    check = r"""
$ErrorActionPreference = 'Stop'
$oldPid = [int]$env:TAOTU_SOURCE_PID
$exportId = $env:TAOTU_CLOUD_EXPORT
$rows = @(Get-CimInstance Win32_Process -Filter "ProcessId = $oldPid OR ParentProcessId = $oldPid OR CommandLine LIKE '%$exportId%'" -ErrorAction Stop)
$busy = @($rows | Where-Object {
    $_.ProcessId -eq $oldPid -or
    ($_.ParentProcessId -eq $oldPid -and -not $_.CommandLine) -or
    ($_.CommandLine -match 'upload\.cjs' -and $_.CommandLine -like "*$exportId*")
})
Write-Output $busy.Count
"""
    probe = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", check],
                           env=dict(os.environ, TAOTU_SOURCE_PID=str(pid), TAOTU_CLOUD_EXPORT=export_id),
                           capture_output=True, text=True, timeout=20)
    require(probe.returncode == 0 and probe.stdout.strip() == "0", "未能核实原工作台和本批上传进程均已退出")


def database(path):
    return closing(sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=ro", uri=True, timeout=2))


def durable_results(ledger, job):
    """Recover final, numbered source rows and any confirmed URLs after a disconnect."""
    cloud = job["plan"]["cloud"]
    folder = Path(ledger["source_data_root"]) / "cloud-exports" / job["cloudId"]
    expected = cloud["rows"]
    if (folder / "spool.sqlite3").is_file():
        with database(folder / "spool.sqlite3") as db:
            require(db.execute("SELECT export,batch FROM identity").fetchall() == [(cloud["exportId"], cloud["batchId"])],
                    "成品台账与原上传身份不符")
            files = db.execute("""SELECT f.number,f.file,f.sku,f.slot,f.sha,s.path
                                  FROM files f JOIN cloud_sources s ON f.number=s.number ORDER BY f.number""").fetchall()
    else:
        # A complete per-batch copy of get_batch results survives spool loss.
        saved = {(row["sku"], row["slot"]): row for row in ledger["results"]}
        files = []
        for index, row in enumerate(expected, 1):
            entry = saved[(row["sku"], row["slot"])]
            require(entry["sha256"] and entry["local_path"], "套图台账缺失且本批尚未保存完整成品明细")
            files.append((index, entry["expected_relative_path"], row["sku"], row["slot"],
                          entry["sha256"], entry["local_path"]))
    require(len(files) == len(expected) == ledger["image_count"], "原台账的本批成品未齐")
    rows = []
    for index, (number, relative, sku, slot, digest, local) in enumerate(files):
        row = expected[index]
        require((number, relative, sku, slot) == (index + 1, row["file"], row["sku"], row["slot"]),
                "原台账与已提交图位对应关系不符")
        rows.append(dict(sku=sku, slot=slot, relative_path=relative, sha256=digest, local_path=local,
                         template_id=row["template_id"], scene_id=row["scene_id"], url=None))

    def confirmed(number, relative, digest, file_id, url):
        require(type(number) is int and 1 <= number <= len(rows), "云图回执行号越界")
        row = rows[number - 1]
        require(row["relative_path"] == relative and row["sha256"] == digest and row["url"] is None
                and isinstance(file_id, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", file_id)
                and url == ledger["source_api_base"] + "/img/" + file_id, "原云图回执与本批图片不符")
        row["url"] = url

    if (folder / "urls.json").is_file():
        receipt = read(folder / "urls.json")
        require(receipt["exportId"] == job["cloudId"] and len(receipt["rows"]) == len(rows),
                "原上传完整回执的任务号或行数不符")
        for r in receipt["rows"]:
            confirmed(r["number"], r["file"], r["sha256"], r["fileId"], r["url"])
    elif (folder / "cloud.sqlite3").is_file():
        with database(folder / "cloud.sqlite3") as db:
            header = db.execute("SELECT meta FROM checkpoint WHERE owner=?", (cloud["owner"],)).fetchone()
            if header:
                meta = json.loads(header[0])
                require((meta["ownerId"], meta["clientTaskId"], meta["groupId"]) ==
                        (cloud["owner"], cloud["batchId"], cloud["groupId"]), "原上传断点账号或批次不符")
                for key, raw in db.execute("SELECT itemId,data FROM checkpoint_item WHERE owner=?", (cloud["owner"],)):
                    item = json.loads(raw)
                    if item.get("status") == "success":
                        require(isinstance(key, str) and re.fullmatch("[1-9][0-9]*", key)
                                and item["id"] == key, "原上传成功项的序号不符")
                        confirmed(int(key), item["relativePath"], item["sha256"], item["fileId"], item["url"])
    return rows
