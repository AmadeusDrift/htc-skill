"""Stage, verify, and package a local Seller Flex C-group run."""

from argparse import ArgumentParser
from collections import defaultdict
from contextlib import ExitStack, contextmanager
import csv
from dataclasses import dataclass
from datetime import date
import io
import json
import math
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import load_workbook
from PIL import Image, ImageChops, ImageDraw, ImageOps
import pymupdf as pdf

from print_library import PrintLibrary, file_hash
from special_products import FRAME_RULE, is_triptych_3040, needs_frame, panel_skus
import workbooks

FACTORIES = ("高璐工厂", "王总工厂", "石狮工厂")
DELIVERY = ("8点半", "烫画", "水晶标", *FACTORIES)
PROCESSES = ("UV", "烫画", "水晶标", "帆布画")
DAILY = "当日汇总"
DAILY_LAYOUT = "当日汇总_烫画整版_300ppi.png"
LAYOUT_WIDTH = 6732
LAYOUT_GAP = 118
HEADERS = ("批次", "Transshipment ID", "SKU", "FNSKU", "件数", "工厂", "工艺", "待核对",
           "商品名称", "规格", "材质", "单价", "包装", "配件", "备注", "八点半")
ART_EXT = (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff")
FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def optional_text(value):
    return "" if value is None else str(value).strip()


def positive_int(value):
    if isinstance(value, bool):
        raise ValueError(f"应为正整数，实际为 {value!r}")
    integer = int(value)
    if integer != (value if not isinstance(value, str) else float(value)) or integer < 1:
        raise ValueError(f"应为正整数，实际为 {value!r}")
    return integer


def yes(value):
    if value in (True, 1, "1", "是", "true", "TRUE"):
        return True
    if value in (False, 0, None, "", "0", "否", "false", "FALSE"):
        return False
    raise ValueError(f"未知八点半标记 {value!r}")


def parse_price(value):
    if type(value) in (int, float) and math.isfinite(value):
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value.strip()):
        converted = float(value)
        if math.isfinite(converted):
            return converted
    return None


def file_part(value):
    if not isinstance(value, str) or not value or FORBIDDEN.search(value) or value.endswith((" ", ".")) or value in (".", ".."):
        raise ValueError(f"ERP 标识无法作为 Windows 文件名：{value!r}")
    if value.split(".", 1)[0].upper() in {"CON", "PRN", "AUX", "NUL", *(f"{p}{n}" for p in ("COM", "LPT") for n in range(1, 10))}:
        raise ValueError(f"ERP 标识是保留的 Windows 文件名：{value!r}")
    return value


def batch_name(number):
    digits = "零一二三四五六七八九"
    if number < 10:
        return f"第{digits[number]}批"
    if number < 100:
        tens, ones = divmod(number, 10)
        return f"第{digits[tens] if tens > 1 else ''}十{digits[ones] if ones else ''}批"
    return f"第{number}批"


def within(directory, relative):
    path = PurePosixPath(relative)
    if path.is_absolute() or "\\" in relative or not path.parts or any(part == ".." for part in path.parts):
        raise ValueError(f"工作包含不安全相对路径 {relative!r}")
    for part in path.parts:
        file_part(part)
    target = directory.joinpath(*path.parts)
    if not target.resolve().is_relative_to(directory.resolve()):
        raise ValueError(f"路径通向工作包之外 {relative!r}")
    return target


@contextmanager
def package_root(path):
    if path.is_dir():
        yield path
        return
    with TemporaryDirectory(prefix="sellerflex-erp-") as temporary, ZipFile(path) as source:
        root = Path(temporary)
        seen = set()
        for record in source.infolist():
            target = within(root, record.filename.rstrip("/"))
            key = str(target).casefold()
            if key in seen:
                raise ValueError(f"ZIP 内路径重复 {record.filename!r}")
            seen.add(key)
            if record.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with source.open(record) as stream, target.open("wb") as output:
                    shutil.copyfileobj(stream, output)
        yield root


@dataclass
class Line:
    batch: int
    transfer_id: str
    sku: str
    fnsku: str
    units: int
    factory: str
    process: str
    review: str
    product_name: str | None
    spec: str | None
    material: str | None
    price: int | float | None
    packaging: str | None
    accessories: str | None
    note: str | None
    eight: bool
    package: Path
    label_path: Path | None
    label_pages: tuple | None
    product_image: Path | None
    quantity_column: str = ""
    work_image: Path | None = None
    panel_art: tuple[Path, ...] = ()
    panel_order: str | None = None

    def key(self):
        return self.transfer_id, self.sku, self.fnsku


