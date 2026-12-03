import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4, uuid5
from zipfile import ZipFile

from PIL import Image

SERVER = Path(__file__).resolve().parents[1] / "htc-pod-production" / "server"
sys.path.insert(0, str(SERVER))
import listing_delivery as listing
import workbench
from artifacts import digest, read
from image_fixture import bitmap, gallery_documents, psd_fixture, sku_items, write_document
from production import record, start, status
from production_inputs import capture_workbench_trial
from test_listing_delivery import CHILDREN, MKT, PARENT, SHEET, variant_rows, workbook


class OfflineWorkbench:
    """Fake only the native MCP. Its files, plan/request receipts, previews and completed JPEGs are real."""
    def __init__(self, root, batch, state):
        self.root = root.resolve()
        self.root.mkdir()
        self.batch = batch
        self.id = str(uuid5(workbench.BATCH_NAMESPACE, state["request_id"]))
        self.plan_id = "a" * 64
        self.plan = None
        self.plan_count = 0
        self.submits = []
        self.acceptances = 0
        self.previews = {}
        self.operations = {}
        self.data = None
        self.ready = False
        self.results_file = self.root / "automation-batches" / self.id / "results.json"

    def call(self, name, args):
        if name == "get_capabilities":
            return {"api_version": 1, "tools": sorted(workbench.TOOLS["taotu"]), "data_root": str(self.root)}
        if name == "get_template":
            master, trial = self.previews[args["template_id"]]
            return {"template_id": args["template_id"], "sha256": digest(Path(master["psd"])),
                    "scenes": [{"id": r["scene_id"], "mode": "replace"} for r in trial["slots"].values()]}
        if name == "preview_template":
            assert args.get("draft") is False and Path(args["source"]).is_file()
            operation = uuid4().hex
            master, trial = self.previews[args["template_id"]]
            items = []
            for i, shot in enumerate(trial["slots"].values()):
                file = self.root / "previews" / operation / f"{i}.png"
                file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(Path(master["workbench_trial"]).parent / shot["path"], file)
                items.append({"scene_index": i, "url": f"/media/previews/{operation}/{i}.png"})
            self.operations[operation] = {"task_id": operation, "kind": "preview", "status": "done",
                                          "preview_quality": "full", "preview": items}
            return {"ok": True, "task_id": operation}
        if name == "get_operation":
            return self.operations[args["operation_id"]]
        if name == "plan_batch":
            self.plan = read(Path(args["manifest_path"]))
            self.plan_count += 1
            return {"plan_id": self.plan_id, "image_count": sum(len(self.scenes(art)) for art in self.plan["artworks"])}
        if name == "submit_batch":
            assert self.plan_id == args["plan_id"] and self.id == str(uuid5(workbench.BATCH_NAMESPACE, args["request_id"]))
            self.submits.append(dict(args))
            if self.data is None:
                self.acceptances += 1
                self.render()
                raise ConnectionError("connection closed after native admission")
            return {"batch_id": self.id}
        if name == "get_batch":
            assert args["batch_id"] == self.id
            if self.data is None:
                raise workbench.RemoteError(f"找不到批次：{self.id}")
            if not self.ready:
                return {"batch_id": self.id, "ready_to_fill": False, "status": "uploading", "render": "done", "upload": "running"}
            summary = {k: v for k, v in self.data.items() if k != "results"}
            summary["manifest_path"] = str(self.results_file)
            if args.get("summary_only"):
                return {**summary, "summary_only": True}
            return {**summary, "offset": 0, "total": len(self.data["results"]), "results": self.data["results"]}
        raise AssertionError(f"Unexpected native call {name}")

    def scenes(self, art):
        return next(t["scenes"] for t in self.plan["templates"] if t["template_id"] == art["template_id"])

    def render(self):
        output = (self.batch / self.plan["export"]["output"]).resolve()
        rows = []
        for art in self.plan["artworks"]:
            for scene in self.scenes(art):
                sku, slot = art["sku"], scene["slot"]
                rel = f"{sku}/{slot}.jpg"
                dst = output / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                with Image.open(art["path"]) as source:
                    source.convert("RGB").resize((1000, 1000)).save(dst, quality=80, dpi=(72, 72))
                rows.append({"sku": sku, "slot": slot, "template_id": art["template_id"], "scene_id": scene["scene_id"],
                             "source_path": art["path"], "relative_path": rel, "local_path": str(dst),
                             "sha256": digest(dst), "url": f"https://offline.example/img/I{len(rows)+1}", "error": None})
        self.data = {"schema_version": 1, "batch_id": self.id, "status": "done", "render": "done", "upload": "ready",
                     "image_count": len(rows), "confirmed_count": len(rows), "complete_count": len(rows),
                     "failed_count": 0, "ready_to_fill": True, "results": list(reversed(rows))}
        write_document(self.results_file.parent, self.results_file.name, self.data)


class ProductionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.product = self.root / "帆布包"
        samples = self.product / "上架样板"
        samples.mkdir(parents=True)
        self.template = samples / "HANDBAG.xlsm"
        sample_rows = variant_rows()
        sample_rows[5] = dict(sample_rows[5])
        for ordinal, column in enumerate(("AC", "AD", "AE", "AF", "AG"), 2):
            sample_rows[5][column] = "other_product_image_locator_" + str(ordinal) + MKT + "#1.media_location"
        workbook(self.template, sample_rows)
        (self.product / "印花").mkdir()
        home = self.root / "codex-fixture"
        (home / "sessions").mkdir(parents=True)
        env = patch.dict(os.environ, {"CODEX_HOME": str(home), "HTC_SKU_REGISTRY_DIR": str(self.root / "sku-registry")})
        env.start()
        self.addCleanup(env.stop)
        self.rollout = home / "sessions" / "rollout-test-image.jsonl"
        self.rollout.write_text(json.dumps({"type": "session_meta", "payload": {"id": "image"}}) + "\n", encoding="utf-8")
        self.initial = start(str(self.product), "B1", "image", host_id="test-host")
        self.batch = Path(self.initial["batch_dir"])

    def message(self, role, body):
        content = [{"type": "input_text" if role == "user" else "output_text", "text": body}]
        event = {"timestamp": datetime.now(timezone.utc).isoformat(), "type": "response_item",
                 "payload": {"type": "message", "role": role, "content": content}}
        with self.rollout.open("a", encoding="utf-8") as out:
            out.write(json.dumps(event, ensure_ascii=False) + "\n")

    def event(self, name, role="image", **data):
        return record(str(self.batch), name, {f"{role}_thread": role, **data})

    def state(self):
        return status(str(self.batch))

    def gallery(self, version=1, variants=("米白",), slots=7):
        (plan, overview, review), *_ = gallery_documents(self.batch, version, slot_count=slots, variants=variants)
        self.event("gallery_plan", version=version, plan=plan)
        return self.event("gallery", version=version, overview=overview, review=review)["gallery"]

    def send_review(self, gallery):
        self.message("assistant", "\n".join(f"![审核成图](<{p}>)" for p in gallery["review"]["display_paths"]))
        return self.event("gallery_review_sent", version=gallery["version"])

    def approve(self, version, reply="通过"):
        self.message("user", reply)
        return self.event("approve_gallery", version=version, approval=reply)

    def pair(self):
        reservation = self.event("reserve_listing")["listing_reservation"]
        self.event("begin_listing_creation", reservation=reservation)
        self.event("bind_listing", listing_thread="listing", reservation=reservation, id_kind="threadId",
                   host_id="test-host", project_dir=str(self.product))
        self.event("listing_started", "listing", reservation=reservation)

    def acknowledge(self, kind, sender, recipient):
        info = self.state()["handoffs"][kind]
        args = {"kind": kind, "token": info["token"], "target_thread": recipient}
        self.event("wake_attempt", sender, **args)
        self.event("wake_result", sender, **args, result="sent")
        self.assertIn(kind, self.state()["handoffs"])
        return self.event(kind + "_received", recipient, sha256=info["token"])

    def test_concurrent_starts_share_one_batch_and_one_dispatch_reservation(self):
        def launch(index):
            state = start(str(self.product / "印花"), f"B{index}", "image")
            return state["batch_dir"], self.event("reserve_listing")["changed"]
        with ThreadPoolExecutor(max_workers=5) as pool:
            calls = list(pool.map(launch, range(2, 7)))
        self.assertEqual({p for p, _ in calls}, {str(self.batch)})
        self.assertEqual(sum(reserved for _, reserved in calls), 1)
        self.assertIn("create_listing", self.state()["next"])

    def test_approval_only_unlocks_a_shown_current_gallery_and_actual_positive_reply(self):
        self.pair()
        first = self.gallery(1)
        self.send_review(first)
        self.approve(1)
        second = self.gallery(2)
        with self.assertRaisesRegex(ValueError, "审核版本"):
            self.event("approve_gallery", version=1, approval="可以")
        with self.assertRaisesRegex(ValueError, "发出"):
            self.event("approve_gallery", version=2, approval="可以")
        self.message("assistant", f"![仅总览](<{second['path']}>)")
        with self.assertRaisesRegex(ValueError, "发审图"):
            self.event("gallery_review_sent", version=2)
        self.send_review(second)
        self.assertIn("wait_gallery_review", self.state()["next_by_role"]["image"])
        self.assertIn("prepare_listing", self.state()["next_by_role"]["listing"])
        with self.assertRaisesRegex(ValueError, "未明确通过"):
            self.approve(2, "不通过，请改图二")
        self.assertIn("verify_psd", self.approve(2, "可以")["next_by_role"]["image"])

    def test_candidate_wrong_revision_or_changed_native_evidence_never_reaches_workbench(self):
        current = self.gallery(slots=1)
        self.send_review(current)
        self.approve(1)
        entry = psd_fixture(self.batch, current)
        path = Path(entry["review"])
        report = read(path)
        for override in ({"quality_status": "candidate"}, {"psd_sha256": "0"*64}):
            write_document(path.parent, path.name, {**report, **override})
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, "PSD"):
                self.event("psd_verified", version=1, templates=[entry])
        write_document(path.parent, path.name, report)
        bitmap(path.parent / "exports" / "grid" / "1.png", "changed evidence")
        with self.assertRaisesRegex(ValueError, "证据"):
            self.event("psd_verified", version=1, templates=[entry])

    def test_gallery_artifact_cannot_escape_its_batch(self):
        outside = bitmap(self.product / "outside.png", "foreign artwork")
        with self.assertRaisesRegex(ValueError, "批次"):
            self.event("gallery", version=1, overview=str(outside))

    def test_paired_retry_same_request_to_verified_final_and_five_delivery_folders(self):
        self.pair()
        self.assertEqual(self.initial["template"]["first_sku"], PARENT)
        variants = ["18x20", "22x30", "30x40"]
        slots = list(range(1, 8))
        image_fields = self.initial["template"]["image_fields"]
        items = []
        for i, (sku, variant) in enumerate(zip(CHILDREN, variants)):
            source = bitmap(self.product / "印花" / f"art-{i}.png", sku, True)
            rows = sku_items(self.batch, sku, slots, variant, f"native-{i}", SHEET, i+8, 12, source)
            items.extend({**r, "cell": image_fields[str(r["slot"])]["column"] + str(i+8), "keyword": f"Flower {i+1}",
                          "role": "child", "parent_sku": PARENT, "group_id": "US"} for r in rows)
        write_document(self.batch, "mapping.json", {"items": items})
        self.event("sku_mapping", "listing", mapping="mapping.json")
        self.acknowledge("mapping", "listing", "image")
        draft = self.batch / "预填草稿.xlsm"
        shutil.copyfile(self.template, draft)
        self.event("listing_draft_ready", "listing", workbook=str(draft))
        gallery = self.gallery(variants=variants)
        self.send_review(gallery)
        copy = {"schema": "htc-listing-copy/1", "batch_id": "B1", "version": 1, "copy_reference": "本款商品资料与成图",
                "groups": [{"group_id": "US", "product_name": "帆布包", "applies_to": "三个尺寸", "language": "en-US",
                            "title_template": "Tote Bag, {关键词}", "bullets": ["Opening", "Handle", "Shape", "Use", "Size"],
                            "description": "Reusable tote bag."}]}
        write_document(self.batch, "文案.json", copy)
        self.event("copy_published", copy="文案.json")
        self.acknowledge("copy", "image", "listing")
        approved = self.approve(1)
        self.assertIn("verify_psd", approved["next_by_role"]["image"])
        self.assertNotIn("wait_gallery_review", approved["next"])
        native = OfflineWorkbench(self.root / "native", self.batch, approved)
        with patch.object(workbench, "call", side_effect=native.call):
            masters = []
            for i, (variant, suite) in enumerate(zip(variants, read(Path(gallery["review"]["path"]))["suites"])):
                ident = f"native-{i}"
                master = psd_fixture(self.batch, gallery, variant, ident, with_capture=False)
                trial_file = Path(master["workbench_trial"])
                trial = read(trial_file)
                native.previews[ident] = (master, trial)
                source = str(self.batch / suite["print_proof"]["classes"]["full_bleed"]["artwork"]["path"])
                pending = capture_workbench_trial(str(self.batch), ident, source)
                seen = capture_workbench_trial(str(self.batch), ident, source)
                self.assertEqual((pending["status"], seen["status"], pending["operation_id"]), ("pending", "done", seen["operation_id"]))
                write_document(trial_file.parent, trial_file.name, {**trial, "native_receipt": seen["receipt"]})
                masters.append(master)
            state = self.event("psd_verified", version=1, templates=masters)
            self.assertIn("submit_workbench", state["next_by_role"]["image"])
            manifest = {"templates": [{"template_id": m["template_id"], "sha256": digest(Path(m["psd"])),
                         "scenes": [{"scene_id": f"scene-{n}", "slot": n} for n in slots]} for m in masters],
                        "artworks": [{"sku": r["sku"], "template_id": r["template_id"], "path": r["source_path"],
                                      "sha256": r["source_sha256"]} for r in items[::len(slots)]],
                        "export": {"mode": "cloud", "format": "jpg", "output": "套图交付/成品图", "settings":
                                   {"width": 1000, "height": 1000, "quality": 80, "ppi": 72}}}
            write_document(self.batch, "native.json", manifest)
            with self.assertRaisesRegex(ValueError, "原生工作台"):
                self.event("workbench_submitted", batch_id=native.id)
            disconnected = workbench.submit_workbench(str(self.batch), "native.json")
            self.assertEqual(disconnected["workbench_progress"]["status"], "recovery_wait")
            self.assertNotIn("workbench_batch_id", disconnected)
            # Advance the external clock past the persisted retry deadline. Keep the state/plan/journal on disk.
            with patch.object(workbench, "time", SimpleNamespace(time=lambda: time.time()+60)):
                resumed = workbench.submit_workbench(str(self.batch), "native.json")
            self.assertEqual((resumed["workbench_batch_id"], native.plan_count, native.acceptances), (native.id, 1, 1))
            self.assertEqual(native.submits, [{"plan_id": native.plan_id, "request_id": state["request_id"]}]*2)
            self.assertNotIn("cloud", workbench.sync_cloud(str(self.batch)))
            native.ready = True
            forged = read(native.results_file)
            forged["results"][0]["sku"] = "some-other-sku"
            write_document(native.results_file.parent, native.results_file.name, forged)
            with self.assertRaisesRegex(ValueError, "SKU|图位"):
                workbench.sync_cloud(str(self.batch))
            write_document(native.results_file.parent, native.results_file.name, native.data)
            ready = workbench.sync_cloud(str(self.batch))
        self.assertEqual(ready["cloud"]["images"], len(items))
        self.assertIn("notify_cloud", ready["next_by_role"]["image"])
        with self.assertRaisesRegex(ValueError, "接收"):
            self.event("listing_finished", "listing", workbook=str(draft), manifest_sha256=ready["cloud"]["sha256"])
        self.acknowledge("cloud", "image", "listing")
        with self.assertRaisesRegex(ValueError, "回执|云图"):
            self.event("listing_finished", "listing", workbook=str(draft), manifest_sha256="0"*64)
        published = self.event("listing_finished", "listing", workbook=str(draft),
                               manifest_sha256=ready["cloud"]["sha256"], applied_count=len(items), missing_required=[])
        path = Path(published["listing_final"]["path"])
        self.assertEqual(path.parent, self.product / "01_上架表")
        self.assertRegex(path.name, r"^HUC\.FBB-JIT-00001-00001 帆布包 \d{6}\.xlsm$")
        by_key = {(r["sku"],r["slot"]):r for r in native.data["results"]}
        with listing.Book(path) as book:
            page = book.sheet(SHEET)
            self.assertEqual((page.val(7, "B"), page.val(7, "E")), (PARENT, "Existing parent title"))
            for i, sku in enumerate(CHILDREN, 8):
                self.assertEqual((page.val(i,"B"), page.val(i,"D"), page.val(i,"E")),
                                 (sku, PARENT, f"Tote Bag, Flower {i-7}"))
                self.assertEqual([page.val(i, image_fields[str(n)]["column"]) for n in slots],
                                 [by_key[sku, n]["url"] for n in slots])
            self.assertEqual((page.val(8, "N"), page.val(8, "O")), ("0.01", "inches"))
            self.assertEqual([page.val(8, c) for c in ("P", "Q", "T", "U", "W", "V")],
                             ["3", "cm", "5", "ounces", "Inherited brand", "=Z8*2"])
            self.assertEqual((page.val(10, "T"), page.val(10, "U")), ("0.1", "pounds"))
        with ZipFile(path) as result, ZipFile(self.template) as src:
            self.assertEqual(result.read("xl/vbaProject.bin"), src.read("xl/vbaProject.bin"))
        self.assertIn("finish_cleanup", published["next_by_role"]["image"])
        finished = self.event("production_finalized")
        self.assertEqual(finished["next"], ["complete"])
        archive = Path(finished["delivery_dir"])
        self.assertEqual({p.name for p in archive.iterdir() if p.is_dir()}, set(listing.FOLDERS))
        for category in listing.FOLDERS:
            self.assertTrue(any(p.is_file() and not p.name.startswith(".") for p in (archive/category).iterdir()), category)
        self.assertEqual(len(list((archive/"SKU命名").glob("*.png"))), 3)
        self.assertEqual(len(list((archive/"第一工作流成果").glob("*.jpg"))), len(items))
        self.assertEqual(digest(path), published["listing_final"]["sha256"])
        self.assertEqual(status(str(self.batch))["next"], ["complete"])

    def test_stdio_lists_tools_and_returns_persisted_batch(self):
        def rpc(i, method, **params):
            return {"jsonrpc": "2.0", "id": i, "method": method, "params": params}
        messages = [rpc(1, "initialize", protocolVersion="2025-06-18"), {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    rpc(2, "tools/list"), rpc(3, "tools/call", name="get_batch_state", arguments={"batch_dir": str(self.batch)})]
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(SERVER / "mcp_server.py")], check=True, capture_output=True,
                                encoding="utf-8", input="\n".join(map(json.dumps, messages))+"\n", timeout=15)
        init, available, batch = [json.loads(line)["result"] for line in result.stdout.splitlines()]
        self.assertEqual(init["protocolVersion"], "2025-06-18")
        self.assertIn("capture_workbench_trial", [t["name"] for t in available["tools"]])
        self.assertIn("sync_workbench_cloud", [t["name"] for t in available["tools"]])
        self.assertEqual(batch["structuredContent"]["batch_id"], "B1")


if __name__ == "__main__":
    unittest.main()
