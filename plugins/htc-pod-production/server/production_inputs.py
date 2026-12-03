"""Bind approved gallery slots, native PSD tests, print sources and worksheet cells."""
import hashlib
import json
import re
import shutil
import struct
from pathlib import Path, PurePosixPath

from artifacts import artifact, digest, read, reference, require
from gallery_quality import ARTWORK_TYPES, IMAGE_TYPES, PRINT_CLASSES, checked_ref, picture, pixels, same_scene, suite_slots


STRESS_PRINTS = ("full", "grid", "transparent")
SOURCE_TYPES = ARTWORK_TYPES
GEOMETRY_CHECKS = ("print_region_shape", "perspective", "occlusion")


def text(value):
    return isinstance(value, str) and bool(value.strip())


def psd_header(path):
    """Read bounded PSD sections, including layer data and a composite, without loading a master into RAM."""
    size = path.stat().st_size
    invalid = f"PSD 文件头、图层或合成图像无效：{path.name}"
    with path.open("rb") as f:
        header = f.read(26)
        require(len(header) == 26, invalid)
        signature, version, reserved, channels, height, width, depth, mode = struct.unpack(">4sH6sHIIHH", header)
        require(signature == b"8BPS" and version == 1 and reserved == bytes(6) and 1 <= channels <= 56
                and 0 < width <= 30000 and 0 < height <= 30000 and depth in {1, 8, 16, 32}
                and mode in {0, 1, 2, 3, 4, 7, 8, 9}, invalid)
        for section in ("colors", "resources", "layers"):
            raw = f.read(4)
            require(len(raw) == 4, invalid)
            length = int.from_bytes(raw, "big")
            end = f.tell() + length
            require(end <= size - 3, invalid)
            if section == "layers":
                require(length >= 12, invalid)
                layer_bytes = int.from_bytes(f.read(4), "big")
                require(layer_bytes <= length - 4, invalid)
                if layer_bytes:
                    require(layer_bytes >= 2 and int.from_bytes(f.read(2), "big", signed=True) != 0, invalid)
                else:
                    # Preserve support for PSDs which use a global Layr/Lr16/Lr32 tagged layer block.
                    mask_size = int.from_bytes(f.read(4), "big")
                    f.seek(mask_size, 1)
                    has_layers = False
                    while f.tell() + 12 <= end:
                        sig, tag, remaining = struct.unpack(">4s4sI", f.read(12))
                        require(sig in {b"8BIM", b"8B64"} and f.tell() + remaining <= end, invalid)
                        after = f.tell() + remaining
                        if tag in {b"Layr", b"Lr16", b"Lr32"} and remaining >= 2:
                            has_layers = int.from_bytes(f.read(2), "big", signed=True) != 0
                            if has_layers:
                                break
                        f.seek(after + ((-remaining) % 4))
                    require(has_layers, invalid)
            f.seek(end)
        compression = int.from_bytes(f.read(2), "big")
        require(compression in {0, 1, 2, 3} and f.tell() < size, invalid)
        if compression == 0:
            require(size - f.tell() >= channels * height * ((width * depth + 7) // 8), invalid)


def native_path(name):
    require(text(name), "原生导出记录缺文件路径")
    return PurePosixPath(name.replace(chr(92), "/"))


def trial_key(identity):
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def conclusions(rows):
    return isinstance(rows, list) and bool(rows) and all(
        text(r) or (isinstance(r, dict) and any(text(r.get(k)) for k in ("finding", "observation", "observations")))
        for r in rows
    )


def capture_workbench_trial(batch_dir, template_id, source):
    """Run or resume a local full-quality preview and persist its original operation and output files."""
    try:
        return _capture_trial(batch_dir, template_id, source)
    except (TimeoutError, ConnectionError) as exc:
        return {"status": "retryable", "detail": str(exc)}
    except ValueError as exc:
        if "请先等待当前任务完成" in str(exc):
            return {"status": "queued", "detail": str(exc)}
        raise


def _capture_trial(batch_dir, template_id, source):
    from production import STATE, exclusive, save
    from workbench import call

    directory = Path(batch_dir).resolve(strict=True)
    state = read(artifact(directory, STATE, {".json"}))
    require(Path(state["batch_dir"]).resolve() == directory and not state.get("production_paused") and state.get("approval")
            and state["approval"]["version"] == state.get("gallery", {}).get("version"),
            "正式 PSD 试导须在本批首套通过后执行")
    art = (directory / source).resolve(strict=True)
    require(art.is_relative_to(Path(state["product_dir"]).resolve()) and art.is_file() and art.suffix.lower() in SOURCE_TYPES,
            "试导原稿须位于当前商品目录")
    template = call("get_template", {"template_id": template_id})
    require(template.get("template_id") == template_id and re.fullmatch(r"[a-f0-9]{64}", template.get("sha256", "")),
            "工作台未返回当前实际模板")
    source_sha = digest(art)
    review_sha = state["gallery"]["review"]["sha256"]
    identity = {"request_id": state["request_id"], "template_id": template_id, "psd_sha256": template["sha256"],
                "template_scenes": template["scenes"], "source": str(art), "source_sha256": source_sha,
                "gallery_review_sha256": review_sha, "settings": state["export"]}
    key = trial_key(identity)
    dest = (directory / "轮播图与PSD" / "工作台试导" / key).resolve()
    require(dest.is_relative_to(directory), "试导产物须位于当前批次内")
    dest.mkdir(parents=True, exist_ok=True)
    receipt = dest / "native-trial.json"
    with exclusive(dest / ".trial.lock"):
        if receipt.exists():
            try:
                saved = read(receipt)
                require(all(saved.get(k) == v for k, v in identity.items()) and saved["scenes"], "已有试导回执身份不符")
                for shot in saved["scenes"].values():
                    checked_ref(directory, dest, shot, IMAGE_TYPES)
                return {"status": "done", "operation_id": saved["operation_id"], "receipt": reference(receipt)}
            except (ValueError, KeyError, OSError, TypeError):
                # The operation journal below can re-copy the original preview or repeat this local trial.
                pass
        require(not state.get("workbench_submit_intent") and not state.get("workbench_batch_id")
                and not state.get("listing_final"), "批量任务已受理，当前试导证据须沿用原件")
        pending = dest / "operation.json"
        operation = read(pending) if pending.exists() else {}
        task_id = operation.get("task_id")
        if task_id:
            try:
                result = call("get_operation", {"operation_id": task_id})
            except ValueError as exc:
                if "操作记录已过期" not in str(exc):
                    raise
                result = {"status": "expired"}
            if result.get("status") in {"failed", "error", "stopped", "cancelled", "expired"}:
                # A preview has no production or upload side effects. Keep the reason before safely retrying.
                save(pending, {"last_operation": task_id, "last_result": result})
                return {"status": "retryable", "previous_operation_id": task_id,
                        "detail": result.get("error") or result.get("status")}
        else:
            settings = {k: state["export"][k] for k in ("width", "height", "quality", "ppi")}
            task = call("preview_template", {"template_id": template_id, "source": str(art), "draft": False,
                                             "settings": settings})
            task_id = task.get("task_id")
            require(text(task_id), "工作台未返回试导任务 ID")
            save(pending, {"task_id": task_id})
            return {"status": "pending", "operation_id": task_id}
        if result.get("status") != "done":
            return {"status": result.get("status") or "pending", "operation_id": task_id}
        require(result.get("kind") == "preview" and result.get("task_id") == task_id
                and result.get("preview_quality") == "full", "请使用当前模板的完整质量工作台试导")
        active = [s for s in template.get("scenes", []) if s.get("mode") != "skip"]
        shots = result.get("preview")
        require(isinstance(shots, list) and active and len(shots) == len(active)
                and {s.get("scene_index") for s in shots} == set(range(len(active))), "试导任务未完成全部场景")
        root = Path(call("get_capabilities", {})["data_root"]).resolve(strict=True)
        stored = {}
        for shot in shots:
            i = shot["scene_index"]
            url = shot.get("url")
            require(isinstance(url, str) and re.fullmatch(r"/media/previews/[a-f0-9]{32}/[0-9]+\.png", url),
                    "试导任务返回了无效预览路径")
            original = (root / url.removeprefix("/media/")).resolve()
            require(original.is_relative_to(root / "previews"), "试导预览越过本机工作台缓存")
            if not original.is_file():
                save(pending, {"last_operation": task_id, "last_result": "preview_cache_expired"})
                return {"status": "retryable", "previous_operation_id": task_id, "detail": "工作台预览缓存已回收"}
            local = dest / f"scene-{i}.png"
            shutil.copyfile(original, local)
            picture(local)
            stored[active[i]["id"]] = {**reference(local), "asset": url, "scene_index": i}
        current_template = call("get_template", {"template_id": template_id})
        require(digest(art) == source_sha and all(current_template.get(k) == template.get(k)
                                                for k in ("template_id", "sha256", "scenes")),
                "工作台试导期间 PSD、场景或实际印花已变化，请按最新文件自查")
        save(receipt, {**identity, "operation_id": task_id, "preview_quality": "full", "scenes": stored})
        return {"status": "done", "operation_id": task_id, "receipt": reference(receipt)}


def check_native(directory, review_file, review, index, psd_sha, expected_prints):
    base = review_file.parent
    entries = index.get("files")
    require(isinstance(entries, dict) and entries, "PSD 缺少原生实换证据")
    files = {name: checked_ref(directory, base, {"path": name, "sha256": checksum})
             for name, checksum in entries.items()}
    def evidence(name, decode=False):
        require(name in files, f"PSD 缺少原生证据：{name}")
        file = files[name]
        if decode:
            picture(file)
        return file

    scenes = index.get("scenes")
    require(isinstance(scenes, list) and scenes, "PSD 缺少逐场景印区与实例")
    logical, native_counts = {}, {}
    instances = set()
    for scene in scenes:
        n = scene.get("number")
        items = scene.get("instances")
        require(type(n) is int and n > 0 and n not in logical and scene.get("base_status") == "verified"
                and isinstance(items, list), "PSD 场景编号、底图依据或实例无效")
        logical[n] = len(items)
        native_counts[str(n)] = 0
        for name in ("original", "base", "overlay"):
            evidence(f"evidence/{n}-{name}.png", True)
        for item in items:
            ident = item.get("id")
            require(text(ident) and re.fullmatch(r"[A-Za-z0-9_-]+", ident) and (n, ident) not in instances
                    and item.get("basis") == "verified" and item.get("unmapped_candidate_pixels") == 0,
                    f"PSD 场景 {n} 实例重复、印区未核实或有漏区")
            instances.add((n, ident))
            for mask in ("product", "printable", "protected"):
                evidence(f"evidence/{n}-{ident}-{mask}.png", True)
            for obj in item.get("occluders", []):
                require(obj.get("basis") == "verified", f"PSD 场景 {n} 有未验证的遮挡")
                evidence(f"evidence/{n}-{ident}-occluder-{obj['id']}.png", True)
            faces = [name for name in files if re.fullmatch(rf"evidence/{n}-{re.escape(ident)}-face-[1-9]\d*\.png", name)]
            require(faces, f"PSD 场景 {n}/{ident} 缺少实际替换蒙版")
            for name in faces:
                evidence(name, True)
            native_counts[str(n)] += len(faces)
    rows = review.get("results")
    require(instances and isinstance(rows, list) and len(rows) == len(instances)
            and {(r.get("scene"), r.get("instance")) for r in rows} == instances,
            "PSD 实例复核未覆盖实际印区")
    for row in rows:
        checks = row.get("checks")
        require(row.get("prebuild") == row.get("actual_export") == "pass" and conclusions(row.get("observations"))
                and isinstance(checks, dict) and all(checks.get(k) is True for k in GEOMETRY_CHECKS),
                "PSD 须逐实例检查印区形状、透视、遮挡并记录实际换图观察")

    before = read(evidence("prebuild-review.json"))
    require(read(evidence("review-plan.json")) == scenes and isinstance(before.get("checksums"), dict)
            and isinstance(before.get("results"), list)
            and {(r.get("scene"), r.get("instance")) for r in before["results"] if r.get("prebuild") == "pass"} == instances,
            "PSD 缺完整的制作前印区复核")
    required_prebuild = {name for name in entries if name.startswith("evidence/") and name.endswith(".png")}
    require(required_prebuild | {"build.json", "review-plan.json"} <= before["checksums"].keys()
            and all(entries.get(name) == sha for name, sha in before["checksums"].items()),
            "PSD 制作前登记的实际底图、蒙版或构建配置已变化")
    config = read(evidence("export.json"))
    require(isinstance(config.get("jobs"), list) and len(config["jobs"]) == 1, "PSD 缺少本次隔离实换的配置")
    job = config["jobs"][0]
    require(job.get("template_sha256") == psd_sha, "原生实换配置属于另一份 PSD")
    isolated = native_path(job.get("template"))
    require(isolated.name == "candidate.psd" and re.fullmatch(r"isolated(?:_v(?:[2-9]|[1-9][0-9]+))?", isolated.parent.name),
            "原生实换未引用已隔离的 PSD 副本")
    native_psd = checked_ref(directory, base, {"path": str(Path(isolated.parent.name) / isolated.name), "sha256": psd_sha}, {".psd"})
    require(set(native_psd.parent.iterdir()) == {native_psd}, "隔离验收目录应只含本版 PSD")
    native_root = isolated.parent.parent
    require(config.get("format") == "png" and native_path(config.get("output")) == native_root / "exports",
            "PSD 原生实换的输出位置与实际隔离版本不一致")
    report = read(evidence("exports/export-report.json"))
    samples = set((*STRESS_PRINTS, *PRINT_CLASSES))
    inputs = job.get("inputs")
    results = report.get("results")
    require(isinstance(inputs, list) and isinstance(results, list)
            and report.get("status") == "complete" and not report.get("failures")
            and report.get("completed_images") == report.get("planned_images") == len(scenes) * len(inputs)
            and len({r["id"] for r in inputs}) == len(inputs)
            and len(results) == len(inputs) and {r["id"] for r in inputs} == {r.get("artwork") for r in results}
            and samples <= {r["id"] for r in inputs}, "PSD 缺少完整的满版、网格、透明及四类真实印花原生实换")
    for row in inputs:
        kind = row["id"]
        if kind not in samples:
            continue
        # Inputs are copied into the review directory so the final evidence can travel with the batch.
        original = native_path(row["path"])
        name = original.name
        require(original.parent == native_root / "artwork", "原生实换配置的印花来自其他批次目录")
        source = evidence(f"artwork/{name}", True)
        if kind in PRINT_CLASSES:
            require(entries[f"artwork/{name}"] == expected_prints[kind], f"PSD 的 {kind} 原稿与已审实套不一致")
        require(source.stem == kind, "PSD 实换输入与登记的原稿类型不一致")
    seen = {n: set() for n in logical}
    for row in results:
        kind = row["artwork"]
        if kind not in samples:
            continue
        outputs = row.get("outputs")
        inspection = row.get("inspection", {})
        layers = inspection.get("instances", [])
        require(isinstance(layers, list) and len(layers) == sum(native_counts.values())
                and all(r.get("shared") is True and str(r.get("scene")) in native_counts for r in layers)
                and all(sum(str(r["scene"]) == n for r in layers) == count for n, count in native_counts.items()),
                f"PSD 的 {kind} 原生检查缺少实际共享印花实例")
        require(row.get("status") == "complete" and row.get("template") == job.get("id")
                and inspection.get("instances_by_scene") == native_counts
                and isinstance(outputs, list) and len(outputs) == len(logical)
                and set(map(str, row.get("requested_scene_ids", []))) == set(native_counts),
                f"PSD 的 {kind} 未实际替换全部场景和实例")
        declared = {native_path(p) for p in outputs}
        require(declared == {native_root / "exports" / kind / f"{n}.png" for n in logical},
                f"PSD 的 {kind} 输出与本批隔离工程或场景不符")
        for n in logical:
            file = evidence(f"exports/{kind}/{n}.png")
            seen[n].add(pixels(picture(file)))
    require(all(len(seen[n]) == (len(samples) if count else 1) for n, count in logical.items()),
            "PSD 原生实换未改变应替换的图位，或意外改变了固定图位")
    return logical, {n: {kind: files[f"exports/{kind}/{n}.png"] for kind in PRINT_CLASSES} for n in logical}


def review_psd(directory, data, gallery=None):
    require(gallery and data.get("version") == gallery.get("version"), "PSD 必须对应本批已审核的轮播版本")
    review_ref = gallery.get("review", {})
    gallery_report = read(checked_ref(directory, directory, review_ref, {".json"}))
    gallery_slots = suite_slots(gallery_report, data["version"])
    by_variant = {suite["variant"]: suite for suite in gallery_report["suites"]}
    templates = data.get("templates", [data])
    require(isinstance(templates, list) and templates, "请登记本批所有正式 PSD")
    checked, covered, actual_ids = {}, set(), set()
    for t in templates:
        ident = t.get("template_id")
        key = t.get("template_key", ident)
        variants = t.get("variants")
        require(text(ident) and text(key) and key not in checked and ident not in actual_ids
                and isinstance(variants, list) and variants and all(text(v) for v in variants)
                and len(set(variants)) == len(variants) and set(variants) <= gallery_slots.keys()
                and not covered.intersection(variants), "PSD 模板、规格未明确或重复绑定")
        covered.update(variants)
        actual_ids.add(ident)
        psd = artifact(directory, t["psd"], {".psd"})
        psd_header(psd)
        src = reference(psd)
        review_file = artifact(directory, t["review"], {".json"})
        index_file = artifact(directory, review_file.parent / "evidence-index.json", {".json"})
        review, index = read(review_file), read(index_file)
        require(review.get("quality_status") == "verified" and review.get("source_verified") is True
                and review.get("mapping_complete") is True and review.get("visual_pass") is True
                and review.get("psd_sha256") == index.get("psd_sha256") == src["sha256"],
                "PSD 仍为候选、原生实换未通过，或验收文件属于其他版本")
        def art_digests(v):
            return {kind: by_variant[v]["print_proof"]["classes"][kind]["artwork"]["sha256"] for kind in PRINT_CLASSES}
        arts = art_digests(variants[0])
        require(all(art_digests(v) == arts for v in variants), "共用 PSD 的规格须有相同的四类已审印花依据")
        logical, native_prints = check_native(directory, review_file, review, index, src["sha256"], arts)
        trial_file = artifact(directory, t["workbench_trial"], {".json"})
        trial = read(trial_file)
        slots = trial.get("slots")
        require(trial.get("psd_sha256") == src["sha256"] and trial.get("template_id") == ident
                and trial.get("gallery_review_sha256") == review_ref["sha256"] and trial.get("gray_layers_hidden") is True
                and isinstance(slots, dict) and slots, "PSD 缺当前已审轮播与真实工作台模板的无灰层试导")
        capture_file = checked_ref(directory, trial_file.parent, trial.get("native_receipt"), {".json"})
        capture = read(capture_file)
        identity = {k: capture.get(k) for k in ("request_id", "template_id", "psd_sha256", "template_scenes", "source",
                                                "source_sha256", "gallery_review_sha256", "settings")}
        capture_root = directory / "轮播图与PSD" / "工作台试导" / trial_key(identity)
        require(capture_file == capture_root / "native-trial.json", "试导回执须来自本批 capture_workbench_trial")
        state_path = directory / "插件批次状态.json"
        if state_path.exists():
            owner = read(state_path)
            require(capture.get("request_id") == owner.get("request_id") and capture.get("settings") == owner.get("export"),
                    "工作台试导回执属于其他生产请求或输出设置")
        require(capture.get("template_id") == ident and capture.get("psd_sha256") == src["sha256"]
                and capture.get("gallery_review_sha256") == review_ref["sha256"] and text(capture.get("operation_id"))
                and capture.get("preview_quality") == "full" and capture.get("source_sha256") in arts.values()
                and isinstance(capture.get("scenes"), dict), "工作台试导回执与本批 PSD、轮播版本或实际印花不符")
        active = [s["id"] for s in capture.get("template_scenes", []) if s.get("mode") != "skip"]
        bindings = {}
        numbers = set()
        scene_ids, scene_keys = set(), set()
        for slot, row in slots.items():
            require(isinstance(slot, str) and re.fullmatch(r"[1-9]", slot) and isinstance(row, dict), "工作台图位无效")
            n = row.get("scene", int(slot))
            actual = row.get("scene_id")
            stable = row.get("scene_key", actual)
            require(type(n) is int and n in logical and n not in numbers and text(actual) and actual not in scene_ids
                    and text(stable) and stable not in scene_keys and row.get("status") == "pass"
                    and conclusions(row.get("observations")), f"工作台图位 {slot} 缺实际场景或试导观察")
            image = checked_ref(directory, trial_file.parent, row, IMAGE_TYPES)
            picture(image)
            actual_shot = capture["scenes"].get(actual)
            require(isinstance(actual_shot, dict) and actual_shot.get("sha256") == row["sha256"],
                    f"图位 {slot} 未引用该工作台任务实际导出的场景")
            rendered = checked_ref(directory, capture_file.parent, actual_shot, IMAGE_TYPES)
            i = actual_shot.get("scene_index")
            require(type(i) is int and 0 <= i < len(active) and active[i] == actual
                    and rendered == capture_root / f"scene-{i}.png"
                    and re.fullmatch(rf"/media/previews/[a-f0-9]{{32}}/{i}\.png", actual_shot.get("asset", "")),
                    "试导场景、缓存来源或实际复制的图像与绑定工作台任务不符")
            tested_kind = next(kind for kind, sha in arts.items() if sha == capture["source_sha256"])
            require(same_scene(image, native_prints[n][tested_kind]), f"工作台图位 {slot} 的画面与同印花原生实换明显不同")
            for variant in variants:
                approved = gallery_slots[variant].get(int(slot), {})
                require(approved.get("print_instances") == logical[n]
                        and row.get("gallery_slot_sha256") == approved.get("sha256"),
                        f"{variant} 图位 {slot} 的已审场景或印花实例与 PSD 不符")
                for kind in PRINT_CLASSES:
                    approved_image = by_variant[variant]["print_proof"]["classes"][kind]["slots"][slot]
                    approved_path = checked_ref(directory, Path(review_ref["path"]).parent, approved_image, IMAGE_TYPES)
                    require(same_scene(approved_path, native_prints[n][kind]),
                            f"{variant} 图位 {slot} 的 {kind} 原生实换与已审套印画面明显不同")
            numbers.add(n)
            scene_ids.add(actual)
            scene_keys.add(stable)
            bindings[slot] = {"scene_key": stable, "scene_id": actual}
        require(numbers == set(logical) and scene_ids == capture["scenes"].keys()
                and all({str(n) for n in gallery_slots[v]} == set(bindings) for v in variants),
                "工作台试导未覆盖每个规格的全部已审图位和原生场景")
        checked[key] = {**src, "template_id": ident, "template_key": key, "variants": sorted(variants),
                        "slots": bindings, "review": reference(review_file), "index": reference(index_file),
                        "workbench_trial": reference(trial_file), "native_trial": reference(capture_file)}
    require(covered == set(gallery_slots), "PSD 实换与工作台试导未覆盖全部已审规格")
    result = {"templates": checked, "gallery_version": data["version"], "gallery_review_sha256": review_ref["sha256"]}
    if len(checked) == 1:
        only = next(iter(checked.values()))
        result.update({field: only[field] for field in ("path", "sha256", "review", "index", "workbench_trial")})
        result["slots"] = sorted(map(int, only["slots"]))
    return result


def mapping_rows(file, product_dir, verify_sources):
    rows = read(file).get("items")
    require(isinstance(rows, list) and rows, "SKU 图位清单为空")
    used_keys, cells, products, sources = set(), set(), {}, {}
    checked = []
    for row in rows:
        require(isinstance(row, dict), "SKU 图位行格式无效")
        sku, slot, variant = row.get("sku"), row.get("slot"), row.get("variant")
        template = row.get("template_key", row.get("template_id"))
        scene = row.get("scene_key", row.get("scene_id"))
        sheet, cell = row.get("sheet"), row.get("cell")
        require(all(text(v) for v in (sku, variant, template, scene, sheet, cell, row.get("source_path")))
                and sku == sku.strip() and type(slot) is int and 1 <= slot <= 9
                and re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", cell), "SKU、规格、模板、场景、印花或工作表图位无效")
        source = (file.parent / row["source_path"]).resolve()
        require(source.is_relative_to(product_dir) and source.suffix.lower() in SOURCE_TYPES,
                f"SKU {sku} 的印花须在本商品目录且能供工作台读取")
        if verify_sources and source not in sources:
            require(source.is_file(), f"SKU {sku} 的已登记印花源文件缺失")
            sources[source] = digest(source)
            picture(source)
        source_sha = row.get("source_sha256")
        require(text(source_sha) and re.fullmatch(r"[a-f0-9]{64}", source_sha)
                and (not verify_sources or sources[source] == source_sha), f"SKU {sku} 印花源文件已变化")
        identity = (variant, template, source, source_sha)
        require(products.setdefault(sku, identity) == identity, f"同一 SKU {sku} 的规格、模板或印花不一致")
        require((sku.casefold(), slot) not in used_keys and (sheet.casefold(), cell) not in cells, "重复的 SKU 图位或工作表单元格")
        used_keys.add((sku.casefold(), slot))
        cells.add((sheet.casefold(), cell))
        checked.append({**row, "template_key": template, "scene_key": scene, "source_path": str(source)})
    require(len({s.casefold() for s in products}) == len(products), "SKU 大小写冲突")
    return checked


def validate_mapping(directory, filename, product_dir=None):
    directory = Path(directory).resolve()
    product_dir = Path(product_dir).resolve() if product_dir else directory
    file = artifact(directory, filename, {".json"})
    ref = reference(file)
    rows = mapping_rows(file, product_dir, True)
    require(ref["sha256"] == digest(file), "SKU 映射正在变化，请重新登记")
    return {**ref, "images": len(rows)}


def bound_items(state, verify_sources=False):
    directory = Path(state["batch_dir"])
    psd, mapping = state.get("psd", {}), state.get("mapping", {})
    require(psd.get("templates") and mapping.get("path"), "须有已验证的正式 PSD 和冻结的 SKU 图位映射")
    file = checked_ref(directory, directory, mapping, {".json"})
    rows = mapping_rows(file, Path(state["product_dir"]).resolve(), verify_sources)
    by_sku, variants = {}, set()
    for row in rows:
        template = psd["templates"].get(row["template_key"])
        require(template and row["variant"] in template["variants"], f"SKU {row['sku']} 规格绑定了其他 PSD")
        slot = template["slots"].get(str(row["slot"]), {})
        require(slot and slot.get("scene_key") == row["scene_key"]
                and row.get("template_id", template["template_id"]) == template["template_id"]
                and row.get("scene_id", slot["scene_id"]) == slot["scene_id"], "SKU 与试导的模板或场景图位不符")
        row.update(template_id=template["template_id"], scene_id=slot["scene_id"])
        by_sku.setdefault(row["sku"], set()).add(str(row["slot"]))
        variants.add(row["variant"])
    require(all(by_sku[r["sku"]] == psd["templates"][r["template_key"]]["slots"].keys() for r in rows)
            and variants == {v for t in psd["templates"].values() for v in t["variants"]},
            "SKU 映射未覆盖所有规格和每套已审图位")
    return rows


def submission_rows(state):
    rows = bound_items(state, verify_sources=True)
    directory = Path(state["batch_dir"])
    for template in state["psd"]["templates"].values():
        checked_ref(directory, directory, template, {".psd"})
        for name in ("review", "index", "workbench_trial", "native_trial"):
            checked_ref(directory, directory, template[name], {".json"})
        index_file = Path(template["index"]["path"])
        for name, sha in read(index_file)["files"].items():
            checked_ref(directory, index_file.parent, {"path": name, "sha256": sha})
        trial = Path(template["workbench_trial"]["path"])
        for shot in read(trial)["slots"].values():
            checked_ref(directory, trial.parent, shot, IMAGE_TYPES)
    return rows


def submission_inputs(state):
    rows = submission_rows(state)
    return state["psd"], {(r["sku"], r["slot"]) for r in rows}


def validate_manifest(directory, state, filename):
    file = artifact(directory, filename, {".json"})
    value = read(file)
    expected = {(r["sku"], r["slot"]): r for r in submission_rows(state)}
    export = value.get("export", {})
    required = state["export"]
    require(export.get("mode") == required["mode"] and export.get("format") == required["format"]
            and all(export.get("settings", {}).get(k) == required[k] for k in ("width", "height", "quality", "ppi")),
            "工作台清单须沿用本批确定的输出参数")
    require(text(export.get("output")), "工作台清单缺少本批输出路径")
    output = (file.parent / export["output"]).resolve()
    require(output.is_relative_to(directory) and output != directory, "套图输出路径须位于当前批次")
    templates = {t["template_id"]: t for t in state["psd"]["templates"].values()}
    chosen = {}
    for t in value.get("templates", []):
        ident = t.get("template_id")
        master = templates.get(ident)
        require(master and ident not in chosen and t.get("sha256") == master["sha256"], "工作台模板与已验证的 PSD 不一致")
        scenes = t.get("scenes")
        require(isinstance(scenes, list) and scenes and all(type(s.get("slot")) is int for s in scenes),
                "工作台模板缺实际场景和平台图位")
        chosen[ident] = {s["slot"]: s.get("scene_id") for s in scenes}
        require(len(chosen[ident]) == len(scenes)
                and chosen[ident] == {int(k): s["scene_id"] for k, s in master["slots"].items()},
                "工作台模板的场景或图位与试导不一致")
    require(set(chosen) == set(templates), "工作台清单未覆盖全部正式 PSD")
    seen = set()
    for art in value.get("artworks", []):
        sku, ident = art.get("sku"), art.get("template_id")
        require(ident in chosen and text(art.get("path")), "工作台印花缺模板或源文件路径")
        for slot, scene_id in chosen[ident].items():
            key = (sku, slot)
            row = expected.get(key)
            require(row and key not in seen and row["template_id"] == ident and row["scene_id"] == scene_id
                    and Path(row["source_path"]) == (file.parent / art["path"]).resolve()
                    and row["source_sha256"] == art.get("sha256"), f"工作台 SKU {sku} 的实际印花、模板或场景与冻结映射不符")
            seen.add(key)
    require(seen == expected.keys(), "工作台清单与本批 SKU 图位不一致")
    return file
