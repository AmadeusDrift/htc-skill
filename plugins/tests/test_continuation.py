import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1] / "htc-pod-production"
sys.path.insert(0, str(PLUGIN / "server"))
from continuation import stop_decision, wait_progress
from production import record, save, start
from test_gallery_quality import gallery_documents


class ContinuationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.product = Path(temp.name) / "圆形烟灰缸"
        self.product.mkdir()
        self.batch = Path(start(str(self.product), "B1", "image")["batch_dir"])
        self.event("reserve_listing", image_thread="image")
        self.event("bind_listing", image_thread="image", listing_thread="listing")
        self.event("listing_started", listing_thread="listing")

    def event(self, name, **data):
        return record(str(self.batch), name, data)

    def hook(self, thread="image", **extra):
        return stop_decision({"cwd": str(self.product), "session_id": thread,
                              "hook_event_name": "Stop", **extra})

    def gallery(self):
        (plan, overview, review), *_ = gallery_documents(self.batch)
        self.event("gallery_plan", version=1, plan=plan)
        self.event("gallery", version=1, overview=overview, review=review)

    def mark_gallery_sent(self):
        self.event("gallery_review_sent", image_thread="image", version=1)

    def draft(self):
        (self.batch / "mapping.json").write_text('{"items":[{"sku":"SKU001","slot":1}]}')
        (self.batch / "draft.xlsm").write_bytes(b"draft")
        self.event("sku_mapping", mapping="mapping.json", listing_thread="listing")
        self.event("listing_draft_ready", listing_thread="listing", workbook="draft.xlsm")

    def test_image_only_stops_for_gallery_after_actual_review_is_sent(self):
        self.assertEqual(self.hook()["decision"], "block")
        self.gallery()
        self.assertIn("send_gallery_review", self.hook()["reason"])
        self.mark_gallery_sent()
        self.assertEqual(self.hook(), {})
        self.event("approve_gallery", version=1, approval="这套可以")
        self.assertIn("verify_psd", self.hook(stop_hook_active=True)["reason"])

    def test_listing_can_finish_parallel_work_before_waiting_for_machine_handoff(self):
        self.gallery()
        self.mark_gallery_sent()
        self.assertIn("prepare_listing", self.hook("listing")["reason"])
        self.draft()
        self.assertEqual(self.hook("listing"), {})
        self.assertEqual(self.hook("unrelated-chat"), {})
        self.assertEqual(self.hook(permission_mode="plan"), {})

    def test_explicit_pause_or_confirmed_technical_blocker_stops_only_as_needed(self):
        self.event("pause_batch", thread_id="image")
        self.assertEqual(self.hook(), {})
        self.assertEqual(self.hook("listing"), {})
        self.event("resume_batch", thread_id="image")
        self.event("continuation_blocked", thread_id="image", action="make_gallery",
                   detail="原生文件服务显示商品资料盘离线，重连后仍返回路径不可访问")
        self.assertEqual(self.hook(), {})
        self.assertIn("prepare_listing", self.hook("listing")["reason"])
        self.event("resume_batch", thread_id="image")
        self.assertIn("make_gallery", self.hook()["reason"])

    def test_image_tracks_its_cloud_handoff_until_listing_receipt(self):
        self.draft()
        self.gallery()
        self.mark_gallery_sent()
        self.event("approve_gallery", version=1, approval="可以")
        path = self.batch / "插件批次状态.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        manifest = self.batch / "cloud.json"
        manifest.write_text("ready urls")
        checksum = hashlib.sha256(manifest.read_bytes()).hexdigest()
        state.update(psd={}, workbench_batch_id="wb-1", cloud={"path": str(manifest), "sha256": checksum, "images": 1})
        save(path, state)
        self.assertIn("notify_listing_cloud", self.hook()["reason"])
        self.assertIn("apply_cloud", self.hook("listing")["reason"])
        self.event("cloud_handoff_sent", image_thread="image", listing_thread="listing", manifest_sha256=checksum)
        self.assertIn("wait_listing_final", self.hook()["reason"])
        final = self.batch / "SKU001-001 圆形烟灰缸 261202.xlsm"
        final.write_bytes(b"workbook")
        self.event("listing_finished", listing_thread="listing", workbook=final.name,
                   manifest_sha256=checksum, applied_count=1, missing_required=[])
        self.assertIn("finish_cleanup", self.hook()["reason"])
        self.assertEqual(self.hook("listing"), {})
        self.event("production_finalized", image_thread="image")
        self.assertEqual(self.hook(), {})

    def test_worker_poll_flows_into_cloud_receipt_without_user_confirmation(self):
        with patch("continuation.status", return_value={"next": ["poll_workbench"], "revision": 7}), \
                patch("continuation.sync_cloud", return_value={"next": ["apply_cloud"], "revision": 8,
                                                               "cloud": {"images": 10}}) as workbench:
            result = wait_progress(str(self.batch), "poll_workbench")
        workbench.assert_called_once_with(str(self.batch))
        self.assertEqual(result["next"], ["apply_cloud"])

    def test_shipped_stop_hook_reads_native_session_id_and_returns_block(self):
        hook = PLUGIN / "hooks" / "stop.py"
        data = {"cwd": str(self.product), "session_id": "image", "hook_event_name": "Stop"}
        process = subprocess.run([sys.executable, "-B", str(hook)], input=json.dumps(data), text=True,
                                 capture_output=True, encoding="utf-8", check=True, timeout=10)
        self.assertEqual(json.loads(process.stdout)["decision"], "block")


if __name__ == "__main__":
    unittest.main()
