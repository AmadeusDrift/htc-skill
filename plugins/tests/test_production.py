import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "htc-pod-production" / "server"))
from production import record, start, status
from test_gallery_quality import gallery_documents
from workbench import submit_workbench, sync_cloud


class ProductionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.product = Path(temp.name) / "圆形烟灰缸"
        self.product.mkdir()
        self.batch = Path(start(str(self.product), "B1", "image")["batch_dir"])

    def file(self, name, value):
        path = self.batch / name
        if isinstance(value, dict):
            value = json.dumps(value)
        path.write_text(value, encoding="utf-8")
        return path

    def event(self, event, **data):
        return record(str(self.batch), event, data)

    def action(self):
        return status(str(self.batch))["next"]

    def publish_gallery(self, version=1):
        (plan, overview, review), *_ = gallery_documents(self.batch, version)
        self.event("gallery_plan", version=version, plan=plan)
        self.event("gallery", version=version, overview=overview, review=review)

    def quality(self, verified=True, wrong_psd=False):
        digest = hashlib.sha256(self.file("master.psd", "current psd").read_bytes()).hexdigest()
        shot = self.file("trial.png", "native and workbench sample")
        shot_digest = hashlib.sha256(shot.read_bytes()).hexdigest()
        self.file("evidence-index.json", {"psd_sha256": digest, "files": {"trial.png": shot_digest}})
        self.file("visual-review.json", {
            "psd_sha256": "0" * 64 if wrong_psd else digest,
            "quality_status": "verified" if verified else "candidate",
            "source_verified": verified, "visual_pass": True, "mapping_complete": True,
            "results": [{"scene": 1, "instance": "print", "prebuild": "pass",
                         "actual_export": "pass", "observations": [{"finding": "aligned"}]}],
        })
        self.file("trial.json", {"psd_sha256": digest, "slots": {"1": {"path": "trial.png",
                  "sha256": shot_digest, "status": "pass", "observations": ["edge aligned"]}},
                  "gray_layers_hidden": True})

    def pair(self):
        self.event("reserve_listing", image_thread="image")
        self.event("bind_listing", image_thread="image", listing_thread="listing")
        self.event("listing_started", listing_thread="listing")

    def test_concurrent_starts_share_one_batch_and_one_dispatch_reservation(self):
        def run(index):
            b = start(str(self.product), f"B{index}", "image")
            return b["batch_dir"], self.event("reserve_listing", image_thread="image")["changed"]

        with ThreadPoolExecutor(max_workers=5) as pool:
            calls = list(pool.map(run, range(2, 7)))
        self.assertEqual({p for p, _ in calls}, {str(self.batch)})
        self.assertEqual(sum(reserved for _, reserved in calls), 1)
        self.assertIn("reconcile_listing", self.action())

    def test_approval_only_unlocks_the_current_gallery_version(self):
        self.publish_gallery(1)
        self.publish_gallery(2)
        with self.assertRaisesRegex(ValueError, "审核版本"):
            self.event("approve_gallery", version=1, approval="可以")
        self.assertIn("send_gallery_review", self.action())
        self.event("gallery_review_sent", image_thread="image", version=2)
        self.assertIn("wait_gallery_review", self.action())
        self.event("approve_gallery", version=2, approval="可以")
        self.assertIn("verify_psd", self.action())
        self.assertIn("prepare_listing", self.action())

    def test_candidate_and_wrong_revision_cannot_pass_psd(self):
        self.publish_gallery()
        self.event("approve_gallery", version=1, approval="可以")
        for verified, wrong in ((False, False), (True, True)):
            self.quality(verified, wrong)
            with self.assertRaisesRegex(ValueError, "PSD"):
                self.event("psd_verified", version=1, psd="master.psd", review="visual-review.json",
                           workbench_trial="trial.json")
        self.quality()
        self.file("trial.png", "changed after review")
        with self.assertRaisesRegex(ValueError, "证据"):
            self.event("psd_verified", version=1, psd="master.psd", review="visual-review.json",
                       workbench_trial="trial.json")

    def test_cloud_receipts_must_cover_the_exact_mapping_then_listing_can_finish(self):
        self.pair()
        self.publish_gallery()
        self.event("approve_gallery", version=1, approval="可以")
        self.quality()
        self.event("psd_verified", version=1, psd="master.psd", review="visual-review.json",
                   workbench_trial="trial.json")
        self.file("sku.json", {"items": [{"sku": "SKU001", "slot": 1}]})
        self.event("sku_mapping", mapping="sku.json", listing_thread="listing")
        self.assertIn("submit_workbench", self.action())
        self.event("workbench_submitted", batch_id="wb-1")
        self.assertIn("poll_workbench", self.action())
        row = {"sku": "SKU002", "slot": 1, "url": "https://example.com/image.jpg"}
        manifest = {"ready_to_fill": True, "batch_id": "wb-1", "status": "done", "results": [row]}
        self.file("cloud.json", manifest)
        with self.assertRaisesRegex(ValueError, "SKU"):
            self.event("cloud_ready", manifest="cloud.json")
        row["sku"] = "SKU001"
        self.file("cloud.json", manifest)
        state = self.event("cloud_ready", manifest="cloud.json")
        self.assertIn("apply_cloud", self.action())
        self.assertNotIn("verify_psd", self.action())
        self.file("SKU001-001 圆形烟灰缸 261202.xlsm", "workbook")
        with self.assertRaisesRegex(ValueError, "回执"):
            self.event("listing_finished", listing_thread="listing", workbook="SKU001-001 圆形烟灰缸 261202.xlsm",
                       manifest_sha256="0" * 64, missing_required=[], applied_count=1)
        self.event("listing_finished", listing_thread="listing", workbook="SKU001-001 圆形烟灰缸 261202.xlsm",
                   manifest_sha256=state["cloud"]["sha256"], missing_required=[], applied_count=1)
        self.assertIn("finish_cleanup", self.action())
        self.event("production_finalized", image_thread="image")
        self.assertEqual(self.action(), ["complete"])

    def test_artifact_cannot_escape_its_batch(self):
        outside = self.product / "outside.jpg"
        outside.write_text("unrelated", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "批次"):
            self.event("gallery", version=1, overview=str(outside))

    def test_native_submit_reuses_request_after_disconnect_and_syncs_result(self):
        self.pair()
        self.publish_gallery()
        self.event("approve_gallery", version=1, approval="可以")
        self.quality()
        self.event("psd_verified", version=1, psd="master.psd", review="visual-review.json",
                   workbench_trial="trial.json")
        self.file("sku.json", {"items": [{"sku": "SKU001", "slot": 1}]})
        self.event("sku_mapping", mapping="sku.json", listing_thread="listing")
        state = status(str(self.batch))
        settings = {k: v for k, v in state["export"].items() if k not in {"mode", "format"}}
        self.file("workbench.json", {
            "templates": [{"template_id": "template", "sha256": state["psd"]["sha256"],
                           "scenes": [{"scene_id": "scene", "slot": 1}]}],
            "artworks": [{"sku": "SKU001", "template_id": "template"}],
            "export": {"mode": "cloud", "format": "jpg", "settings": settings, "output": "套图交付"},
        })
        plan_id = "a" * 64
        attempt = [{"image_count": 1, "plan_id": plan_id}, TimeoutError("disconnected"), {"batch_id": "wb-1"}]
        with patch("workbench.call", side_effect=attempt) as native:
            with self.assertRaises(TimeoutError):
                submit_workbench(str(self.batch), "workbench.json")
            self.assertEqual(submit_workbench(str(self.batch), "workbench.json")["workbench_batch_id"], "wb-1")
            self.assertEqual(native.call_count, 3)
            self.assertEqual(native.call_args_list[1], native.call_args_list[2])
            self.assertEqual(native.call_args.args[1]["request_id"], state["request_id"])
        result = self.file("native-results.json", {"batch_id": "wb-1", "ready_to_fill": True, "status": "done",
                           "results": [{"sku": "SKU001", "slot": 1, "url": "https://example.com/art.jpg"}]})
        with patch("workbench.call", side_effect=[{"ready_to_fill": True}, {"manifest_path": str(result)}]) as native:
            updated = sync_cloud(str(self.batch))
            self.assertEqual(native.call_count, 2)
            self.assertIn("apply_cloud", updated["next"])
            self.assertEqual(updated["cloud"]["images"], 1)

    def test_stdio_lists_real_tools_and_returns_persisted_batch(self):
        def rpc(ident, method, **params):
            return {"jsonrpc": "2.0", "id": ident, "method": method, "params": params}

        messages = [
            rpc(1, "initialize", protocolVersion="2025-06-18"),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            rpc(2, "tools/list"),
            rpc(3, "tools/call", name="get_batch_state", arguments={"batch_dir": str(self.batch)}),
        ]
        script = Path(__file__).resolve().parents[1] / "htc-pod-production" / "server" / "mcp_server.py"
        result = subprocess.run([sys.executable, "-B", str(script)], check=True, capture_output=True, encoding="utf-8",
                                input="\n".join(map(json.dumps, messages)) + "\n", timeout=10)
        init, tools, batch = [json.loads(line)["result"] for line in result.stdout.splitlines()]
        self.assertEqual(init["protocolVersion"], "2025-06-18")
        self.assertIn("sync_workbench_cloud", [item["name"] for item in tools["tools"]])
        self.assertEqual(batch["structuredContent"]["batch_id"], "B1")


if __name__ == "__main__":
    unittest.main()