def read_work_package(root):
    manifest = read_json(root / "批次说明.json")
    if manifest.get("schemaVersion") != 1:
        raise ValueError("批次说明.json 的 schemaVersion 应为 1")
    package_date = date.fromisoformat(manifest["date"]).isoformat()
    expected = {}
    batches = set()
    for batch in manifest["batches"]:
        number = positive_int(batch["number"])
        if number in batches:
            raise ValueError(f"批次说明重复声明 {batch_name(number)}")
        batches.add(number)
        for line in batch["rows"]:
            key = tuple(line[field] for field in ("transferId", "sku", "fnsku"))
            if key in expected:
                raise ValueError(f"批次说明重复订单明细：{key}")
            expected[key] = (number, positive_int(line["units"]), line)
    with (root / "拣货明细.xlsx").open("rb") as stream:
        workbook = load_workbook(stream, read_only=True, data_only=True)
        try:
            records = workbook["拣货明细"].values
            headers = tuple(next(records))
            if headers[:len(HEADERS)] != HEADERS:
                raise ValueError("拣货明细.xlsx 列名与 ERP 工作包 v1 不符")
            lines = []
            found = set()
            for row in records:
                if all(value is None for value in row):
                    continue
                (batch, tid, sku, fnsku, units, factory, process, review, name, spec,
                 material, price, packaging, accessories, note, eight) = row[:len(HEADERS)]
                key = (tid, sku, fnsku)
                if key not in expected or key in found or expected[key][:2] != (positive_int(batch), positive_int(units)):
                    raise ValueError(f"ERP 两份清单无法按 ID、SKU、FNSKU 核对：{key}")
                if not isinstance(tid, str) or not tid.strip() or tid != tid.strip() or any(char.isspace() for char in tid):
                    raise ValueError("ERP 工作包含无效 Transshipment ID")
                file_part(sku)
                file_part(fnsku)
                found.add(key)
                factory, process, review = map(optional_text, (factory, process, review))
                if factory and factory not in (*FACTORIES, "待核对"):
                    raise ValueError(f"ERP 工作包的工厂不受支持：{factory}")
                if process and process not in PROCESSES:
                    raise ValueError(f"ERP 工作包的工艺不受支持：{process}")
                if not review and (factory not in FACTORIES or not process):
                    raise ValueError(f"ERP 未为缺少分拣规则的明细标记待核对：{sku}")
                eight = yes(eight)
                if eight and process not in {"UV", "帆布画"}:
                    raise ValueError(f"八点半标记和工艺不一致：{sku}")
                metadata = expected[key][2]
                label = within(root, metadata["labelPath"]) if metadata.get("labelPath") else root / (factory or "待核对") / "标签" / f"{fnsku}.pdf"
                page_refs = metadata.get("labelPages")
                if page_refs is not None and (not isinstance(page_refs, list) or not page_refs or
                    any(type(index) is not int or index < 0 for index in page_refs) or len(page_refs) != len(set(page_refs))):
                    raise ValueError(f"ERP 标签页索引无效：{sku}")
                picture = find_art(
                    sku,
                    [root / folder / "产品主图"
                     for folder in dict.fromkeys((factory or "待核对", "待核对", "8点半"))],
                )
                lines.append(Line(positive_int(batch), tid, sku, fnsku, positive_int(units), factory, process,
                                  review, name, spec, material, parse_price(price),
                                  packaging, accessories, note, eight, root,
                                  label if label.is_file() else None,
                                  tuple(page_refs) if page_refs else None, picture,
                                  optional_text(metadata.get("quantityColumn"))))
        finally:
            workbook.close()
    if found != set(expected):
        raise ValueError("批次说明和拣货明细的订单明细数不同")
    return package_date, batches, lines


def find_art(sku, directories):
    for directory in directories:
        if not directory.is_dir():
            continue
        matches = [file for file in directory.iterdir()
                   if file.is_file() and file.stem == sku and file.suffix.lower() in ART_EXT]
        if len(matches) > 1:
            raise ValueError(f"完整 SKU {sku} 有多个同名图源，请选定一个")
        if matches:
            return matches[0]
    return None


def apply_overrides(lines, overrides):
    review_ids = {line.transfer_id for line in lines if line.review}
    by_key = {line.key(): line for line in lines}
    seen = set()
    for override in overrides:
        key = tuple(override[field] for field in ("transferId", "sku", "fnsku"))
        line = by_key.get(key)
        if key in seen or line is None or line.transfer_id not in review_ids:
            raise ValueError(f"本批分厂确认不匹配待核对明细：{key}")
        factory = override["factory"]
        if factory not in FACTORIES:
            raise ValueError(f"确认工厂不受支持：{factory}")
        line.factory = factory
        line.review = f"{line.review or '订单含待核对明细'}；本批工厂已确认：{factory}"
        seen.add(key)
    return review_ids


