import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "htc-pod-production" / "server"))
from production import record, start


def gallery_documents(directory, version=1):
    overview = f"overview-{version}.jpg"
    (directory / overview).write_bytes(f"overview {version}".encode())
    plan_name = f"gallery-plan-{version}.json"
    report_name = f"gallery-report-{version}.json"
    plan = {"version": version, "scope": "full", "suites": [{"variant": "米白", "slots": []}]}
    report = {"version": version, "checks": {key: True for key in (
        "scenes", "composition", "selling_points", "visual_proof", "product_fidelity", "mobile_readable"
    )}, "suites": [{"variant": "米白", "slots": []}]}
    examples = [
        ("出门补妆台", "手部近景取口红", "拉链是否容易取用", "单手开合的拉链", "拉头处于半开状态"),
        ("旅行打包", "从上往下俯拍行李箱", "能带哪些日常物品", "可见的随身用品容量", "打开袋口露出三件实际用品"),
        ("窗边检查面料", "斜光下的袋身微距", "布料表面是什么质感", "可看见的编织纹理", "织纹和缝线在侧光下清晰"),
    ]
    for number, (scene, composition, question, point, evidence) in enumerate(examples, 1):
        image = f"shot-{version}-{number}.jpg"
        (directory / image).write_bytes(image.encode())
        plan["suites"][0]["slots"].append({
            "slot": number, "scene": scene, "is_context_scene": True, "composition": composition,
            "lighting": f"光线 {number}", "buyer_question": question, "selling_point": point,
            "planned_evidence": evidence, "fact_source": f"实拍资料／参考图 {number}",
        })
        report["suites"][0]["slots"].append({
            "slot": number, "image": image, "sha256": hashlib.sha256(image.encode()).hexdigest(),
            "observed_evidence": evidence, "verdict": "pass",
        })
    report["plan_sha256"] = write_document(directory, plan_name, plan)
    report["overview_sha256"] = hashlib.sha256((directory / overview).read_bytes()).hexdigest()
    write_document(directory, report_name, report)
    return (plan_name, overview, report_name), plan, report


def write_document(directory, name, value):
    payload = json.dumps(value, ensure_ascii=False).encode("utf-8")
    (directory / name).write_bytes(payload)
    return hashlib.sha256(payload).hexdigest()


class GalleryQualityTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.batch = Path(start(str(root), "B1", "image")["batch_dir"])
        self.paths, self.plan, self.report = gallery_documents(self.batch)

    def event(self, name, **data):
        return record(str(self.batch), name, data)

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
        (self.batch / prior["image"]).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "成图.*已变化"):
            self.event("gallery_review_sent", image_thread="image", version=1)


if __name__ == "__main__":
    unittest.main()
