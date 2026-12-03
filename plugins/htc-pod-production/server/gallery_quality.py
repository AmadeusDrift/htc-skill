"""Check the actual gallery and the four print samples shown for operator review."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import tempfile
import unicodedata

from artifacts import artifact, digest, read, reference, require

try:
    from PIL import Image, ImageChops, ImageDraw, ImageOps, ImageStat
except ImportError:
    Image = None


IMAGE_TYPES = {".jpg", ".jpeg", ".png"}
ARTWORK_TYPES = IMAGE_TYPES | {".tiff", ".tif", ".webp", ".bmp"}
PRINT_CLASSES = ("text", "cutout", "text_graphic", "full_bleed")
PRINT_LABELS = ("A  Transparent text", "B  Transparent cutout", "C  Text and graphic", "D  Full bleed")
QUALITY_CHECKS = {"scenes", "composition", "selling_points", "visual_proof", "product_fidelity", "mobile_readable"}
PLAN_FIELDS = {
    "scene": "场景", "composition": "构图", "lighting": "光线", "buyer_question": "买家问题",
    "selling_point": "核心卖点", "planned_evidence": "画面证据", "fact_source": "事实来源",
}
DISTINCT_FIELDS = ("buyer_question", "selling_point", "composition", "planned_evidence")


def normalized(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def picture(path):
    require(Image is not None, "当前插件 Python 缺少图像解码依赖 Pillow")
    formats = {".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".webp": "WEBP",
               ".bmp": "BMP", ".tif": "TIFF", ".tiff": "TIFF"}
    try:
        with Image.open(path) as source:
            require(source.format == formats.get(path.suffix.lower()), f"图像实际格式与扩展名不符：{path.name}")
            # verify() checks PNG chunks. load() also forces decompression of the pixel data.
            source.verify()
        with Image.open(path) as source:
            source.load()
            return ImageOps.exif_transpose(source).convert("RGBA")
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError(f"无法解码实际图像：{path.name}") from exc


def checked_ref(directory, base, value, suffix=None):
    require(isinstance(value, dict) and isinstance(value.get("path"), str) and value["path"].strip(),
            "缺少已登记的证据文件路径")
    file = artifact(directory, base / value["path"], suffix)
    require(digest(file) == value.get("sha256"), f"证据文件已变化：{file.name}")
    return file


def pixels(image):
    checksum = hashlib.sha256(str(image.size).encode())
    checksum.update(image.convert("RGBa").tobytes())
    return checksum.digest()


def suite_slots(document, version):
    require(isinstance(document, dict) and type(document.get("version")) is int and document["version"] == version,
            "轮播记录版本与当前版本不一致")
    suites = document.get("suites")
    require(isinstance(suites, list) and suites, "没有轮播套图")
    by_variant = {}
    for suite in suites:
        require(isinstance(suite, dict), "轮播规格格式无效")
        variant = suite.get("variant")
        require(isinstance(variant, str) and normalized(variant) and variant not in by_variant, "套图规格为空或重复")
        slots = suite.get("slots")
        require(isinstance(slots, list) and slots, f"{variant} 缺轮播图位")
        by_number = {}
        for row in slots:
            require(isinstance(row, dict), f"{variant} 图位格式无效")
            slot = row.get("slot")
            require(type(slot) is int and 1 <= slot <= 9 and slot not in by_number, f"{variant} 图位无效或重复")
            by_number[slot] = row
        by_variant[variant] = by_number
    return by_variant


def check_plan(directory, filename, version):
    file = artifact(directory, filename, {".json"})
    plan = read(file)
    suites = suite_slots(plan, version)
    scope = plan.get("scope")
    require(scope in {"full", "specified"}, "轮播策划须标明制作范围")
    context_limits = {}
    if scope == "specified":
        basis = plan.get("scope_basis")
        require(isinstance(basis, str) and normalized(basis), "限定范围须登记本批适用依据")
        authority = plan.get("scope_reference", {})
        require(isinstance(authority, dict) and authority.get("kind") in {"user_request", "channel_template", "approved_revision"},
                "限定范围须注明用户原请求、渠道模板或已审核版本")
        # Retain an independent snapshot of the actual scope, including explicitly selected slots.
        scope_file = checked_ref(directory, file.parent, authority, {".json"})
        approved = read(scope_file)
        require(isinstance(approved, dict) and isinstance(approved.get("basis"), str)
                and normalized(approved["basis"]) and approved.get("kind") == authority["kind"]
                and approved.get("slots") == {v: sorted(slots) for v, slots in suites.items()},
                "已登记的范围依据与规格、图位不符")
        context_limits = approved.get("context_minimum", {})
        require(isinstance(context_limits, dict) and context_limits.keys() <= suites.keys()
                and all(type(value) is int and 0 <= value <= len(suites[variant]) for variant, value in context_limits.items()),
                "限定的实景数量须对应实际渠道或用户要求及本批规格")
        if authority["kind"] == "user_request":
            from gallery_messages import messages
            state_file = artifact(directory, "插件批次状态.json", {".json"})
            require(any(role == "user" and body.strip() == approved["basis"].strip()
                        for role, _, body in messages(read(state_file))), "限定图位的用户原话与本批图像对话不符")
        else:
            state_file = directory / "插件批次状态.json"
            product = Path(read(state_file)["product_dir"]).resolve() if state_file.is_file() else directory
            source = checked_ref(product, scope_file.parent, approved.get("source"))
            require(source != scope_file and isinstance(approved.get("location"), str) and normalized(approved["location"]),
                    "限定范围须指出原渠道资料或已审版本中的具体位置")
    for variant, slots in suites.items():
        if scope == "full":
            require(set(slots) == set(range(1, 8)), f"{variant} 完整首套默认须覆盖 1 至 7 图位，其他图数请登记实际依据")
        seen = {key: {} for key in DISTINCT_FIELDS}
        contexts = set()
        for slot, row in slots.items():
            for field, label in PLAN_FIELDS.items():
                value = row.get(field)
                require(isinstance(value, str) and normalized(value), f"{variant} 图位 {slot} 缺{label}")
                if field in seen:
                    key = normalized(value)
                    require(key not in seen[field], f"{variant} 图位 {slot} 的{label}重复，参见图位 {seen[field].get(key)}")
                    seen[field][key] = slot
            require(type(row.get("is_context_scene")) is bool, f"{variant} 图位 {slot} 缺场景类型")
            if row["is_context_scene"]:
                contexts.add(normalized(row["scene"]))
        minimum = context_limits.get(variant, 3 if len(slots) >= 3 else 0)
        require(len(contexts) >= minimum, f"{variant} 当前范围须包含至少 {minimum} 个真实且不同的使用场景")
    return file, suites


def white_background(image):
    paper = Image.new("RGBA", image.size, "white")
    return Image.alpha_composite(paper, image.convert("RGBA")).convert("RGB")


def same_scene(first, second):
    # PSD, provisional mapping and Workbench may encode at different sizes or use slightly different resampling.
    def thumbnail(path):
        raw = white_background(picture(path))
        return ImageOps.pad(raw, (48, 48), Image.Resampling.LANCZOS, color="white")
    return max(ImageStat.Stat(ImageChops.difference(thumbnail(first), thumbnail(second))).mean) <= 16


def make_sheet(paths, labels, columns, target):
    canvas = Image.new("RGB", (384 * columns, 408 * math.ceil(len(paths) / columns)), "white")
    boxes = []
    for i, (path, label) in enumerate(zip(paths, labels)):
        shot = ImageOps.contain(white_background(picture(path)), (384, 384), Image.Resampling.LANCZOS)
        left = i % columns * 384 + (384 - shot.width) // 2
        top = i // columns * 408 + 24 + (384 - shot.height) // 2
        boxes.append([left, top, left + shot.width, top + shot.height])
        canvas.paste(shot, (left, top))
        ImageDraw.Draw(canvas).text((i % columns * 384 + 5, i // columns * 408 + 4), label, fill="black")
    require(target.suffix.lower() in IMAGE_TYPES, "审核总览与四宫格须使用 PNG 或 JPEG")
    ext = target.suffix.lower()
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=ext, delete=False) as handle:
        stage = Path(handle.name)
    try:
        canvas.save(stage, **({"quality": 95} if ext in {".jpg", ".jpeg"} else {}))
        if target.exists():
            require(target.is_file() and digest(stage) == digest(target), f"拼图内容已变化，请为新版选用新文件名：{target.name}")
        else:
            # The caller holds the batch sheet lock. An interrupted write never leaves a partial image.
            stage.replace(target)
    finally:
        stage.unlink(missing_ok=True)
    return boxes


def verify_sheet(path, paths, boxes, columns):
    sheet = picture(path)
    require(isinstance(boxes, list) and len(boxes) == len(paths), f"{path.name} 的拼图区域未覆盖全部成图")
    rectangles = []
    for i, (source, box) in enumerate(zip(paths, boxes)):
        require(isinstance(box, list) and len(box) == 4 and all(type(v) is int for v in box),
                f"{path.name} 缺少实际拼图坐标")
        x, y, right, bottom = box
        require(0 <= x < right <= sheet.width and 0 <= y < bottom <= sheet.height
                and all(right <= x0 or bottom <= y0 or x >= x1 or y >= y1 for x0, y0, x1, y1 in rectangles),
                f"{path.name} 拼图区越界或重叠")
        if columns == 2 and len(paths) == 4:
            require((x + right >= sheet.width) == bool(i % 2) and (y + bottom >= sheet.height) == (i >= 2),
                    f"{path.name} 须按四种印花的顺序排成 2×2")
        rectangles.append(box)
        actual = white_background(sheet.crop(box))
        expected = white_background(picture(source))
        width, height = actual.size
        require(max(width, height) >= min(256, max(expected.size)), f"{path.name} 内图太小，请使用可辨认的审核拼图")
        require(max(abs(width - height * expected.width / expected.height) / width,
                    abs(height - width * expected.height / expected.width) / height) < .05,
                f"{path.name} 内成图比例与原件不同")
        # Compare the referenced tile with decoded pixels. Permit ordinary JPEG and resize differences.
        a = actual.resize((48, 48), Image.Resampling.LANCZOS)
        b = expected.resize((48, 48), Image.Resampling.LANCZOS)
        require(max(ImageStat.Stat(ImageChops.difference(a, b)).mean) <= 6,
                f"{path.name} 拼图与当前实际成图不符：{source.name}")


def print_review(directory, base, variant, suite, slots):
    proof = suite.get("print_proof")
    require(isinstance(proof, dict) and proof.get("gray_layers_hidden") is True, f"{variant} 缺少无灰层的实际套印记录")
    source = checked_ref(directory, base, proof.get("template"), {".psd", ".json"})
    if source.suffix.lower() == ".json":
        mapping = read(source)
        require(isinstance(mapping, dict) and bool(mapping), f"{variant} 缺少实际印花映射")
    else:
        from production_inputs import psd_header
        psd_header(source)
    receipt = read(checked_ref(directory, base, proof.get("render_receipt"), {".json"}))
    require(isinstance(receipt, dict) and receipt.get("template_sha256") == proof["template"]["sha256"]
            and receipt.get("engine") in {"photoshop", "taotu", "mapped_preview"} and receipt.get("operation_id")
            and receipt.get("status") == "complete" and isinstance(receipt.get("prints"), dict),
            f"{variant} 缺少当前候选 PSD 或印花映射的实套导出记录")
    classes = proof.get("classes")
    require(isinstance(classes, dict) and set(classes) == set(PRINT_CLASSES), f"{variant} 缺少四类实际印花")
    main = min(slots)
    heads, inputs = [], {}
    seen_inputs = set()
    by_slot = {n: set() for n in slots}
    for kind in PRINT_CLASSES:
        sample = classes[kind]
        require(isinstance(sample, dict), f"{variant} 缺实际印花原稿与输出")
        art = checked_ref(directory, base, sample.get("artwork"), ARTWORK_TYPES)
        im = picture(art)
        if kind in {"text", "cutout"}:
            low, high = im.getchannel("A").getextrema()
            require(low < 255 and high > 0, f"{variant} 的 {kind} 原稿缺少实际透明底或可见像素")
        signature = pixels(im)
        require(signature not in seen_inputs, f"{variant} 不同印花类型重复使用同一原稿")
        seen_inputs.add(signature)
        inputs[kind] = sample["artwork"]["sha256"]
        rows = sample.get("slots")
        require(isinstance(rows, dict) and set(rows) == {str(n) for n in slots},
                f"{variant} 的 {kind} 实套未覆盖全部图位")
        expected = {"artwork_sha256": sample["artwork"]["sha256"], "slots": {slot: row.get("sha256") for slot, row in rows.items()}}
        require(receipt["prints"].get(kind) == expected, f"{variant} 的 {kind} 原稿或图位与实际导出记录不符")
        for n in slots:
            rendered = checked_ref(directory, base, rows[str(n)], IMAGE_TYPES)
            bitmap = pixels(picture(rendered))
            by_slot[n].add(bitmap)
            if n == main:
                heads.append(rendered)
    for n, row in slots.items():
        instances = row.get("print_instances")
        require(type(instances) is int and instances >= 0 and (n != main or instances > 0),
                f"{variant} 图位 {n} 缺少实际印花实例数，主图须可换印花")
        require(not by_slot[n].intersection(seen_inputs), f"{variant} 图位 {n} 不可用原稿代替实际套印")
        require(len(by_slot[n]) == (4 if instances else 1), f"{variant} 图位 {n} 的实际套印或固定画面不符")
    contact = checked_ref(directory, base, proof.get("contact_sheet"), IMAGE_TYPES)
    verify_sheet(contact, heads, proof["contact_sheet"].get("panels"), 2)
    return reference(contact), inputs


def check_review(directory, version, plan_ref, overview, review_name):
    require(plan_ref and plan_ref.get("version") == version and review_name, "先登记同版轮播策划和实际成图自查")
    plan_file, planned = check_plan(directory, plan_ref["path"], version)
    require(digest(plan_file) == plan_ref["sha256"], "轮播策划已变化，请重新登记和自查")
    path = artifact(directory, review_name, {".json"})
    report = read(path)
    reviewed = suite_slots(report, version)
    require(report.get("overview_sha256") == digest(overview)
            and report.get("plan_sha256") == plan_ref["sha256"], "轮播自查引用了其他总览或策划")
    checks = report.get("checks")
    require(isinstance(checks, dict) and all(checks.get(key) is True for key in QUALITY_CHECKS),
            "场景、构图、卖点、画面证据、产品保真或手机可读性自查尚未通过")
    require(planned.keys() == reviewed.keys(), "实际轮播与策划套图不一致")
    shots_for_display = []
    contacts, inputs = {}, {}
    for variant, shots in reviewed.items():
        require(shots.keys() == planned[variant].keys(), f"{variant} 实际轮播未覆盖全部策划图位")
        used = set()
        observed = set()
        for slot in sorted(shots):
            row = shots[slot]
            evidence = row.get("observed_evidence")
            require(row.get("verdict") == "pass" and isinstance(evidence, str) and normalized(evidence),
                    f"{variant} 图位 {slot} 需复核实际成图中的卖点证据")
            evidence_key = normalized(evidence)
            require(evidence_key not in observed, f"{variant} 图位 {slot} 的成图卖点证据重复")
            observed.add(evidence_key)
            image = artifact(directory, path.parent / row["image"], IMAGE_TYPES)
            checksum = digest(image)
            require(checksum == row.get("sha256"), f"{variant} 图位 {slot} 的成图已变化，请重做自查")
            signature = pixels(picture(image))
            require(image != overview and signature not in used, f"{variant} 图位 {slot} 重复使用同一成图或总览")
            used.add(signature)
            shots_for_display.append(image)
        suite = next(s for s in report["suites"] if s["variant"] == variant)
        contacts[variant], inputs[variant] = print_review(directory, path.parent, variant, suite, shots)
    verify_sheet(overview, shots_for_display, report.get("overview_panels"), None)
    return {**reference(path), "contact_sheets": contacts, "print_artworks": inputs,
            "display_paths": [str(overview), *(c["path"] for c in contacts.values())]}


def build_review_sheets(directory, report_name, overview_name):
    """Produce review sheets and their tile coordinates directly from the actual versioned exports."""
    file = artifact(directory, report_name, {".json"})
    report = read(file)
    suites = suite_slots(report, report["version"])
    paths, labels = [], []
    def output(name):
        require(isinstance(name, str) and bool(name.strip()), "请提供批次内的新拼图文件名")
        path = (file.parent / name).resolve()
        require(path.is_relative_to(directory), f"拼图须使用批次内的输出文件：{name}")
        return path
    # Resolve all destinations before writing any file. Revisions preserve previously reviewed exports.
    overview = output(overview_name)
    contacts = [output(s["print_proof"]["contact_sheet"]["path"]) for s in report["suites"]]
    require(len(set([overview, *contacts])) == len(contacts) + 1, "审核拼图输出不能重名")
    for i, (suite, contact) in enumerate(zip(report["suites"], contacts), 1):
        slots = suites[suite["variant"]]
        for n in sorted(slots):
            paths.append(artifact(directory, file.parent / slots[n]["image"], IMAGE_TYPES))
            labels.append(f"{i} / {n}")
        proof = suite["print_proof"]
        heads = [checked_ref(directory, file.parent, proof["classes"][kind]["slots"][str(min(slots))], IMAGE_TYPES)
                 for kind in PRINT_CLASSES]
        panels = make_sheet(heads, PRINT_LABELS, 2, contact)
        proof["contact_sheet"].update(sha256=digest(contact), panels=panels)
    report["overview_panels"] = make_sheet(paths, labels, min(4, len(paths)), overview)
    report["overview_sha256"] = digest(overview)
    from production import save
    save(file, report)
    return {"overview": str(overview), "contact_sheets": [str(path) for path in contacts]}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description="用本版实际轮播和四款实套主图生成发审图片")
    cli.add_argument("batch", type=Path)
    cli.add_argument("review")
    cli.add_argument("overview")
    args = cli.parse_args()
    from production import exclusive
    with exclusive(args.batch.resolve() / ".gallery-sheets.lock"):
        print(json.dumps(build_review_sheets(args.batch.resolve(), args.review, args.overview), ensure_ascii=False))
