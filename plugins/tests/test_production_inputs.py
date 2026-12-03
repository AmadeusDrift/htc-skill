import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "htc-pod-production" / "server"))
from artifacts import digest, read, reference
from gallery_quality import check_review
from image_fixture import bitmap, gallery_documents, psd_fixture, sku_items, write_document
from production_inputs import bound_items, capture_workbench_trial, review_psd, submission_inputs, validate_manifest, validate_mapping


class InputsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.product = Path(temp.name)
        self.batch = self.product / "批次结果" / "B1"
        self.batch.mkdir(parents=True)
        self.variants = ["米白", "蓝色"]
        (plan, overview, report), _, _ = gallery_documents(self.batch, slot_count=2, variants=self.variants)
        reviewed = check_review(self.batch, 1, {**reference(self.batch / plan), "version": 1}, self.batch / overview, report)
        self.gallery = {"review": reviewed, "version": 1}
        self.masters = [psd_fixture(self.batch, self.gallery, v, f"native-{i}", f"family-{i}")
                        for i, v in enumerate(self.variants)]
        self.data = {"version": 1, "templates": self.masters}
        self.state = {"product_dir": str(self.product), "batch_dir": str(self.batch), "gallery": self.gallery, "request_id": "offline",
                      "approval": {"version": 1}, "export":
                      {"mode": "cloud", "format": "jpg", "width": 1000, "height": 1000, "quality": 80, "ppi": 72}}

    def frozen(self):
        rows = []
        for i, v in enumerate(self.variants):
            items = sku_items(self.batch, f"SKU00{i}", [1, 2], v, f"native-{i}", row=8+i)
            for r in items:
                del r["template_id"]
                r["template_key"] = f"family-{i}"
                r["scene_key"] = r.pop("scene_id")
            rows.extend(items)
        write_document(self.batch, "mapping.json", {"items": rows})
        self.state["mapping"] = validate_mapping(self.batch, "mapping.json", self.product)
        self.state["psd"] = review_psd(self.batch, self.data, self.gallery)
        return rows

    def manifest(self, rows):
        return {"templates": [{"template_id": f"native-{i}", "sha256": digest(Path(master["psd"])),
                 "scenes": [{"scene_id": "scene-1", "slot": 1}, {"scene_id": "scene-2", "slot": 2}]}
                 for i, master in enumerate(self.masters)],
                "artworks": [{"template_id": f"native-{i}", "sku": r["sku"], "path": r["source_path"],
                              "sha256": r["source_sha256"]} for i, r in enumerate(rows[::2])],
                "export": {"output": "成品图", "mode": "cloud", "format": "jpg",
                           "settings": {"width": 1000, "height": 1000, "quality": 80, "ppi": 72}}}

    def test_two_physical_psds_bind_early_logical_keys_to_different_native_ids(self):
        rows = self.frozen()
        write_document(self.batch, "native.json", self.manifest(rows))
        self.assertEqual(validate_manifest(self.batch, self.state, "native.json"), self.batch / "native.json")
        self.assertEqual([r["template_id"] for r in bound_items(self.state)], ["native-0"]*2 + ["native-1"]*2)

    def test_swapped_scenes_templates_or_source_images_cannot_pass_even_with_identical_sku_slot_sets(self):
        rows = self.frozen()
        for fault in ("scene", "template", "source"):
            manifest = self.manifest(rows)
            if fault == "scene":
                manifest["templates"][0]["scenes"].reverse()
                manifest["templates"][0]["scenes"][0]["slot"], manifest["templates"][0]["scenes"][1]["slot"] = 1, 2
            elif fault == "template":
                manifest["artworks"][0]["template_id"] = "native-1"
            else:
                for key in ("path", "sha256"):
                    manifest["artworks"][0][key] = manifest["artworks"][1][key]
            write_document(self.batch, "native.json", manifest)
            with self.subTest(fault=fault), self.assertRaises(ValueError):
                validate_manifest(self.batch, self.state, "native.json")
        bitmap(Path(rows[0]["source_path"]), "changed source")
        with self.assertRaisesRegex(ValueError, "源文件已变化"):
            submission_inputs(self.state)

    def test_rejects_missing_variant_psd_header_and_missing_native_class(self):
        with self.assertRaisesRegex(ValueError, "全部已审规格"):
            review_psd(self.batch, {"version": 1, "templates": self.masters[:1]}, self.gallery)
        original = Path(self.masters[0]["psd"])
        payload = original.read_bytes()
        original.write_bytes(b"8BPS" + bytes(len(payload) - 4))
        with self.assertRaisesRegex(ValueError, "文件头"):
            review_psd(self.batch, self.data, self.gallery)
        original.write_bytes(payload)
        index = original.parent / "evidence-index.json"
        data = read(index)
        data["files"].pop("exports/grid/2.png")
        write_document(index.parent, index.name, data)
        with self.assertRaisesRegex(ValueError, "grid/2.png"):
            review_psd(self.batch, self.data, self.gallery)

    def test_native_capture_not_handwritten_screenshot_is_used_at_trial(self):
        trial = Path(self.masters[0]["workbench_trial"])
        res = read(trial)
        other = bitmap(trial.parent / "fake.png", "unrelated preview")
        res["slots"]["1"].update(path="fake.png", sha256=digest(other))
        write_document(trial.parent, trial.name, res)
        with self.assertRaisesRegex(ValueError, "工作台任务实际导出"):
            review_psd(self.batch, self.data, self.gallery)

    def test_native_preview_is_captured_once_and_resumed_without_upload(self):
        write_document(self.batch, "插件批次状态.json", self.state)
        sample = bitmap(self.batch / "actual.png", "sample")
        root = self.product / "offline-workbench"
        asset = bitmap(root / "previews" / ("b"*32) / "0.png", "real cached scene")
        ident = "native"
        template = {"template_id": ident, "sha256": "a"*64, "scenes": [{"id": "scene-1", "mode": "replace"}]}
        calls = []
        def native(name, data):
            calls.append((name, data))
            if name == "get_template":
                return template
            if name == "preview_template":
                return {"task_id": "op-1"}
            if name == "get_operation":
                return {"status": "done", "task_id": "op-1", "kind": "preview", "preview_quality": "full",
                        "preview":[{"scene_index": 0, "url": "/media/previews/" + "b"*32 + "/0.png"}]}
            if name == "get_capabilities":
                return {"data_root": str(root)}
            self.fail("Unexpected native call " + name)
        with patch("workbench.call", side_effect=native):
            self.assertEqual(capture_workbench_trial(str(self.batch), ident, str(sample))["status"], "pending")
            done = capture_workbench_trial(str(self.batch), ident, str(sample))
            self.assertEqual(done["status"], "done")
            self.assertEqual(capture_workbench_trial(str(self.batch), ident, str(sample)), done)
            captured = read(Path(done["receipt"]["path"]))
            Path(captured["scenes"]["scene-1"]["path"]).unlink()
            self.assertEqual(capture_workbench_trial(str(self.batch), ident, str(sample)), done)
        self.assertEqual([k for k, _ in calls].count("preview_template"), 1)
        receipt = read(Path(done["receipt"]["path"]))
        self.assertEqual(receipt["scenes"]["scene-1"]["sha256"], digest(asset))
        self.assertNotEqual(receipt["scenes"]["scene-1"]["path"], str(asset))


if __name__ == "__main__":
    unittest.main()
