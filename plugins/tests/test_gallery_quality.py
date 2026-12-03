import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "htc-pod-production" / "server"))
from production import record, start
from artifacts import digest
from image_fixture import gallery_documents, write_document


class GalleryQualityTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "印花").mkdir()
        self.batch = Path(start(str(root), "B1", "image")["batch_dir"])
        self.paths, self.plan, self.report = gallery_documents(self.batch)

    def event(self, name, **data):
        return record(str(self.batch), name, {"image_thread": "image", **data})

    def plan_gallery(self):
        self.report["plan_sha256"] = write_document(self.batch, self.paths[0], self.plan)
        write_document(self.batch, self.paths[2], self.report)
        return self.event("gallery_plan", version=1, plan=self.paths[0])

    def publish(self):
        return self.event("gallery", version=1, overview=self.paths[1], review=self.paths[2])

    def test_changing_scene_and_title_does_not_add_a_selling_point(self):
        slots = self.plan["suites"][0]["slots"]
        slots[1]["buyer_question"] = slots[0]["buyer_question"] + "？"
        with self.assertRaisesRegex(ValueError, "买家问题.*重复"):
            self.plan_gallery()

    def test_varying_selling_points_does_not_excuse_repeating_the_same_composition(self):
        slots = self.plan["suites"][0]["slots"]
        slots[1]["composition"] = slots[0]["composition"]
        with self.assertRaisesRegex(ValueError, "构图.*重复"):
            self.plan_gallery()

    def test_full_set_separates_contexts_from_studio_product_shots(self):
        for slot in self.plan["suites"][0]["slots"]:
            slot["is_context_scene"] = False
        with self.assertRaisesRegex(ValueError, "场景"):
            self.plan_gallery()

    def test_default_seven_even_if_only_one_looks_complete(self):
        self.plan["suites"][0]["slots"] = self.plan["suites"][0]["slots"][:1]
        with self.assertRaisesRegex(ValueError, "1 至 7"):
            self.plan_gallery()
        self.plan.update(scope="specified", scope_basis="仅做主图")
        with self.assertRaisesRegex(ValueError, "实际|限定范围"):
            self.plan_gallery()

    def test_renamed_text_is_not_a_decodable_gallery_slot(self):
        self.plan_gallery()
        shot = self.report["suites"][0]["slots"][0]
        file = self.batch / shot["image"]
        file.write_bytes(b"not a picture")
        shot["sha256"] = digest(file)
        write_document(self.batch, self.paths[2], self.report)
        with self.assertRaisesRegex(ValueError, "解码"):
            self.publish()

    def test_all_four_actual_sets_and_matching_contact_are_required(self):
        self.plan_gallery()
        proof = self.report["suites"][0]["print_proof"]
        removed = proof["classes"]["cutout"]["slots"].pop("7")
        write_document(self.batch, self.paths[2], self.report)
        with self.assertRaisesRegex(ValueError, "全部图位"):
            self.publish()
        proof["classes"]["cutout"]["slots"]["7"] = removed
        sheet = proof["contact_sheet"]
        # A valid, different image with its own current digest must not pass as the actual contact sheet.
        (self.batch / sheet["path"]).write_bytes((self.batch / self.paths[1]).read_bytes())
        sheet["sha256"] = digest(self.batch / sheet["path"])
        write_document(self.batch, self.paths[2], self.report)
        with self.assertRaisesRegex(ValueError, "拼图|2×2"):
            self.publish()

    def test_image_evidence_is_required_before_a_gallery_can_be_sent(self):
        with self.assertRaisesRegex(ValueError, "策划"):
            self.publish()
        self.plan_gallery()
        self.report["checks"]["visual_proof"] = False
        write_document(self.batch, self.paths[2], self.report)
        with self.assertRaisesRegex(ValueError, "自查"):
            self.publish()

    def test_same_purchase_proof_is_rejected_even_if_exported_files_are_different(self):
        self.plan_gallery()
        slots = self.report["suites"][0]["slots"]
        slots[1]["observed_evidence"] = slots[0]["observed_evidence"]
        write_document(self.batch, self.paths[2], self.report)
        with self.assertRaisesRegex(ValueError, "成图卖点证据重复"):
            self.publish()

    def test_refuses_a_missing_or_changed_slot_and_accepts_a_complete_review(self):
        self.plan_gallery()
        prior = self.report["suites"][0]["slots"].pop()
        write_document(self.batch, self.paths[2], self.report)
        with self.assertRaisesRegex(ValueError, "图位"):
            self.publish()
        self.report["suites"][0]["slots"].append(prior)
        write_document(self.batch, self.paths[2], self.report)
        result = self.publish()
        self.assertIn("send_gallery_review", result["next"])
        self.assertEqual(len(result["gallery"]["review"]["display_paths"]), 2)
        (self.batch / prior["image"]).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "成图.*已变化"):
            self.event("gallery_review_sent", image_thread="image", version=1)


if __name__ == "__main__":
    unittest.main()