def extract_flat_background(image, source):
    """Only remove a near-uniform backdrop connected to the edge."""
    rgb = image.convert('RGB')
    width, height = rgb.size
    edge = {(x, y) for x in range(0, width, max(1, width // 48)) for y in (0, height - 1)}
    edge.update((x, y) for y in range(0, height, max(1, height // 48)) for x in (0, width - 1))
    samples = [rgb.getpixel(point) for point in edge]
    middle = tuple(sorted(pixel[channel] for pixel in samples)[len(samples) // 2] for channel in range(3))
    nearby = sum(max(abs(a - b) for a, b in zip(pixel, middle)) <= 18 for pixel in samples)
    if nearby < len(samples) * 0.8:
        raise ValueError(f'主图边缘背景不一致，请先提取印花并核对：{source.name}')
    difference = ImageChops.difference(rgb, Image.new('RGB', rgb.size, middle)).split()
    maximum = ImageChops.lighter(ImageChops.lighter(difference[0], difference[1]), difference[2])
    mask = maximum.point(lambda value: 0 if value <= 18 else 255)
    for point in edge:
        if mask.getpixel(point) == 0:
            ImageDraw.floodfill(mask, point, 128)
    alpha = mask.point(lambda value: 0 if value == 128 else 255)
    area = width * height
    removed = alpha.histogram()[0]
    if not area * 0.02 <= removed <= area * 0.98:
        raise ValueError(f'无法可靠分离此主图的背景，请先人工核对印花：{source.name}')
    image.putalpha(alpha)
    return image


def print_art(source, destination, *, extract=False):
    with Image.open(source) as raw:
        profile = raw.info.get("icc_profile")
        if profile:
            from PIL import ImageCms
            if ImageCms is None:
                raise ValueError(f"当前 Pillow 未启用色彩管理，无法转换已标色彩配置的图：{source.name}")
            try:
                input_profile = ImageCms.getOpenProfile(io.BytesIO(profile))
                output_profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB"))
                raw = ImageCms.profileToProfile(raw, input_profile, output_profile, outputMode="RGBA")
                profile = output_profile.tobytes()
            except ImageCms.PyCMSError as error:
                raise ValueError(f"无法将印花转换到 sRGB：{source.name}") from error
        image = ImageOps.exif_transpose(raw).convert("RGBA")
        if image.getchannel("A").getextrema()[0] != 0:
            if not extract:
                raise ValueError(f"印花不含透明背景，需先从获批源图本地制备：{source.name}")
            image = extract_flat_background(image, source)
        bounds = image.getchannel("A").getbbox()
        if not bounds:
            raise ValueError(f"印花没有可见像素：{source.name}")
        if image.size == (1000, 1000):
            image.save(destination, format="PNG", icc_profile=profile)
            return
        image = ImageOps.contain(image.crop(bounds), (998, 998), Image.Resampling.LANCZOS)
        canvas = Image.new("RGBA", (1000, 1000))
        canvas.paste(image, ((1000 - image.width) // 2, (1000 - image.height) // 2))
        canvas.save(destination, format="PNG", icc_profile=profile)


def previous_art(previous, state):
    if not previous:
        return {}
    return {
        tuple(record["key"]): (within(previous, record["path"]), record)
        for record in state["units"]
    }


def prepare_triptych(stage, print_store, index, line, artwork, record, previous, library):
    parent_hash = file_hash(line.product_image) if line.product_image else None
    prior_parts = {panel["sku"]: panel for panel in record.get("panels", [])}
    assets = []
    for position, sku in enumerate(panel_skus(line), 1):
        supplied = find_art(sku, artwork)
        target = print_store / f"{index:08d}-{position}.png"
        prior = prior_parts.get(sku)
        if supplied:
            print_art(supplied, target)
        elif prior and prior.get("sourceSha256") == parent_hash:
            source = within(previous, prior["path"])
            if file_hash(source) != prior["pngSha256"]:
                raise ValueError(f"上批 {sku} 单幅印花文件已变更")
            shutil.copyfile(source, target)
        elif not library.locate(line.process, sku, parent_hash, target):
            raise ValueError(f"缺少三联帆布画单幅 {sku}，请补齐左 1、中 2、右 3")
        assets.append((sku, target))
    line.panel_art = tuple(path for _, path in assets)
    line.work_image = line.panel_art[0]
    panels = []
    for sku, path in assets:
        send_art(stage, "8点半", line.batch, path, f"{sku}.png", "八点半印花", keep_existing=True)
        panels.append({"sku": sku, "path": path.relative_to(stage).as_posix(),
                       "sourceSha256": parent_hash, "pngSha256": file_hash(path)})
    return {"key": list(line.key()), "path": panels[0]["path"], "names": [f"{sku}.png" for sku, _ in assets],
            "craft": line.process, "art": {"origin": "approved", "approved": True}, "panels": panels}


def distribute_art(stage, previous, state, lines, artwork, review, library):
    prior = previous_art(previous, state)
    printed = []
    counters = defaultdict(int)
    used = defaultdict(set)
    print_store = stage / "_local" / "单张印花"
    print_store.mkdir(parents=True)
    for index, line in enumerate(lines, 1):
        if not line.process:
            continue
        key = line.key()
        old, record = prior.get(key, (None, {}))
        if is_triptych_3040(line):
            try:
                printed.append(prepare_triptych(stage, print_store, index, line, artwork, record, previous, library))
            except (ValueError, OSError) as error:
                review.append((line, str(error)))
            continue
        render_rule = FRAME_RULE if needs_frame(line) else None
        if old and render_rule and record.get("art", {}).get("renderRule") != render_rule:
            old, record = None, {}
        old_names = record.get("names", [])
        names = []
        namespace = "水晶标" if line.process == "水晶标" else "普通印花"
        counter = (namespace, line.sku.casefold())
        for _ in range(line.units):
            while True:
                counters[counter] += 1
                count = counters[counter]
                name = line.sku + (f"-{count}" if count > 1 else "") + ".png"
                if name.casefold() not in used[namespace]:
                    break
            names.append(name)
            used[namespace].add(name.casefold())
        if old and state.get("printNamingVersion") == 2 and old_names != names:
            raise ValueError("历史订单顺序或件数改变，无法沿用第一批产物的文件名")
        approved = None if old else find_art(line.sku, artwork)
        source = approved or line.product_image
        if old is None and source is None:
            review.append((line, "缺少该 SKU 的产品主图或印花源图"))
            continue
        normalized = print_store / f"{index:08d}.png"
        if old:
            if record.get("craft", line.process) != line.process:
                raise ValueError(f"首批 {line.sku} 的工艺已变更，请重新核对首批")
            shutil.copyfile(old, normalized)
            provenance = record.get("art", {"origin": "legacy", "approved": False, "sourceSha256": None})
            if provenance.get("pngSha256") and provenance["pngSha256"] != file_hash(normalized):
                raise ValueError(f"首批 {line.sku} 的印花文件已变更，请重新核对首批")
        else:
            source_hash = None
            try:
                try:
                    source_hash = file_hash(line.product_image or source)
                except OSError:
                    if approved is None:
                        raise
                if approved is None and library.locate(line.process, line.sku, source_hash, normalized, render_rule=render_rule):
                    provenance = {"origin": "library", "approved": True, "sourceSha256": source_hash}
                else:
                    if render_rule and approved is None:
                        raise ValueError(f"{line.sku} 需提供保留完整外框的透明印花")
                    print_art(source, normalized, extract=approved is None)
                    provenance = {
                        "origin": "approved" if approved else "auto",
                        "approved": approved is not None,
                        "sourceSha256": source_hash,
                    }
                if render_rule:
                    provenance["renderRule"] = render_rule
            except ValueError as error:
                review.append((line, str(error)))
                continue
            except OSError:
                if approved is None:
                    line.product_image = None
                review.append((line, f"不能读取印花源图：{source.name}"))
                continue
        line.work_image = normalized
        if line.eight:
            # Keep the internal per-piece names compatible with runs from before 8点半 was deduplicated.
            send_art(stage, "8点半", line.batch, normalized, f"{line.sku}.png", "八点半印花", keep_existing=True)
        else:
            for name in names:
                if line.process == "水晶标":
                    send_art(stage, "水晶标", line.batch, normalized, name)
                elif line.process == "烫画":
                    send_art(stage, "烫画", line.batch, normalized, name, "烫画单张")
                else:
                    folder = line.factory if line.factory in FACTORIES else "待核对"
                    send_art(stage, folder, line.batch, normalized, name, "印花单张")
        printed.append({
            "key": list(key), "path": normalized.relative_to(stage).as_posix(), "names": names,
            "craft": line.process, "art": {**provenance, "pngSha256": file_hash(normalized)},
        })
    return printed


def send_art(stage, factory, batch, source, name, subdirectory=None, *, keep_existing=False):
    for group in (batch_name(batch), DAILY):
        folder = stage / "交付" / factory / group
        if subdirectory:
            folder /= subdirectory
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name
        if not keep_existing or not target.exists():
            shutil.copyfile(source, target)


def label_pages(lines):
    by_document = defaultdict(list)
    for line in lines:
        if line.label_path:
            by_document[line.label_path].append(line)
    pages_by_key = {}
    for path, rows in by_document.items():
        with pdf.open(path) as document:
            count = len(document)
        references = [line for line in rows if line.label_pages is not None]
        if references:
            if len(references) != len(rows):
                raise ValueError(f"标签同文件的索引记录不全：{path.name}")
            indexed = [page for line in references for page in line.label_pages]
            if len(indexed) != len(set(indexed)) or max(indexed) >= count:
                raise ValueError(f"ERP 标签页索引重复或超出页数：{path.name}")
            for line in references:
                pages_by_key[line.key()] = line.label_pages
        elif count == sum(line.units for line in rows):
            offset = 0
            for line in rows:
                pages_by_key[line.key()] = tuple(range(offset, offset + line.units))
                offset += line.units
        elif len(rows) == 1 and count:
            pages_by_key[rows[0].key()] = tuple(range(count))
    return pages_by_key


def merged_labels(destination, lines, indexed, stack):
    available = [line for line in lines if line.key() in indexed]
    if not available:
        return
    documents = {}
    with pdf.open() as output:
        for line in sorted(available, key=lambda item: (item.fnsku, item.batch)):
            if line.label_path not in documents:
                documents[line.label_path] = stack.enter_context(pdf.open(line.label_path))
            source = documents[line.label_path]
            for page in indexed[line.key()]:
                output.insert_pdf(source, from_page=page, to_page=page)
        output.save(destination, garbage=4, deflate=True)


def get_template(roots, explicit, factory):
    if factory in explicit:
        return explicit[factory]
    for root in reversed(roots):
        directory = root / factory
        if directory.is_dir():
            files = sorted(file for file in directory.glob("*.xlsx") if not file.name.startswith("~$"))
            if len(files) > 1:
                raise ValueError(f"{factory} 有多个 Excel，请用 --template 指定原始模板")
            if files:
                return files[0]
    return None


def create_deliveries(stage, business_date, batches, lines, roots, explicit, review, review_ids, stack):
    indexed = label_pages(lines)
    for line in lines:
        if line.review:
            review.append((line, line.review))
        if line.key() not in indexed:
            review.append((line, "缺少可核对归属的 FNSKU 标签页"))
    no_label_ids = {line.transfer_id for line in lines if line.key() not in indexed}
    no_art_ids = {line.transfer_id for line in lines if line.work_image is None}
    reject_pack = review_ids | no_label_ids | no_art_ids
    short_date = business_date[2:].replace("-", "")
    for number in (*batches, 0):
        name = batch_name(number) if number else DAILY
        subset = [line for line in lines if not number or line.batch == number]
        for folder in DELIVERY:
            (stage / "交付" / folder / name).mkdir(parents=True, exist_ok=True)
        for factory in FACTORIES:
            destination = stage / "交付" / factory / name
            selected = [line for line in subset if line.factory == factory]
            if not selected:
                continue
            template = get_template(roots, explicit, factory)
            if template is None:
                raise ValueError(f"缺少 {factory} 的原始备货单模板，请在 --template 传入")
            workbooks.factory_order(template, destination / f"{short_date}{factory}备货单.xlsx", factory, business_date, selected)
            merged_labels(destination / f"{short_date}{factory}条码标.pdf", selected, indexed, stack)
            pack_ids = dict.fromkeys(line.transfer_id for line in selected if line.transfer_id not in reject_pack)
            (destination / f"{short_date}{factory}Pack.txt").write_text("".join(tid + "\n" for tid in pack_ids), encoding="utf-8", newline="\n")
        eight = [line for line in subset if line.eight]
        if eight:
            template = get_template(roots, explicit, "8点半")
            if template is None:
                raise ValueError("缺少八点半原始订单模板，请在 --template 传入")
            destination = stage / "交付" / "8点半" / name / f"{short_date}八点半.xlsx"
            workbooks.eight_order(template, destination, business_date, eight)
        pending = [(line, reason) for line, reason in review if not number or line.batch == number]
        if pending:
            folder = stage / "交付" / "待核对" / name
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / "待核对.csv").open("w", newline="", encoding="utf-8-sig") as stream:
                writer = csv.writer(stream)
                writer.writerow(("批次", "Transshipment ID", "SKU", "FNSKU", "件数", "工厂", "工艺", "待核对"))
                for line, reason in pending:
                    values = (line.batch, line.transfer_id, line.sku, line.fnsku, line.units,
                              line.factory, line.process, reason)
                    writer.writerow("'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@")) else value
                                    for value in values)


def create_jobs(stage, destination, previous, numbers, worker):
    jobs = []
    for number in numbers:
        name = batch_name(number)
        raw = stage / "交付" / "烫画" / name / "烫画单张"
        files = sorted(raw.glob("*.png"), key=lambda file: file.name.lower())
        if not files:
            continue
        prior = previous / "_local" / "排版" / name if previous else None
        folder = stage / "_local" / "排版" / name
        folder.mkdir(parents=True)
        result_folder = folder / "成品"
        result_folder.mkdir()
        result = folder / "result.json"
        if prior and (prior / "result.json").is_file():
            copy_verified_layout(prior, result_folder, len(files))
            write_json(result, {"success": True, "reused": True, "completed": list(range(len(files)))})
        else:
            if worker is None:
                raise ValueError("有烫画印花，请用 --worker 指定用户提供的 worker.jsx")
            absolute = lambda path: (destination / path.relative_to(stage)).as_posix()
            payload = {
                "files": [{"path": absolute(file), "name": file.name} for file in files],
                "outputFolder": absolute(result_folder), "resultFile": absolute(result),
                "maxRows": 5, "savePsd": False,
            }
            code = "#target photoshop\nvar POD_JOB = " + json.dumps(payload, ensure_ascii=True) + ";\n"
            code += "$.evalFile(new File(" + json.dumps(worker.as_posix(), ensure_ascii=True) + "));\n"
            (folder / "job.jsx").write_text(code, encoding="ascii")
        jobs.append({"batch": number, "count": len(files)})
    return jobs


def copy_verified_layout(job, destination, count):
    report = job / "result.json"
    if not report.is_file():
        raise ValueError(f"请先在 Photoshop 执行 {job / 'job.jsx'}")
    result = read_json(report)
    if result.get("success") is not True or result.get("completed") != list(range(count)):
        raise ValueError(f"{job.parent.name}/{job.name} 的 Photoshop 排版完成数不符")
    source = job / "成品"
    pngs = sorted(source.glob("*.png"))
    if len(pngs) != (count + 9) // 10:
        raise ValueError(f"{job.name} 的排版 PNG 页数不符")
    for index, png in enumerate(pngs):
        expected = min(10, count - 10 * index)
        rows = (expected + 1) // 2
        size = (LAYOUT_WIDTH, rows * 3307 + (rows - 1) * LAYOUT_GAP)
        with Image.open(png) as preview:
            if preview.format != "PNG" or preview.size != size:
                raise ValueError(f"{job.name} 的 {png.name} 排版格式或尺寸不符")
            if preview.mode not in {"RGBA", "LA"}:
                raise ValueError(f"{png.name} 缺少透明背景")
            min_alpha, max_alpha = preview.getextrema()[-1]
            if min_alpha != 0 or max_alpha == 0:
                raise ValueError(f"{png.name} 需要可见印花和透明背景")
    return [Path(shutil.copyfile(png, destination / png.name)) for png in pngs]


def merge_daily_layouts(layouts, destination):
    heights, profiles = [], set()
    for path in layouts:
        with Image.open(path) as page:
            dpi = tuple(round(value) for value in page.info.get("dpi", ()))
            if page.format != "PNG" or page.width != LAYOUT_WIDTH or page.mode not in {"RGBA", "LA"} or dpi != (300, 300):
                raise ValueError(f"{path.name} 必须为 {LAYOUT_WIDTH} 像素宽、300 ppi 的透明排版 PNG")
            heights.append(page.height)
            profiles.add(page.info.get("icc_profile"))
    if not heights or len(profiles) != 1:
        raise ValueError("烫画当日汇总需要至少一张排版 PNG，并使用相同颜色配置")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".sellerflex-layout-", dir=destination.parent) as temporary:
        pending = Path(temporary) / destination.name
        if len(layouts) == 1:
            shutil.copyfile(layouts[0], pending)
        else:
            height = sum(heights) + LAYOUT_GAP * (len(layouts) - 1)
            with Image.new("RGBA", (LAYOUT_WIDTH, height)) as merged:
                top = 0
                for path, page_height in zip(layouts, heights):
                    with Image.open(path) as page:
                        merged.paste(page, (0, top))
                    top += page_height + LAYOUT_GAP
                merged.save(pending, dpi=(300, 300), icc_profile=profiles.pop())
        pending.replace(destination)


def stage(args):
    destination = args.run.resolve()
    if destination.exists():
        raise ValueError("本次运行目录已存在，请使用新目录，或对现有目录执行 finalize")
    previous = args.previous_run.resolve() if args.previous_run else None
    state = read_json(previous / "_local" / "run.json") if previous else {}
    custom_library = getattr(args, "library_root", None)
    library_root = custom_library.absolute() if custom_library else configured_library(state)
    library = PrintLibrary(library_root)
    package_paths = list(dict.fromkeys(
        [Path(path) for path in state.get("packages", [])] + [path.resolve() for path in args.package]
    ))
    bundled_worker = Path(__file__).resolve().parents[1] / 'assets' / 'worker.jsx'
    worker = args.worker.resolve() if args.worker else bundled_worker if bundled_worker.is_file() else None
    if worker and not worker.is_file():
        raise ValueError(f"找不到 Photoshop worker：{worker}")
    explicit = {factory: Path(path) for factory, path in state.get("templates", {}).items()}
    for item in args.template:
        factory, separator, path = item.partition("=")
        if not separator or factory not in (*FACTORIES, "8点半") or not Path(path).is_file():
            raise ValueError("使用 --template '业务目录=模板.xlsx' 指定存在的模板")
        explicit[factory] = Path(path).resolve()
    prior_overrides = state.get("overrides", [])
    new_overrides = read_json(args.factory_overrides) if args.factory_overrides else []
    overrides = {
        tuple(item[key] for key in ("transferId", "sku", "fnsku")): item
        for item in (*prior_overrides, *new_overrides)
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        roots = [stack.enter_context(package_root(path)) for path in package_paths]
        lines = {}
        dates = set()
        numbers = set()
        for root in roots:
            business_date, batches, rows = read_work_package(root)
            dates.add(business_date)
            numbers.update(batches)
            for row in rows:
                if row.key() in lines and (lines[row.key()].batch, lines[row.key()].units) != (row.batch, row.units):
                    raise ValueError("两个 ERP 工作包对同一订单明细的批次或件数不一致")
                lines[row.key()] = row
        if len(dates) != 1 or not numbers:
            raise ValueError("每次处理一张业务日期，且 ERP 工作包须至少声明一批")
        business_date = dates.pop()
        if state and business_date != state["date"]:
            raise ValueError("上一份运行记录的业务日期与本批不同")
        if numbers != set(range(1, max(numbers) + 1)):
            raise ValueError("缺少更早批次 ERP 工作包，请找到第一批资料后接续")
        if max(numbers) > 1 and not previous:
            raise ValueError("补充批需使用第一批的运行目录接续首批图片和已完成排版")
        selected = sorted(lines.values(), key=lambda line: line.batch)
        review_ids = apply_overrides(selected, overrides.values())
        directory = Path(stack.enter_context(TemporaryDirectory(prefix=".sellerflex-", dir=destination.parent)))
        tree = directory / "run"
        tree.mkdir()
        review = []
        units = distribute_art(tree, previous, state, selected, args.artwork, review, library)
        create_deliveries(tree, business_date, sorted(numbers), selected, roots, explicit, review, review_ids, stack)
        jobs = create_jobs(tree, destination, previous, sorted(numbers), worker)
        write_json(tree / "_local" / "run.json", {
            "date": business_date, "packages": [str(path) for path in package_paths],
            "batches": sorted(numbers), "units": units, "jobs": jobs,
            "overrides": list(overrides.values()),
            "templates": {factory: str(path) for factory, path in explicit.items()},
            "printNamingVersion": 2,
            "libraryRoot": str(library_root) if library_root is not None else None,
        })
        tree.rename(destination)
        return destination


def configured_library(state):
    return Path(state["libraryRoot"]) if state.get("libraryRoot") else None


def archive_path(run, state):
    return run / f"{state['date'][2:].replace('-', '')}C组备货.zip"


def seed_art(root, craft, sku, png, source=None, fingerprint=None):
    if craft not in PROCESSES:
        raise ValueError(f"不支持的印花工艺：{craft}")
    file_part(sku)
    if source is not None and fingerprint is not None:
        raise ValueError("请只输入原图路径或 SHA-256 中的一项")
    library = PrintLibrary(root)
    return library.store(craft, sku, png, file_hash(source) if source is not None else fingerprint)


def archive_reviewed_run(run, state, library, approve_art, *, strict=False):
    if library.root is None and not strict:
        return 0
    entries = {}
    legacy_crafts = {}
    if strict and approve_art and any(not unit.get("craft") for unit in state["units"]):
        with ExitStack() as stack:
            for package in state["packages"]:
                root = stack.enter_context(package_root(Path(package)))
                _, _, lines = read_work_package(root)
                legacy_crafts.update((line.key(), line.process) for line in lines)
    for unit in state["units"]:
        provenance = unit.get("art", {})
        if not (approve_art or provenance.get("approved")):
            continue
        key = tuple(unit["key"])
        craft = unit.get("craft", legacy_crafts.get(key))
        if not craft:
            continue
        file_part(key[1])
        if craft not in PROCESSES:
            raise ValueError(f"不支持的印花工艺：{craft}")
        for item in unit.get("panels", [{"sku": key[1], "path": unit["path"], **provenance}]):
            sku = item["sku"]
            file_part(sku)
            path = within(run, item["path"])
            try:
                if item.get("pngSha256") and file_hash(path) != item["pngSha256"]:
                    raise ValueError("待归档文件内容已变更")
            except (OSError, ValueError) as error:
                if strict:
                    raise
                print(f"印花库：{craft}/{sku}.png 无法归档：{error}", file=sys.stderr)
                continue
            entries[craft, sku, item.get("sourceSha256"), item.get("renderRule")] = path
        if approve_art and provenance:
            provenance["approved"] = True
    saved = 0
    for (craft, sku, fingerprint, render_rule), path in entries.items():
        try:
            library.store(craft, sku, path, fingerprint, render_rule=render_rule)
            saved += 1
        except ValueError as error:
            if strict:
                raise
            print(f"印花库：{craft}/{sku}.png 无法归档：{error}", file=sys.stderr)
        except OSError:
            if strict:
                raise
            library.warn("写入失败，本地交付 ZIP 已保留。")
            break
    return saved


def seed_run(run, library_root, approve_art):
    state = read_json(run / "_local" / "run.json")
    archive = archive_path(run, state)
    if not archive.is_file():
        raise ValueError("请提供已完成最终打包的运行目录")
    with ZipFile(archive) as source:
        if source.testzip() is not None:
            raise ValueError("此运行目录的原交付 ZIP 校验失败")
    return archive_reviewed_run(run, state, PrintLibrary(library_root or configured_library(state)), approve_art, strict=True)


def finalize(run, *, library_root=None, approve_art=False):
    run = run.resolve()
    state = read_json(run / "_local" / "run.json")
    delivery = run / "交付"
    daily_pages = []
    for job in sorted(state["jobs"], key=lambda item: item["batch"]):
        name = batch_name(job["batch"])
        source = run / "_local" / "排版" / name
        target = delivery / "烫画" / name / "烫画排版"
        target.mkdir(parents=True, exist_ok=True)
        daily_pages.extend(copy_verified_layout(source, target, job["count"]))
    if daily_pages:
        daily = delivery / "烫画" / DAILY / "烫画排版"
        merge_daily_layouts(daily_pages, daily / DAILY_LAYOUT)
        for legacy in daily.glob("第*批_排版_*张_300ppi.png"):
            legacy.unlink()
    archive = archive_path(run, state)
    with TemporaryDirectory(prefix=".sellerflex-zip-", dir=run) as temporary:
        pending = Path(temporary) / archive.name
        with ZipFile(pending, "w", compression=ZIP_DEFLATED) as output:
            for path in sorted(delivery.rglob("*")):
                relative = path.relative_to(delivery)
                if relative.parts[0] == "烫画" and path.is_file() and path.suffix.lower() != ".png":
                    continue
                output.write(path, relative)
        with ZipFile(pending) as output:
            if output.testzip() is not None:
                raise ValueError("交付 ZIP 自检失败")
        pending.replace(archive)
    library = PrintLibrary(library_root or configured_library(state))
    archive_reviewed_run(run, state, library, approve_art)
    if approve_art:
        write_json(run / "_local" / "run.json", state)
    return archive


def inspect_packages(packages):
    with ExitStack() as stack:
        for path in packages:
            root = stack.enter_context(package_root(path))
            business_date, batches, lines = read_work_package(root)
            for batch in sorted(batches):
                print(business_date, batch_name(batch))
                for line in lines:
                    if line.batch == batch:
                        print("\t".join((line.sku, line.fnsku, str(line.units), line.factory, line.process, line.review)))


def main():
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    inspect = commands.add_parser("inspect")
    inspect.add_argument("package", type=Path, nargs="+")
    prepare = commands.add_parser("stage")
    prepare.add_argument("--package", type=Path, action="append", required=True)
    prepare.add_argument("--run", type=Path, required=True)
    prepare.add_argument("--previous-run", type=Path)
    prepare.add_argument("--artwork", type=Path, action="append", default=[])
    prepare.add_argument("--worker", type=Path)
    prepare.add_argument("--factory-overrides", type=Path)
    prepare.add_argument("--template", action="append", default=[])
    prepare.add_argument("--library-root", type=Path)
    archive = commands.add_parser("finalize")
    archive.add_argument("--run", type=Path, required=True)
    archive.add_argument("--library-root", type=Path)
    archive.add_argument("--approve-art", action="store_true")
    seed = commands.add_parser("seed")
    seed.add_argument("--library-root", type=Path)
    seed.add_argument("--run", type=Path)
    seed.add_argument("--approve-art", action="store_true")
    seed.add_argument("--craft", choices=PROCESSES)
    seed.add_argument("--sku")
    seed.add_argument("--png", type=Path)
    origin = seed.add_mutually_exclusive_group()
    origin.add_argument("--source", type=Path)
    origin.add_argument("--source-sha256")
    args = parser.parse_args()
    try:
        if args.command == "inspect":
            inspect_packages(args.package)
        elif args.command == "stage":
            print(stage(args))
        elif args.command == "finalize":
            print(finalize(args.run, library_root=args.library_root, approve_art=args.approve_art))
        elif args.run is not None:
            if any((args.craft, args.sku, args.png, args.source, args.source_sha256)):
                raise ValueError("历史运行目录与单张印花入库参数请分开使用")
            print(f"已归档 {seed_run(args.run, args.library_root, args.approve_art)} 个印花版本")
        else:
            if not all((args.craft, args.sku, args.png)) or args.approve_art:
                raise ValueError("单张入库需要 --craft、--sku 和 --png")
            print(seed_art(args.library_root, args.craft, args.sku, args.png, args.source, args.source_sha256))
    except (ValueError, KeyError, OSError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
