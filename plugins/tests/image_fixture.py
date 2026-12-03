"""Small real images and an RGB PSD for offline production workflow tests."""
import hashlib
import json
import shutil
import struct
from pathlib import Path

from PIL import Image, ImageDraw

from artifacts import digest, read, reference
from gallery_quality import PRINT_CLASSES, QUALITY_CHECKS, build_review_sheets
from production_inputs import trial_key


def write_document(directory, name, value):
    file = directory / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return digest(file)


def bitmap(path, tag, transparent=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    color = tuple(hashlib.sha256(tag.encode()).digest()[:3])
    image = Image.new("RGBA", (27, 23), (0, 0, 0, 0) if transparent else (*color, 255))
    ImageDraw.Draw(image).rectangle((5, 5, 17, 12), fill=(*tuple(255 - v for v in color), 255))
    image.save(path)
    return path


def file_ref(base, file):
    return {"path": file.relative_to(base).as_posix(), "sha256": digest(file)}


def gallery_documents(directory, version=1, slot_count=7, variants=("米白",)):
    overview = f"overview-{version}.png"
    plan_name = f"gallery-plan-{version}.json"
    report_name = f"gallery-report-{version}.json"
    plan = {"version": version, "scope": "full", "suites": []}
    if slot_count != 7:
        instruction = directory / f"channel-spec-{version}.txt"
        instruction.write_text(f"本品每规格使用平台图位 1 至 {slot_count}", encoding="utf-8")
        proof = {"kind": "channel_template", "basis": "本离线样例明确指定图位",
                 "source": file_ref(directory, instruction), "location": "图位说明第一行", "slots":
                 {v: list(range(1, slot_count + 1)) for v in variants}}
        ref = f"scope-{version}.json"
        write_document(directory, ref, proof)
        plan.update(scope="specified", scope_basis=proof["basis"], scope_reference={"kind": proof["kind"],
                    **file_ref(directory, directory / ref)})
    report = {"version": version, "checks": {key: True for key in QUALITY_CHECKS}, "suites": []}
    examples = [
        ("出门补妆台", "手部近景取口红", "拉链是否容易取用", "单手开合的拉链", "拉头处于半开状态"),
        ("旅行打包", "从上往下俯拍行李箱", "能带哪些日常物品", "可见的随身用品容量", "打开袋口露出三件实际用品"),
        ("窗边检查面料", "斜光下的袋身微距", "布料表面是什么质感", "可看见的编织纹理", "织纹和缝线在侧光下清晰"),
        ("工作桌", "手掌对照", "有多宽", "尺寸比例", "平放在张开的手掌上"),
        ("收纳抽屉", "侧面展示", "底部平整吗", "底部结构", "底部贴合抽屉"),
        ("卧室", "对角线展示", "包边细节怎样", "包边走线", "包角的两排走线"),
        ("门厅", "中景提起", "提起的样子", "提带位置", "两处提带连接"),
    ]
    for i, variant in enumerate(variants):
        folder = directory / f"gallery-v{version}-{i}"
        folder.mkdir(exist_ok=True)
        scenes, shots = [], []
        for n, (scene, composition, question, point, evidence) in enumerate(examples[:slot_count], 1):
            file = bitmap(folder / f"blank-{n}.png", f"{variant} blank {n} v{version}")
            scenes.append({"slot": n, "scene": scene, "is_context_scene": True, "composition": composition,
                           "lighting": f"光线 {n}", "buyer_question": question, "selling_point": point,
                           "planned_evidence": evidence, "fact_source": f"实拍资料／参考图 {n}"})
            shots.append({"slot": n, "image": file.relative_to(directory).as_posix(), "sha256": digest(file),
                          "print_instances": 1, "observed_evidence": evidence, "verdict": "pass"})
        plan["suites"].append({"variant": variant, "slots": scenes})
        write_document(folder, "candidate.json", {"scene_ids": [s["slot"] for s in shots], "variant": variant})
        proof = {"template": file_ref(directory, folder / "candidate.json"), "gray_layers_hidden": True, "classes": {},
                 "contact_sheet": {"path": (folder / "four-prints.png").relative_to(directory).as_posix()}}
        for kind in PRINT_CLASSES:
            art = bitmap(folder / kind / "artwork.png", f"{variant} {kind}", kind in {"text", "cutout"})
            rows = {}
            for shot in shots:
                n = shot["slot"]
                file = bitmap(folder / kind / f"{n}.png", f"{variant} {kind} {n} v{version}")
                rows[str(n)] = file_ref(directory, file)
            proof["classes"][kind] = {"artwork": file_ref(directory, art), "slots": rows}
        receipt = {"template_sha256": proof["template"]["sha256"], "engine": "mapped_preview",
                   "operation_id": f"offline-{version}-{i}", "status": "complete", "prints": {
                   k: {"artwork_sha256": s["artwork"]["sha256"],
                       "slots": {n: f["sha256"] for n, f in s["slots"].items()}} for k,s in proof["classes"].items()}}
        write_document(folder, "render-receipt.json", receipt)
        proof["render_receipt"] = file_ref(directory, folder / "render-receipt.json")
        report["suites"].append({"variant": variant, "slots": shots, "print_proof": proof})
    report["plan_sha256"] = write_document(directory, plan_name, plan)
    write_document(directory, report_name, report)
    build_review_sheets(directory, report_name, overview)
    return (plan_name, overview, report_name), plan, read(directory / report_name)


def tiny_psd(path, variant):
    # One actual named layer with raw RGB channel planes and a merged preview.
    path.parent.mkdir(parents=True, exist_ok=True)
    w, h = 8, 9
    rgb = hashlib.sha256(variant.encode()).digest()[:3]
    planes = [bytes([c]) * (w * h) for c in rgb]
    header = struct.pack(">4sH6sHIIHH", b"8BPS", 1, bytes(6), 3, h, w, 8, 3)
    extra = bytes(8) + b"\x05Print\0\0"
    rect = struct.pack(">iiiiH", 0, 0, h, w, 3)
    channels = b"".join(struct.pack(">hI", n, len(p) + 2) for n, p in enumerate(planes))
    layer = rect + channels + b"8BIMnorm" + bytes([255, 0, 8, 0]) + struct.pack(">I", len(extra)) + extra
    info = struct.pack(">h", 1) + layer + b"".join(bytes(2) + p for p in planes)
    info += bytes(len(info) % 2)
    layers = struct.pack(">I", len(info)) + info + bytes(4)
    path.write_bytes(header + bytes(8) + struct.pack(">I", len(layers)) + layers + bytes(2) + b"".join(planes))
    with Image.open(path) as image:
        image.load()
        assert image.getpixel((0, 0)) == tuple(rgb)
    return path


def psd_fixture(directory, gallery, variant="米白", template_id="template", template_key=None, with_capture=True):
    """Return one psd_verified.templates entry for the chosen approved gallery suite."""
    template_key = template_key or template_id
    folder = directory / ("psd-" + template_id)
    file = tiny_psd(folder / "master.psd", variant)
    checksum = digest(file)
    gallery_report = read(Path(gallery["review"]["path"]))
    suite = next(s for s in gallery_report["suites"] if s["variant"] == variant)
    shots = suite["slots"]
    native, scenes, results = [], [], []
    inputs = []
    qualified = {}
    isolated = folder / "isolated" / "candidate.psd"
    isolated.parent.mkdir(exist_ok=True)
    shutil.copyfile(file, isolated)
    def add(file):
        ref = file_ref(folder, file)
        qualified[ref["path"]] = ref["sha256"]
    for kind in ("full", "grid", "transparent", *PRINT_CLASSES):
        sample = folder / "artwork" / f"{kind}.png"
        sample.parent.mkdir(exist_ok=True)
        if kind in PRINT_CLASSES:
            shutil.copyfile(directory / suite["print_proof"]["classes"][kind]["artwork"]["path"], sample)
        else:
            bitmap(sample, "technical " + kind, kind == "transparent")
        add(sample)
        inputs.append({"id": kind, "path": str(sample)})
        outputs = []
        for shot in shots:
            n = shot["slot"]
            path = bitmap(folder / "exports" / kind / f"{n}.png", f"native {variant} {kind} {n}")
            if kind in PRINT_CLASSES:
                shutil.copyfile(directory / suite["print_proof"]["classes"][kind]["slots"][str(n)]["path"], path)
            add(path)
            outputs.append(str(path))
        native.append({"artwork": kind, "template": template_key, "status": "complete", "outputs": outputs,
                       "requested_scene_ids": [str(s["slot"]) for s in shots],
                       "inspection": {"instances_by_scene": {str(s["slot"]): 1 for s in shots},
                                      "instances": [{"shared": True, "scene": str(s["slot"])} for s in shots]}})
    for n, value in {"export.json":{"format": "png", "output":str(folder / "exports"),
                           "jobs":[{"id": template_key, "template": str(isolated), "template_sha256": checksum, "inputs": inputs}]},
                     "exports/export-report.json": {"status": "complete", "planned_images": len(shots)*len(inputs),
                           "completed_images": len(shots)*len(inputs), "results": native, "failures": []}}.items():
        write_document(folder,n,value)
        add(folder / n)
    trial = {"psd_sha256": checksum, "gallery_review_sha256": gallery["review"]["sha256"], "template_id": template_id,
             "gray_layers_hidden": True, "slots": {}}
    native_source = suite["print_proof"]["classes"]["full_bleed"]["artwork"]
    state_file = directory / "插件批次状态.json"
    owner = read(state_file) if state_file.exists() else {}
    identity = {"request_id": owner.get("request_id", "offline"), "template_id": template_id, "psd_sha256": checksum,
                "gallery_review_sha256": gallery["review"]["sha256"], "source_sha256": native_source["sha256"],
                "source": str(directory / native_source["path"]), "settings": owner.get("export", {}),
                "template_scenes": [{"id": f"scene-{s['slot']}", "mode": "replace"} for s in shots]}
    capture = {**identity, "operation_id": "offline-preview", "preview_quality": "full", "scenes": {}}
    capture_root = directory / "轮播图与PSD" / "工作台试导" / trial_key(identity)
    for shot in shots:
        n = shot["slot"]
        for key in ("original", "base", "overlay", "print-product", "print-printable", "print-protected", "print-face-1"):
            add(bitmap(folder / "evidence" / f"{n}-{key}.png", f"{n}-{key}"))
        scenes.append({"number": n, "base_status": "verified", "instances": [
            {"id": "print", "basis": "verified", "unmapped_candidate_pixels": 0}]})
        results.append({"scene": n, "instance": "print", "prebuild": "pass", "actual_export": "pass",
                        "observations": [{"finding": "native edge aligned"}], "checks": {
                            k: True for k in ("print_region_shape", "perspective", "occlusion")}})
        item = folder / f"trial-{n}.png"
        shutil.copyfile(folder / "exports" / "full_bleed" / f"{n}.png", item)
        if with_capture:
            capture_root.mkdir(parents=True, exist_ok=True)
            saved = capture_root / f"scene-{n-1}.png"
            shutil.copyfile(item, saved)
            capture["scenes"][f"scene-{n}"] = {**reference(saved), "scene_index": n-1,
                                               "asset": "/media/previews/" + "f"*32 + f"/{n-1}.png"}
        trial["slots"][str(n)] = {**file_ref(folder, item), "scene_id": f"scene-{n}", "status": "pass",
                                  "gallery_slot_sha256": shot["sha256"], "observations": ["edge aligned"]}
    if with_capture:
        write_document(capture_root, "native-trial.json", capture)
        trial["native_receipt"] = reference(capture_root / "native-trial.json")
    write_document(folder, "build.json", {"templates": [template_key]})
    add(folder / "build.json")
    write_document(folder, "review-plan.json", scenes)
    add(folder / "review-plan.json")
    write_document(folder, "prebuild-review.json", {"results": results, "checksums": {
            k: v for k, v in qualified.items() if k.startswith("evidence/") or k in {"build.json", "review-plan.json"}}})
    add(folder / "prebuild-review.json")
    write_document(folder, "evidence-index.json", {"psd_sha256": checksum, "files": qualified, "scenes": scenes})
    write_document(folder, "visual-review.json", {"psd_sha256": checksum, "quality_status": "verified",
                   "source_verified": True, "visual_pass": True, "mapping_complete": True, "results": results})
    write_document(folder, "trial.json", trial)
    return {"template_key": template_key, "template_id": template_id, "variants": [variant], "psd": str(file),
            "review": str(folder / "visual-review.json"), "workbench_trial": str(folder / "trial.json")}


def sku_items(directory, sku, slots, variant="米白", template_id="template", sheet="Template", row=8, first_column=5,
              source=None):
    source = source or bitmap(directory / f"art-{sku}.png", sku, True)
    return [{"sku": sku, "slot": n, "variant": variant, "template_id": template_id, "scene_id": f"scene-{n}",
             "source_path": str(source), "source_sha256": digest(source), "sheet": sheet,
             "cell": f"{chr(ord('A') + first_column + n - 2)}{row}"} for n in slots]
