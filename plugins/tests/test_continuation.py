import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

PLUGIN = Path(__file__).resolve().parents[1] / "htc-pod-production"
sys.path.insert(0, str(PLUGIN / "server"))
from continuation import stop_decision, wait_progress
from image_fixture import gallery_documents
from production import STATE, read, record, save, start, status


class ContinuationTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.product = self.root / "帆布包"
        (self.product / "印花").mkdir(parents=True)
        state = start(str(self.product / "印花"), "B1", "image", "host-1")
        self.batch = Path(state["batch_dir"])
        self.home = self.root / "test-home"
        (self.home / "sessions").mkdir(parents=True)
        self.env = patch.dict(os.environ, CODEX_HOME=str(self.home))
        self.env.start()
        self.addCleanup(self.env.stop)
        self.log = self.home / "sessions/rollout-sample-image.jsonl"
        self.log.write_text(json.dumps({"type": "session_meta", "payload": {"id": "image"}}) + "\n", encoding="utf-8")

    def event(self, event, **data):
        return record(str(self.batch), event, data)

    def hook(self, thread="image", **extra):
        return stop_decision({"cwd": str(self.product), "session_id": thread, "hook_event_name": "Stop", **extra})

    def pair(self):
        self.reserve = self.event("reserve_listing", image_thread="image")["listing_reservation"]
        self.binding = dict(listing_thread="listing", reservation=self.reserve, host_id="host-1",
                            project_dir=str(self.product), id_kind="threadId")
        return self.binding

    def message(self, role, body):
        stamp = datetime.now(timezone.utc).isoformat()
        with self.log.open("a", encoding="utf-8") as log:
            log.write(json.dumps({"type": "response_item", "timestamp": stamp, "payload": {
                "type": "message", "role": role, "content": [{"text": body}]}}) + "\n")

    def gallery(self):
        (plan, overview, review), *_ = gallery_documents(self.batch, slot_count=1)
        self.event("gallery_plan", image_thread="image", version=1, plan=plan)
        return self.event("gallery", image_thread="image", version=1, overview=overview, review=review)

    def test_actual_review_only_after_display_and_current_user_answer(self):
        self.event("listing_started", **self.pair())
        state = self.gallery()
        refs = state["gallery"]["review"]["display_paths"]
        with self.assertRaises(ValueError):
            self.event("approve_gallery", image_thread="image", version=1, approval="通过")
        self.message("assistant", "已经准备好图片")
        with self.assertRaisesRegex(ValueError, "完整"):
            self.event("gallery_review_sent", image_thread="image", version=1)
        self.message("assistant", "\n".join(f"![审核图](<{p}>)" for p in refs))
        self.event("gallery_review_sent", image_thread="image", version=1)
        self.assertIn("publish_copy", self.hook()["reason"])
        self.message("user", "这套不行，请重做")
        for fake in ("通过", "这套不行，请重做"):
            with self.assertRaises(ValueError):
                self.event("approve_gallery", image_thread="image", version=1, approval=fake)
        self.message("user", "这套可以，继续")
        self.event("approve_gallery", image_thread="image", version=1, approval="这套可以，继续")
        self.assertIn("verify_psd", self.hook(stop_hook_active=True)["reason"])
        plan2, *_ = gallery_documents(self.batch, version=2, slot_count=1)[0]
        updated = self.event("gallery_plan", image_thread="image",version=2,plan=plan2)
        self.assertNotIn("approval", updated)
        with self.assertRaises(ValueError):
            self.event("workbench_submitted", batch_id="other")

    def test_claim_before_bind_and_recovery_with_wrong_writer_rejected(self):
        args = self.pair()
        self.event("begin_listing_creation", image_thread="image", reservation=self.reserve)
        self.event("listing_creation_unknown", image_thread="image", reservation=self.reserve, client_thread_id="pending")
        for changes in ({"host_id":"foreign"}, {"listing_thread":"pending"}, {"reservation":"other"}, {"id_kind":"clientThreadId"}):
            with self.assertRaises(ValueError):
                self.event("bind_listing", image_thread="image", **(args | changes))
        self.event("listing_started", **args)
        self.assertFalse(self.event("bind_listing", image_thread="image", **args)["changed"])
        with self.assertRaises(ValueError):
            self.event("bind_listing", image_thread="image", **(args | {"listing_thread":"other"}))
        self.assertFalse(list(self.product.glob("【双对话进度】*")))

    def test_permissions_and_bound_without_ack_are_visible_and_clear_automatically(self):
        args = self.pair()
        issue = dict(thread_id="image", action="create_listing", kind="permission_denied",
                     detail="当前项目拒绝创建", owner="项目管理员", remedy="由有权限的同事按预约建立上架对话")
        denied = self.event("pairing_issue", **issue)
        alert = next(Path(n["file"]) for n in denied["notices"] if "对话权限" in n["file"])
        self.assertIn("管理员", alert.read_text(encoding="utf-8-sig"))
        self.assertIn("make_gallery", self.hook()["reason"])
        self.assertNotIn("create_listing", denied["next_by_role"]["image"])
        self.event("bind_listing", image_thread="image", **args)
        self.assertFalse(alert.exists())
        with patch("pairing.time.time", return_value=time.time()+100):
            self.assertTrue(any("尚未收到开工回执" in n["message"] for n in status(self.batch)["notices"] if n["level"]=="action"))
        self.event("listing_started", **args)
        self.assertFalse(alert.exists())

    def test_once_only_creation_uncertainty_never_reallocates(self):
        self.pair()
        def begin(_):
            return self.event("begin_listing_creation", image_thread="image", reservation=self.reserve)["changed"]
        with ThreadPoolExecutor(5) as pool:
            self.assertEqual(list(pool.map(begin,range(5))).count(True),1)
        self.event("listing_creation_unknown", image_thread="image", reservation=self.reserve, client_thread_id="client")
        self.assertFalse(begin(0))
        self.assertEqual(start(self.product,"ignored","image")["batch_dir"],str(self.batch))
        with self.assertRaises(ValueError):
            self.event("listing_creation_absent", image_thread="image", reservation=self.reserve)
        self.event("listing_creation_absent", image_thread="image", reservation=self.reserve, host_id="host-1",
                   confirmed_absent=True,evidence="original host confirmed create rejected before allocation")
        self.assertTrue(begin(0))

    def test_retry_wake_uses_same_identity_until_receiving_actor_acks(self):
        args = self.pair()
        s = self.event("bind_listing", image_thread="image", **args)
        info = s["handoffs"]["start"]
        params = dict(thread_id="image",kind="start",token=info["token"],target_thread=info["target_thread"])
        self.assertTrue(self.event("wake_attempt", **params)["changed"])
        self.assertFalse(self.event("wake_attempt", **params)["changed"])
        self.event("wake_result", result="unknown",**params)
        self.assertNotIn("notify_start",self.hook()["reason"])
        with patch("pairing.time.time", return_value=time.time()+100):
            self.assertIn("notify_start",self.hook()["reason"])
            self.assertTrue(self.event("wake_attempt", **params)["changed"])
        self.event("listing_started", **args)
        self.assertNotIn("start",status(self.batch)["handoffs"])

    def test_recoverable_wait_cannot_be_registered_as_a_terminal_block(self):
        with self.assertRaisesRegex(ValueError,"暂时等待"):
            self.event("continuation_blocked",thread_id="image",action="make_gallery",kind="waiting",detail="busy")
        self.event("pause_batch",thread_id="image")
        self.assertEqual(self.hook(),{})
        self.event("resume_batch",thread_id="image")
        self.assertIn("make_gallery",self.hook()["reason"])
        self.assertEqual(self.hook(thread="foreign"),{})
        self.assertEqual(self.hook(permission_mode="plan"),{})

    def test_nearer_unrelated_results_does_not_hide_bounding_product(self):
        nested = self.product / "印花" / "批次结果"
        nested.mkdir()
        self.assertIn("make_gallery",self.hook(cwd=str(nested.parent))["reason"])
        data={"cwd":str(self.product),"session_id":"image","hook_event_name":"Stop"}
        p=subprocess.run([sys.executable,"-B",str(PLUGIN/"hooks/stop.py")],input=json.dumps(data),
                         text=True,capture_output=True,encoding="utf-8",check=True)
        self.assertEqual(json.loads(p.stdout)["decision"],"block")

    def test_only_a_role_waits_for_its_own_pending_action(self):
        self.event("listing_started", **self.pair())
        with patch("continuation.sync_cloud") as service:
            restored = wait_progress(self.batch,"poll_workbench","listing")
        self.assertIn("make_gallery", restored["next_by_role"]["image"])
        service.assert_not_called()

    def test_reopening_after_listing_publication_goes_straight_to_cleanup(self):
        from mcp_server import open_batch
        pending = {"image_thread": "image", "listing_thread": "listing", "listing_final": {"path": "published"},
                   "next_by_role": {"image": ["finish_cleanup"]}}
        with patch("mcp_server.start", return_value=pending), patch("mcp_server.record") as writer:
            self.assertEqual(open_batch(str(self.product), "B1", "image"), pending)
        writer.assert_not_called()

    def test_legacy_identities_and_weak_approval_survive_upgrade_as_evidence(self):
        product=self.root/"other"
        directory=product/"批次结果"/"2026-11-30_历史批"
        directory.mkdir(parents=True)
        source=directory/"批次记录.json"
        source.write_text(json.dumps({"id":"old", "imageThread":"old-image","listingThread":"old-listing",
            "firstSku":"SKU001","requestId":"old-request","approval":{"version":8},"workbenchJob":{"batchId":"old-job"}}))
        fresh=start(product,"new","unrelated")
        self.assertEqual((fresh["batch_id"],fresh["request_id"],fresh["workbench_batch_id"]),("old","old-request","old-job"))
        self.assertEqual(fresh["listing_thread"],"old-listing")
        self.assertIn("legacy_reconcile",fresh)
        self.assertNotIn("approval",fresh)
        self.assertIn("make_gallery",fresh["next"])
        self.assertNotIn("submit_workbench",fresh["next"])
        self.assertEqual(start(product,"old","old-image")["delivery_dir"],fresh["delivery_dir"])

    def test_normal_new_receiver_can_take_over_only_after_a_real_release(self):
        args = self.pair()
        state = self.event("listing_started", **args)
        with self.assertRaises(ValueError):
            self.event("release_listing",thread_id="image",old_listing_thread="listing",
                       reservation=self.reserve,host_id="host-1")
        new = self.event("release_listing",thread_id="listing",old_listing_thread="listing",reservation=self.reserve)
        self.assertEqual(state["request_id"],new["request_id"])
        self.assertNotEqual(self.reserve,new["listing_reservation"])
        with self.assertRaises(ValueError):
            self.event("listing_started",**args)
        args.update(listing_thread="new-listing",reservation=new["listing_reservation"])
        self.assertTrue(self.event("listing_started",**args)["listing_started"])
        self.assertEqual(self.hook(thread="listing"),{})

    def test_five_product_sku_claims_have_only_one_owner(self):
        from production import reserve_skus, reference
        def take(i):
            product = self.root / ("款" + str(i))
            (product / "印花").mkdir(parents=True)
            state = start(product, "B", "image-" + str(i))
            directory = Path(state["batch_dir"])
            name = directory / "sku.json"
            save(name, {"items":[{"sku":"SAME","slot":1,"parent_sku":"PARENT"}]})
            try:
                reserve_skus(directory, state, reference(name))
                reserve_skus(directory, state, reference(name))
                return True
            except ValueError as exc:
                self.assertIn("占用",str(exc))
                return False
        with ThreadPoolExecutor(5) as pool:
            self.assertEqual(sum(pool.map(take,range(5))),1)

