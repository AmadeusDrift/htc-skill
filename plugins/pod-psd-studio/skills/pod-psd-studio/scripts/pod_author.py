"""Prepare reproducible Photoshop jobs and record Codex visual review."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import os
import re
import shutil
import sys
import tempfile

from PIL import Image, ImageChops, ImageDraw, ImageOps
import numpy as np
from geometry import Mapping, UNIT_QUAD, effective_mask, match_edge, polygon_mask, seam_error, visible_faces
from precision import mapping_distortion, refine_alpha


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def save(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        staged = Path(handle.name)
        try:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        except BaseException:
            handle.close()
            staged.unlink(missing_ok=True)
            raise
    try:
        os.replace(staged, path)
    finally:
        staged.unlink(missing_ok=True)


def digest(path):
    with Path(path).open("rb") as stream:
        checksum = sha256()
        for block in iter(lambda: stream.read(1024*1024), b""):
            checksum.update(block)
        return checksum.hexdigest()


def gray(root, value, size):
    if isinstance(value, list):
        return polygon_mask(size, value)
    with Image.open(root / value) as source:
        if source.size != size:
            raise ValueError(f"Mask size differs from the scene: {value}")
        return source.convert("L")


def test_artwork(size, root):
    width, height = size
    full = Image.new("RGB", size, "#7446b8")
    full.save(root / "full.png")
    grid = Image.new("RGB", size, "#e8e9df")
    draw = ImageDraw.Draw(grid)
    cell = max(12, round(min(size) / 10))
    for x in range(0, width, cell):
        draw.line((x, 0, x, height), fill="#27558b", width=2)
    for y in range(0, height, cell):
        draw.line((0, y, width, y), fill="#27558b", width=2)
        draw.text((5, y+3), str(y//cell), fill="#101628")
    for n in range(-height, width, cell*3):
        draw.line((n, 0, n+height, height), fill="#a92352", width=3)
    grid.save(root / "grid.png")
    transparent = Image.new("RGBA", size)
    draw = ImageDraw.Draw(transparent)
    for fraction in (.23, .51, .78):
        x = width * .5
        y = height * fraction
        radius = width * .23
        draw.ellipse((x-radius, y-radius, x+radius, y+radius), outline="#e8ae5b", width=max(4, width//34))
        draw.line((x-radius*.5, y, x+radius*.5, y), fill="#e8ae5b", width=max(2, width//65))
    transparent.save(root / "transparent.png")


def alpha_png(mask, path):
    layer = Image.new("RGBA", mask.size, "white")
    layer.putalpha(mask)
    layer.save(path, dpi=(72, 72))


def structure_board(mask, panels, destination):
    """Sample each side of the visible outline at original pixel scale."""
    solid = np.asarray(mask.convert("L")) > 127
    ys, xs = np.nonzero(solid)
    if not xs.size:
        return
    anchors = []
    for fraction in (.20, .50, .80):
        x = int(xs.min() + fraction*(xs.max()-xs.min()))
        y = int(ys.min() + fraction*(ys.max()-ys.min()))
        vertical = np.flatnonzero(solid[:, x])
        horizontal = np.flatnonzero(solid[y, :])
        anchors.append([(x, int(vertical[0])) if vertical.size else None,
                        (x, int(vertical[-1])) if vertical.size else None,
                        (int(horizontal[0]), y) if horizontal.size else None,
                        (int(horizontal[-1]), y) if horizontal.size else None])
    tile, heading = 126, 18
    board = Image.new("RGB", (len(panels)*tile*4, heading+len(anchors)*tile), "#ededed")
    labels = ImageDraw.Draw(board)
    for panel, (label, path) in enumerate(panels):
        with Image.open(path) as source:
            image = source.convert("RGB")
        for row, row_anchors in enumerate(anchors):
            for column, point in enumerate(row_anchors):
                offset = (column*len(panels)+panel)*tile
                if row == 0:
                    labels.text((offset+3,3), f"{('Top','Bottom','Left','Right')[column]} {label}", fill="black")
                if point:
                    x, y = point
                    half = (tile-2)//2
                    board.paste(image.crop((x-half,y-half,x+half,y+half)), (offset+1,heading+row*tile))
    board.save(destination, quality=95)
    # Keep uninterrupted runs visible even when they fall between the sampled points.
    left, right = int(xs.min()), int(xs.max()) + 1
    columns = np.arange(left, right)
    visible = solid[:, columns]
    valid = visible.any(axis=0)
    top = visible.argmax(axis=0)
    bottom = solid.shape[0]-1-visible[::-1].argmax(axis=0)
    strip_height, margin = 48, 18
    ribbon = Image.new("RGB", (right-left, 2*len(panels)*(strip_height+margin)), "#ededed")
    ribbon_labels = ImageDraw.Draw(ribbon)
    for edge, boundary in enumerate((top,bottom)):
        rows = boundary[None, :] + np.arange(-strip_height//2, strip_height//2)[:, None]
        rows = np.clip(rows,0,solid.shape[0]-1)
        for panel, (label, source_path) in enumerate(panels):
            offset = (edge*len(panels)+panel)*(strip_height+margin)
            with Image.open(source_path) as source:
                pixels = np.asarray(source.convert("RGB"))
                strip = pixels[rows,columns[None,:]].copy()
            strip[:,~valid,:] = 237
            ribbon.paste(Image.fromarray(strip),(0,offset+margin))
            ribbon_labels.text((3,offset+3), f"{('Top','Bottom')[edge]} continuous / {label}", fill="black")
    ribbon.save(destination.with_name(destination.name.replace("fine-edges","fine-rims")), quality=96)


def structure_features(rows, size):
    features = []
    names = set()
    for feature in rows:
        ident, name = feature.get("id"), feature.get("name")
        if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", ident) or ident in names:
            raise ValueError("Structure feature IDs must be unique safe names")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"Give structure feature {ident} a descriptive name")
        box = feature.get("box")
        if (not isinstance(box, list) or len(box) != 4 or any(type(value) is not int for value in box)
                or not (0 <= box[0] < box[2] <= size[0] and 0 <= box[1] < box[3] <= size[1])):
            raise ValueError(f"Structure feature {ident} needs a valid image-space box")
        treatment = feature.get("treatment", "overlay")
        if treatment not in {"overlay", "protect", "approved_change"}:
            raise ValueError(f"Unknown structure treatment for {ident}")
        basis = feature.get("basis")
        if treatment == "approved_change" and (not isinstance(basis, str) or not basis.strip()):
            raise ValueError(f"Structure feature {ident} needs an approved change reference")
        names.add(ident)
        features.append({"id": ident, "name": name, "box": box, "treatment": treatment, "basis": basis})
    return features


def detail_board(paths, box, destination):
    x0, y0, x1, y1 = box
    columns = min(3, len(paths))
    width, height = x1-x0, y1-y0
    panels = Image.new("RGB", (width*columns, height*((len(paths)+columns-1)//columns)))
    for i, path in enumerate(paths):
        with Image.open(path) as panel:
            panels.paste(panel.convert("RGB").crop(box), (i%columns*width,i//columns*height))
    panels.save(destination, quality=95)


def prepare(manifest, out):
    job = load(manifest)
    root = manifest.parent
    if out.exists():
        raise ValueError("Prepare into a new output directory for each revision")
    out.mkdir(parents=True)
    work = out / "evidence"
    work.mkdir()
    assets = out / "artwork"
    assets.mkdir()
    scene_size = tuple(job["document"])
    canvas = tuple(job["canvas"])
    scene_configs, review = [], []
    for number, scene in enumerate(job["scenes"], 1):
        original = Image.open(root / scene["original"]).convert("RGB")
        base = Image.open(root / scene["base"]).convert("RGB")
        if original.size != scene_size or base.size != scene_size:
            raise ValueError(f"Scene {number} does not match the declared document size")
        original_path = work / f"{number}-original.png"
        base_path = work / f"{number}-base.png"
        original.save(original_path)
        base.save(base_path, dpi=(72, 72))
        overlay = original.copy()
        prints = []
        instances = []
        for instance in scene.get("instances", []):
            ident = instance["id"]
            if not ident.isascii() or not ident.replace("-", "").replace("_", "").isalnum():
                raise ValueError(f"Unsafe instance name: {ident}")
            if any(item["id"] == ident for item in instances):
                raise ValueError(f"Duplicate instance: {ident}")
            product = gray(root, instance["product"], scene_size)
            printable = gray(root, instance["printable"], scene_size)
            protected = gray(root, instance.get("protected", []), scene_size)
            objects = []
            for item in instance.get("occluders", []):
                obj_id = item["id"]
                if not obj_id.isascii() or not obj_id.replace("-", "").replace("_", "").isalnum():
                    raise ValueError(f"Unsafe occluder name: {obj_id}")
                if obj_id in {obj["id"] for obj in objects}:
                    raise ValueError(f"Duplicate occluder: {obj_id}")
                kind = item["kind"]
                mode = item.get("mode", "preserve")
                if kind not in {"opaque", "translucent", "structure"} or mode not in {"preserve", "matte"}:
                    raise ValueError(f"Invalid occluder kind or mode: {obj_id}")
                if mode == "matte" and kind != "translucent":
                    raise ValueError("A transmission matte is only valid for a translucent occluder")
                # Preserve a flattened, unknown transmission as a holdout.
                matte = gray(root, item["mask"], scene_size)
                if "trimap" in item:
                    if kind != "opaque":
                        raise ValueError("Image-color trimap refinement requires an opaque occluder")
                    trimap = gray(root, item["trimap"], scene_size)
                    region = trimap.getbbox()
                    if not region:
                        raise ValueError(f"Empty trimap: {obj_id}")
                    matte = Image.new("L", scene_size)
                    refined = refine_alpha(np.asarray(original.crop(region)), np.asarray(trimap.crop(region)))
                    matte.paste(Image.fromarray(refined), region[:2])
                if kind == "translucent" and mode == "preserve":
                    matte = matte.point(lambda v: 255 if v >= 128 else 0)
                matte = ImageChops.darker(product, matte)
                matte.save(work / f"{number}-{ident}-occluder-{obj_id}.png")
                protected = ImageChops.lighter(protected, matte)
                objects.append({"id": obj_id, "kind": kind, "mode": mode, "basis": item.get("basis", "estimated"),
                                "bbox": matte.getbbox()})
            protected = ImageChops.darker(product, protected)
            for kind, mask in (("product", product), ("printable", printable), ("protected", protected)):
                mask.save(work / f"{number}-{ident}-{kind}.png")
            overlay.paste("#1ecadd", (0, 0, *scene_size), printable.point(lambda v: v // 4))
            overlay.paste("#f14569", (0, 0, *scene_size), protected.point(lambda v: v // 2))
            faces = instance["faces"]
            mappings = [None if face.get("artwork") == "preserve" else
                        Mapping(face.get("source", UNIT_QUAD), face["target"]) for face in faces]
            seam_report = []
            for fold in instance.get("folds", []):
                a, b = fold["faces"]
                if a == b or min(a, b) < 0 or max(a, b) >= len(faces):
                    raise ValueError(f"{scene['label']}/{ident}: invalid fold faces")
                first, second = mappings[a], mappings[b]
                if first is None or second is None:
                    raise ValueError("An unprinted surface cannot share a print mapping")
                edge = fold["edge"]
                previous = seam_error(first, second, edge)
                original_target = second.target.copy()
                if fold.get("snap_endpoints", False):
                    snapped = second.target.copy()
                    for point, target in zip(edge, first.project(edge)):
                        positions = np.where(np.linalg.norm(second.source - point, axis=1) < 1e-8)[0]
                        if len(positions) != 1:
                            raise ValueError("Cannot snap an unanchored fold endpoint")
                        snapped[positions[0]] = target
                    second = Mapping(second.source, snapped)
                    mappings[b] = second
                corrected = match_edge(first, second, edge)
                corner_drift = float(abs(corrected.project(second.source) - original_target).max())
                if corner_drift > fold.get("max_corner_drift", 6):
                    raise ValueError(f"{scene['label']}/{ident}: fold corner drift {corner_drift:.1f}px requires correction")
                seam_report.append({"faces": [a, b], "before_px": previous, "segment_px": first.project(edge).tolist(),
                                    "after_px": seam_error(first, corrected, edge), "corner_drift_px": corner_drift})
                ImageDraw.Draw(overlay).line([tuple(p) for p in first.project(edge)], fill="yellow", width=2)
            for fold, result in zip(instance.get("folds", []), seam_report):
                a, b = result["faces"]
                result["after_px"] = seam_error(mappings[a], mappings[b], fold["edge"])
                result.update(mapping_distortion(mappings[a], mappings[b], fold["edge"]))
                if result["after_px"] > 0.25:
                    raise ValueError(f"{scene['label']}/{ident}: adjacent folds disagree after alignment")
            bounds_by_face = []
            for index, (face, mapping) in enumerate(zip(faces, mappings)):
                if len(faces) > 1 and "mask" not in face:
                    raise ValueError(f"{scene['label']}/{ident}: every split face needs a mask")
                bounds = gray(root, face["mask"], scene_size) if "mask" in face else Image.new("L", scene_size, 255)
                bounds_by_face.append(bounds)
            if len(faces) > 1:
                bounds_by_face = visible_faces(bounds_by_face, [face.get("depth", 0) for face in faces])
            declared_faces = Image.new("L", scene_size)
            for bounds in bounds_by_face:
                declared_faces = ImageChops.lighter(declared_faces, bounds)
            gaps = effective_mask(product, printable, protected, ImageChops.invert(declared_faces))
            gap_pixels = int(np.sum(np.asarray(gaps) > 224))
            gaps.save(work / f"{number}-{ident}-unmapped.png")
            overlay.paste("#ff9b24", (0, 0, *scene_size), gaps)
            for index, (face, mapping, bounds) in enumerate(zip(faces, mappings, bounds_by_face)):
                if mapping is None:
                    overlay.paste("#ffd552", (0, 0, *scene_size), ImageChops.darker(product, bounds).point(lambda v: v//3))
                    continue
                mask = effective_mask(product, printable, protected, bounds)
                if not mask.getbbox():
                    raise ValueError(f"{scene['label']}/{ident}: empty visible mask")
                alpha = work / f"{number}-{ident}-face-{index+1}.png"
                alpha_png(mask, alpha)
                prints.append({"id": f"{ident}_{index+1}", "quad": mapping.full_quad(),
                               "alpha_mask": str(alpha), "blend": face.get("blend", "normal")})
            structure_board(product, [("source",original_path),("base",base_path)],
                            work / f"detail-{number}-{ident}-fine-edges-pre.jpg")
            features = structure_features(instance.get("features", []), scene_size)
            for feature in features:
                detail_board([original_path, base_path], feature["box"],
                             work / f"detail-{number}-{ident}-feature-{feature['id']}-pre.jpg")
            instances.append({"id": ident, "basis": instance["basis"], "folds": seam_report, "occluders": objects,
                              "review_fine_structure": True,
                              "features": features,
                              "unmapped_candidate_pixels": gap_pixels,
                              "surfaces": [{"part": f.get("part", "front"), "artwork": f.get("artwork", "replace"),
                                            "depth": f.get("depth", 0)} for f in faces]})
        overlay.save(work / f"{number}-overlay.png")
        scene_configs.append({"number": number, "base": str(base_path), "prints": prints})
        review.append({"number": number, "label": scene["label"], "instances": instances,
                       "base_status": scene["base_status"]})
    if not any(scene["prints"] for scene in scene_configs):
        raise ValueError("At least one replaceable instance is required")
    test_artwork(canvas, assets)
    inputs = [{"id": name, "path": str(assets / f"{name}.png")} for name in ("full", "grid", "transparent")]
    actual = job.get("review_artworks")
    if actual is not None:
        kinds = ("text", "cutout", "text_graphic", "full_bleed")
        if not isinstance(actual, dict) or set(actual) != set(kinds):
            raise ValueError("review_artworks must contain the four actual approved print samples")
        for name in kinds:
            source = (root / actual[name]).resolve(strict=True)
            target = assets / (name + source.suffix.lower())
            shutil.copyfile(source, target)
            inputs.append({"id": name, "path": str(target)})
    ids = [str(scene["number"]) for scene in scene_configs]
    ppi = job.get("ppi", 72)
    psd = out / "candidate.psd"
    isolated = out / "isolated"
    build = {"require_prebuild_review": True,
             "templates": [{"id": job["id"], "output": str(psd), "source": str(out / "mother.psd"),
                            "document": list(scene_size), "canvas": list(canvas), "ppi": ppi,
                            "scenes": scene_configs, "expected_scene_ids": ids}], "report": str(out / "build-report.json")}
    export = {"schema_version": "pod-mockup/1", "format": "png", "output_layout": "artwork",
              "output": str(out / "exports"), "jobs": [{"id": job["id"],
              "template": str(isolated / psd.name), "expected_scene_ids": ids,
              "expected_instances_by_scene": {str(s["number"]): len(s["prints"]) for s in scene_configs},
              "profile": {"canvas": list(canvas), "ppi": ppi, "mode": "canvas", "fit": "contain"},
              "inputs": inputs}]}
    save(out / "build.json", build)
    save(out / "export.json", export)
    save(out / "review-plan.json", review)
    print(f"Prepared {len(ids)} scene(s) in {out}")


def check_results(plan, results, stages):
    expected = {(s["number"], i["id"]): i for s in plan for i in s["instances"]}
    actual = [(r["scene"], r["instance"]) for r in results]
    if len(set(actual)) != len(actual) or set(actual) != expected.keys():
        raise ValueError("Visual review must cover every replaceable instance exactly once")
    for result in results:
        if any(result.get(stage) not in {"pass", "revise", "unverified"} for stage in stages):
            raise ValueError("Record a visual conclusion for each stage")
        if not result.get("observations"):
            raise ValueError("Each result requires visual evidence")
        instance = expected[result["scene"], result["instance"]]
        if instance.get("review_fine_structure"):
            fine = result.get("fine_structure", {})
            for stage in stages:
                if result[stage] == "pass":
                    item = fine.get(stage, {}) if isinstance(fine, dict) else {}
                    if (not isinstance(item, dict) or item.get("status") not in {"preserved", "not_applicable"}
                            or not isinstance(item.get("note"), str) or not item["note"].strip()):
                        raise ValueError("A visual pass requires an explicit fine structure review and note")
                    checked = item.get("features", {})
                    for feature in instance.get("features", []):
                        ident = feature["id"]
                        detail = checked.get(ident) if isinstance(checked, dict) else None
                        expected_status = "matches_approved_change" if feature["treatment"] == "approved_change" else "preserved"
                        if (not isinstance(detail, dict) or detail.get("status") != expected_status
                                or not isinstance(detail.get("note"), str) or not detail["note"].strip()):
                            raise ValueError(f"Fine structure feature {ident} requires its own visual result")


def pre_review(out, findings):
    visual = load(findings)
    check_results(load(out / "review-plan.json"), visual["results"], ("prebuild",))
    paths = [out / "build.json", out / "review-plan.json", *sorted(out.glob("evidence/*.png")),
             *sorted(out.glob("evidence/detail-*-pre.jpg"))]
    save(out / "prebuild-review.json", {**visual, "checksums": {
        str(p.relative_to(out)).replace("\\", "/"): digest(p) for p in paths
    }})


def isolate(out):
    out = out.resolve()
    with (out / ".pod-isolate.lock").open("ab+") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            except OSError as exc:
                raise TimeoutError("POD_ISOLATION_BUSY: retry the current PSD revision") from exc
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        return isolate_revision(out)


def isolate_revision(out):
    source = out / "candidate.psd"
    if source.resolve() != source:
        raise ValueError("Isolate the candidate saved inside this revision")
    export = load(out / "export.json")
    job = export["jobs"][0]
    checksum = digest(source)
    batch_file = next((p / "插件批次状态.json" for p in (out, *out.parents) if (p / "插件批次状态.json").is_file()), None)
    owner = {"source": str(source.resolve()), "job_id": job["id"], "sha256": checksum}
    if batch_file:
        registered = load(batch_file)
        if Path(registered["batch_dir"]).resolve() != batch_file.parent:
            raise ValueError("The recorded batch directory does not own this PSD")
        owner["batch_id"] = registered["batch_id"]
        owner["request_id"] = registered.get("request_id")
    names = {p.name: p for p in out.iterdir() if re.fullmatch(r"isolated(?:_v(?:[2-9]|[1-9][0-9]+))?", p.name)}
    def order(name):
        return int(name.split("_v")[1]) if "_v" in name else 1
    for name in sorted(names, key=order):
        folder = names[name]
        if not folder.is_dir() or folder.resolve() != folder:
            continue
        candidate = folder / source.name
        marker = out / ("." + name + "-source.json")
        if (not candidate.is_file() or candidate.resolve() != candidate or set(folder.iterdir()) != {candidate}
                or not marker.is_file() or marker.resolve() != marker):
            continue
        try:
            prior = load(marker)
        except (OSError, ValueError):
            continue
        if prior == owner and digest(candidate) == checksum:
            break
    else:
        number = max((order(name) for name in names), default=0) + 1
        while True:
            name = "isolated" if number == 1 else f"isolated_v{number}"
            folder = out / name
            if (out / ("." + name + "-source.json")).exists():
                number += 1
                continue
            try:
                folder.mkdir()
                break
            except FileExistsError:
                number += 1
        candidate = folder / source.name
        shutil.copyfile(source, candidate)
        if digest(candidate) != checksum:
            raise ValueError("The candidate changed during isolation; retry the current revision")
        save(out / ("." + name + "-source.json"), owner)
    job.update(template=str(candidate), template_sha256=checksum)
    save(out / "export.json", export)
    return candidate


def evidence(out):
    plan = load(out / "review-plan.json")
    report = load(out / "exports/export-report.json")
    export = load(out / "export.json")["jobs"][0]
    if report["status"] != "complete" or report["completed_images"] != len(plan)*len(export["inputs"]):
        raise ValueError("Photoshop exports are incomplete")
    psd = digest(out / "candidate.psd")
    isolated = Path(export["template"]).resolve()
    if (isolated.parent.parent != out.resolve() or isolated.name != "candidate.psd"
            or not re.fullmatch(r"isolated(?:_v(?:[2-9]|[1-9][0-9]+))?", isolated.parent.name)
            or export.get("template_sha256") != psd or psd != digest(isolated)):
        raise ValueError("The rendered PSD differs from the current candidate")
    coverage = []
    for scene in plan:
        n = scene["number"]
        paths = [out / "evidence" / f"{n}-{name}.png" for name in ("original", "overlay", "base")]
        paths += [out / "exports" / name / f"{n}.png" for name in ("full", "grid", "transparent")]
        board = Image.new("RGB", (1200, 800), "white")
        for index, path in enumerate(paths):
            with Image.open(path) as panel:
                board.paste(ImageOps.contain(panel.convert("RGB"), (395, 375)),
                            (index % 3 * 400, index // 3 * 400 + 22))
            ImageDraw.Draw(board).text((index % 3 * 400 + 5, index // 3 * 400 + 5),
                                       path.stem if index < 3 else path.parent.name, fill="black")
        board.save(out / "evidence" / f"review-{n}.jpg", quality=92)
        for instance in scene["instances"]:
            perimeter = out / "evidence" / f"{n}-{instance['id']}-product.png"
            if perimeter.is_file():
                with Image.open(perimeter) as mask:
                    structure_board(mask, [("source",paths[0]),("full",paths[3]),("clear",paths[5])],
                                    out / "evidence" / f"detail-{n}-{instance['id']}-fine-edges-post.jpg")
            for feature in instance.get("features", []):
                detail_board(paths, feature["box"],
                             out / "evidence" / f"detail-{n}-{instance['id']}-feature-{feature['id']}-post.jpg")
            targets = [(obj["id"], obj["bbox"]) for obj in instance.get("occluders", []) if obj.get("bbox")]
            for j, fold in enumerate(instance.get("folds", []), 1):
                points = np.array(fold["segment_px"])
                minimum, maximum = points.min(axis=0), points.max(axis=0)
                targets.append((f"seam-{j}", [int(v) for v in [*minimum,*maximum]]))
            for label, (left, top, right, bottom) in targets:
                with Image.open(paths[0]) as source:
                    box = (max(0,left-15), max(0,top-15),
                           min(source.width,right+16), min(source.height,bottom+16))
                w, h = box[2]-box[0], box[3]-box[1]
                panels = Image.new("RGB", (w*3,h*2))
                for k, path in enumerate(paths):
                    with Image.open(path) as panel:
                        panels.paste(panel.convert("RGB").crop(box), (k%3*w,k//3*h))
                panels.save(out / "evidence" / f"detail-{n}-{instance['id']}-{label}.jpg", quality=94)
        masks = sorted(out.glob(f"evidence/{n}-*-face-*.png"))
        if masks:
            with Image.open(paths[3]) as rendered:
                solid = np.max(np.abs(np.asarray(rendered.convert("RGB"), dtype=int) - [116, 70, 184]), axis=2) <= 4
            alpha = np.maximum.reduce([np.asarray(Image.open(p).getchannel("A")) for p in masks])
            coverage.append({"scene": n, "opaque_mask_pixels": int(np.sum(alpha == 255)),
                             "opaque_mask_without_test_color_px": int(np.sum((alpha == 255) & ~solid)),
                             "test_color_outside_mask_px": int(np.sum((alpha == 0) & solid))})
    assets = [out / name for name in ("build.json", "export.json", "prebuild-review.json", "review-plan.json",
                                      "exports/export-report.json")]
    assets += sorted(p for p in (out / "evidence").iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg"})
    assets += [Path(row["path"]) for row in export["inputs"]]
    assets += [out / "exports" / row["id"] / f"{s['number']}.png" for row in export["inputs"] for s in plan]
    files = {p.relative_to(out).as_posix(): digest(p) for p in assets}
    save(out / "evidence-index.json", {"psd_sha256": psd, "files": files, "scenes": plan,
                                      "coverage_diagnostic": coverage})


def record(out, findings):
    index = load(out / "evidence-index.json")
    visual = load(findings)
    if visual["psd_sha256"] != index["psd_sha256"] or digest(out / "candidate.psd") != index["psd_sha256"]:
        raise ValueError("Visual review refers to a different PSD revision")
    for filename, checksum in index["files"].items():
        if digest(out / filename) != checksum:
            raise ValueError(f"Review evidence changed: {filename}")
    check_results(index["scenes"], visual["results"], ("prebuild", "actual_export"))
    prior = load(out / "prebuild-review.json")
    before = {(r["scene"], r["instance"]): r["prebuild"] for r in prior["results"]}
    if any(before[r["scene"], r["instance"]] != r["prebuild"] for r in visual["results"]):
        raise ValueError("Final review conflicts with the saved prebuild review")
    source_verified = all(s["base_status"] == "verified" and
                          all(i["basis"] == "verified" and all(o["basis"] == "verified" for o in i.get("occluders", []))
                              for i in s["instances"]) for s in index["scenes"])
    visual_pass = all(r["prebuild"] == r["actual_export"] == "pass" for r in visual["results"])
    mapping_complete = all(i.get("unmapped_candidate_pixels", 0) == 0
                           for s in index["scenes"] for i in s["instances"])
    approved = source_verified and visual_pass and mapping_complete
    save(out / "visual-review.json", {**visual, "quality_status": "verified" if approved else "candidate",
                                       "source_verified": source_verified, "visual_pass": visual_pass,
                                       "mapping_complete": mapping_complete})


def audit_native(out, project_file):
    project = load(project_file)
    inspection = load(out / "native-geometry.json")
    if Path(inspection["template"]).resolve() != (out / "candidate.psd").resolve():
        raise ValueError("Native geometry must be inspected from the current candidate path")
    measurements = []
    for number, scene in enumerate(project["scenes"], 1):
        for instance in scene.get("instances", []):
            prefix, layer_map = instance["id"], {}
            for layer in inspection["inspection"]["instances"]:
                if layer["scene"] != str(number) or not layer.get("native_quad"):
                    continue
                label = layer["name"].split("_", 2)[-1]
                if label.rsplit("_", 1)[0] == prefix:
                    face = int(label.rsplit("_", 1)[1])-1
                    layer_map[face] = Mapping(UNIT_QUAD, np.array(layer["native_quad"]).reshape(4,2))
            for fold in instance.get("folds", []):
                a, b = fold["faces"]
                if a not in layer_map or b not in layer_map:
                    raise ValueError(f"Missing native geometry for scene {number}/{prefix}")
                first, other, edge = layer_map[a], layer_map[b], fold["edge"]
                measurements.append({"scene": number, "instance": prefix, "faces": [a,b],
                                     "seam_error_px": seam_error(first, other, edge),
                                     **mapping_distortion(first, other, edge)})
    save(out / "native-seam-audit.json", {"psd_sha256": digest(out / "candidate.psd"), "folds": measurements})


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("prepare", "pre-review", "isolate", "evidence", "record", "audit-native"):
        args = sub.add_parser(command)
        args.add_argument("output", type=Path)
        if command in ("prepare", "pre-review", "record", "audit-native"):
            args.add_argument("input", type=Path)
    args = parser.parse_args()
    out = args.output.resolve()
    if args.command == "prepare":
        prepare(args.input.resolve(), out)
    elif args.command in ("pre-review", "record", "audit-native"):
        {"pre-review": pre_review, "record": record, "audit-native": audit_native}[args.command](out, args.input.resolve())
    else:
        {"isolate": isolate, "evidence": evidence}[args.command](out)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(str(error))
