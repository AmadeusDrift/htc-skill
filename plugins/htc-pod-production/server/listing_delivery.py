"""Read native Amazon templates and publish a checked workbook from the frozen batch."""
import copy
import csv
import hashlib
import io
import os
import posixpath
import re
import shutil
import tempfile
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from artifacts import artifact, digest, read, reference, require


MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
M = "{" + MAIN + "}"
REL_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
SUFFIXES = {".xlsx", ".xlsm"}
TEMPLATE_DIRS = {"上架样板", "上架表模板", "上架模板", "上架表样板", "上架样表", "上架表格", "上架表", "上架表模版",
                 "上架模版", "上架表样表", "listing-template", "listing-templates"}
FOLDERS = ("第一工作流成果", "SKU命名", "产品命名", "图片命名", "其他相关资料")
JOURNAL = ".htc-listing-publication.json"
INVENTORY_HEADER = ("BIN", "Merchant SKU", "Quantity", "Disposition (GOOD/BAD)",
                    "Expiration Date (DD/MM/YYYY)", "Manufacturing Date (DD/MM/YYYY)")
CELL = re.compile(r"([A-Z]{1,3})([1-9][0-9]*)$")


class MissingRequired(ValueError):
    """Confirmed business facts still absent after applying all frozen inputs."""
    def __init__(self, items):
        self.items = self.missing_required = items
        detail = "、".join(f"{i['sku']} {i['sheet']}!{i['cell']}（{i['label']}）" for i in items[:15])
        super().__init__(f"仍缺 {len(items)} 个明确必填业务字段：{detail}")


def col_number(col):
    value = 0
    for char in col:
        value = value * 26 + ord(char) - ord("A") + 1
    return value


def col_letter(number):
    out = ""
    while number:
        number, offset = divmod(number - 1, 26)
        out = chr(65 + offset) + out
    return out


def column(cell):
    return CELL.fullmatch(cell.get("r"))[1]


def numeric(sheet, n, col):
    node = sheet.cells.get(n, {}).get(col)
    if node is None or node.get("t", "n") != "n" or node.find(M + "f") is not None:
        return None
    try:
        value = Decimal(sheet.val(n, col))
        return value if value.is_finite() else None
    except InvalidOperation:
        return None


def plain_text(node):
    # Rich strings also permit phonetic runs. Those are annotations, not displayed text.
    return "".join(n.text or "" for n in node.findall(M + "t") + node.findall(M + "r/" + M + "t"))


def basic_field(header):
    return re.split(r"[\[#.]", header.casefold(), maxsplit=1)[0].strip()


def parse_field(header):
    text = header.casefold().strip()
    base = basic_field(text)
    direct = {
        "contribution_sku": "sku", "item_sku": "sku", "seller_sku": "sku", "sku": "sku",
        "parentage_level": "role", "parent_child": "role", "parentage": "role",
        "parent_sku": "parent", "parent_item_sku": "parent",
        "item_name": "title", "item_title": "title", "product_description": "description",
        "main_product_image_locator": "image1", "main_image_url": "image1",
    }
    if base in direct:
        return direct[base]
    if base == "child_parent_sku_relationship" and ("parent_sku" in text or text == base):
        return "parent"
    match = re.fullmatch(r"(?:other_product_image_locator|other_image_url)_?([0-9]+)?", base)
    occurrence = re.search(r"#([1-9][0-9]*)", text)
    if match:
        return "image" + str(1 + int(match[1] or (occurrence[1] if occurrence else 1)))
    match = re.fullmatch(r"bullet_point_?([1-9][0-9]*)?", base)
    if match:
        return "bullet" + str(int(match[1] or (occurrence[1] if occurrence else 1)))
    if base == "item_package_dimensions":
        match = re.search(r"\.(length|width|height)\.(value|unit)$", text)
        if match:
            return match[1] + ("_unit" if match[2] == "unit" else "")
    if base in {"package_length", "package_width", "package_height", "package_weight", "item_package_weight"}:
        return base.split("_")[-1] + ("_unit" if text.endswith(".unit") else "")
    match = re.fullmatch(r"(?:item_)?package_(length|width|height|weight)_(unit(?:_of_measure)?|uom|inches|pounds)", base)
    if match:
        return match[1] if match[2] in {"inches", "pounds"} else match[1] + "_unit"
    return ""


def xmlpart(package, name):
    try:
        return ET.fromstring(package.read(name))
    except (KeyError, ET.ParseError) as exc:
        raise ValueError(f"工作簿 XML 部件缺失或无效：{name}") from exc


class Book:
    def __init__(self, path):
        self.path = Path(path)
        try:
            self.zip = ZipFile(path)
        except (OSError, BadZipFile) as exc:
            raise ValueError(f"无法打开原生工作簿：{path}") from exc
        try:
            require(len(set(self.zip.namelist())) == len(self.zip.namelist()), "工作簿含重名原生部件")
            types = xmlpart(self.zip, "[Content_Types].xml")
            if self.path.suffix.lower() == ".xlsm":
                require(any("macroEnabled.main+xml" in (e.get("ContentType") or "") for e in types),
                        "XLSM 缺原生宏工作簿内容类型")
            book = xmlpart(self.zip, "xl/workbook.xml")
            rels = {e.get("Id"): e.get("Target") for e in xmlpart(self.zip, "xl/_rels/workbook.xml.rels")
                    if (e.get("Type") or "").endswith("/worksheet") and e.get("TargetMode") != "External"}
            self.sheets = {}
            self.sheet_indices = {}
            for index, node in enumerate(book.find(M + "sheets")):
                target = rels.get(node.get(REL_ID))
                if target:
                    self.sheet_indices[node.get("name")] = str(index)
                    self.sheets[node.get("name")] = (target.lstrip("/") if target.startswith("/")
                                                     else posixpath.normpath(posixpath.join("xl", target)))
            self.names = {(e.get("localSheetId"), e.get("name", "").casefold()): e.text or ""
                          for e in book.findall(M + "definedNames/" + M + "definedName")}
            self.strings = []
            if "xl/sharedStrings.xml" in self.zip.namelist():
                self.strings = [plain_text(e) for e in xmlpart(self.zip, "xl/sharedStrings.xml").findall(M + "si")]
            self.loaded = {}
        except BaseException:
            self.zip.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.zip.close()

    def sheet(self, name):
        if name not in self.loaded:
            self.loaded[name] = Sheet(self, name)
        return self.loaded[name]

    def value(self, cell, formula=True):
        if cell is None:
            return ""
        expr = cell.find(M + "f")
        if expr is not None and formula:
            return "=" + (expr.text or "")
        kind = cell.get("t", "n")
        value = cell.findtext(M + "v", "")
        if kind == "inlineStr":
            inline = cell.find(M + "is")
            return plain_text(inline) if inline is not None else ""
        if kind == "s":
            require(value.isdecimal() and int(value) < len(self.strings), "工作簿包含无效的共享字符串索引")
            return self.strings[int(value)]
        return value


class Sheet:
    def __init__(self, book, name):
        self.book, self.name, self.part = book, name, book.sheets[name]
        self.root = xmlpart(book.zip, self.part)
        self.data = self.root.find(M + "sheetData")
        require(self.data is not None, f"工作表缺数据区：{name}")
        self.rows = {int(r.get("r")): r for r in self.data.findall(M + "row")}
        self.cells = {number: {column(c): c for c in row.findall(M + "c")} for number, row in self.rows.items()}

    def val(self, number, col, formula=True):
        return self.book.value(self.cells.get(number, {}).get(col), formula=formula)

    def labels(self, number):
        return {col: self.book.value(c) for col, c in self.cells.get(number, {}).items() if self.book.value(c)}

    def headers(self):
        for number in sorted(self.rows):
            if number > 60:
                break
            labels = self.labels(number)
            keys = [parse_field(value) for value in labels.values()]
            if "sku" in keys and any(k in keys for k in ("title", "image1", "role")):
                fields = {}
                for col, name in labels.items():
                    key = parse_field(name)
                    if key:
                        require(key not in fields, f"工作表 {self.name} 的机器字段不唯一：{name}")
                        fields[key] = col
                return number, labels, fields
        return None

    def put(self, row, col, value):
        cells = self.cells[row]
        if col not in cells:
            node = ET.Element(M + "c", {"r": col + str(row)})
            parent = self.rows[row]
            index = next((i for i, c in enumerate(parent) if c.tag != M + "c" or
                          col_number(column(c)) > col_number(col)), len(parent))
            parent.insert(index, node)
            cells[col] = node
        cell = cells[col]
        for child in list(cell):
            if child.tag in {M + "f", M + "v", M + "is"}:
                cell.remove(child)
        if isinstance(value, (int, Decimal)):
            cell.set("t", "n")
            ET.SubElement(cell, M + "v").text = str(value)
        else:
            cell.set("t", "inlineStr")
            text = ET.SubElement(ET.SubElement(cell, M + "is"), M + "t")
            text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            text.text = value


def definitions(book):
    required, examples = {}, set()
    for name in book.sheets:
        if name.casefold() not in {"数据定义", "字段定义", "data definitions", "data definition", "definitions"}:
            continue
        sheet = book.sheet(name)
        key = flag = example = None
        for number in sorted(sheet.rows):
            values = sheet.labels(number)
            if key is None:
                for col, val in values.items():
                    label = val.strip(" ?？").casefold()
                    if label in {"字段名称", "field name", "attribute name", "字段名"}:
                        key = col
                    if label in {"必填", "required", "required/optional", "requirement"}:
                        flag = col
                    if label in {"示例", "example", "example value"}:
                        example = col
                if not flag:
                    key = None
                continue
            field = values.get(key, "")
            if parse_field(field) == "sku" and values.get(example):
                examples.add(values[example])
            applies = {"必填": "all", "required": "all", "mandatory": "all", "父体必填": "parent",
                       "子体必填": "child", "售卖行必填": "sale"}.get(values.get(flag, "").strip().casefold())
            if field and applies:
                required[field] = applies
    return required, examples


def records(sheet, header, fields, examples):
    entries = []
    role_values = {"parent": "parent", "父": "parent", "父体": "parent", "父商品": "parent",
                   "child": "child", "子": "child", "子体": "child", "子商品": "child",
                   "single": "single", "standalone": "single", "单品": "single", "": ""}
    for number in sorted(sheet.rows):
        sku = sheet.val(number, fields["sku"])
        if number <= header or not sku:
            continue
        parent = sheet.val(number, fields.get("parent"))
        role_text = sheet.val(number, fields.get("role")).strip().casefold()
        if number == header + 1 and (sku in examples or sku.casefold() in {"example", "sample", "示例", "样例"}
                                      or (sku == "ABC123" and (parent == sku or "ACCESSORY" in sheet.labels(number).values()))):
            continue
        require(role_text in role_values and not sku.startswith("=") and sku.strip() == sku,
                f"样板行 {number} 的父子角色或 SKU 无效：{sku}")
        entries.append({"row": number, "sku": sku, "role": role_values[role_text], "parent_sku": parent})
    require(entries, "模板缺实际商品行或完整父子组")
    by_sku = {e["sku"]: e for e in entries}
    require(len(by_sku) == len(entries), "工作簿存在重复 SKU")
    referenced = {e["parent_sku"] for e in entries if e["parent_sku"]}
    for e in entries:
        if not e["role"]:
            e["role"] = "child" if e["parent_sku"] else "parent" if e["sku"] in referenced else "single"
    for e in entries:
        if e["role"] == "child":
            require(by_sku.get(e["parent_sku"], {}).get("role") == "parent" and e["sku"] != e["parent_sku"],
                    f"子 SKU {e['sku']} 的父 SKU 无有效父行：{e['parent_sku']}")
        else:
            require(not e["parent_sku"] and (e["role"] != "parent" or e["sku"] in referenced),
                    f"SKU {e['sku']} 的父子样板组不完整")
    return entries


def template_info(book):
    preferred = [n for n in book.sheets if n.casefold() in {"模板", "模版", "template", "inventory template"}]
    candidates = []
    for name in preferred or list(book.sheets):
        if name.casefold() in {"示例", "样例", "example", "examples", "sample"}:
            continue
        sheet = book.sheet(name)
        headers = sheet.headers()
        if headers:
            candidates.append((sheet, headers))
    require(len(candidates) == 1, "工作簿必须能定位唯一的商品机器属性表头")
    sheet, (header, labels, fields) = candidates[0]
    required, examples = definitions(book)
    rows = records(sheet, header, fields, examples)
    first = next(e for e in rows if e["role"] != "child")
    return {"sheet": sheet.name, "header_row": header, "first_sku": first["sku"],
            "first_sku_cell": fields["sku"] + str(first["row"]), "rows": rows, "target_ids": [e["sku"] for e in rows],
            "image_fields": {k[5:]: {"column": c, "field": labels[c]} for k, c in fields.items() if k.startswith("image")},
            "required_fields": required}, fields, labels


def discover_template(product_dir):
    product = Path(product_dir).resolve(strict=True)
    roots = [p for p in product.iterdir() if p.is_dir() and p.name != "01_上架表" and
             re.sub(r"^\d+[_. -]*", "", p.name).casefold() in TEMPLATE_DIRS]
    files = [p for folder in roots for p in folder.rglob("*") if p.is_file() and
             not any(re.search(r"草稿|历史|归档|备份|批次结果|\d{6}第\d+批", part) for part in p.relative_to(folder).parts[:-1])
             ] if roots else list(product.glob("*"))
    candidates = [p.resolve() for p in files if p.is_file() and p.suffix.lower() in SUFFIXES and
                  p.resolve().is_relative_to(product) and not p.name.startswith(("~$", ".")) and
                  not re.search(r"草稿|对照表|processing-summary|(?:^|[-_ ])draft(?:[-_ .]|$)|\s\d{6}(?:_v\d+)?$",
                                p.stem, re.I)]
    recognized, invalid = [], []
    for path in sorted(candidates):
        try:
            ref = reference(path)
            with Book(path) as book:
                info, _, _ = template_info(book)
            require(digest(path) == ref["sha256"], f"读取商品行期间样板发生变化：{path.name}")
            recognized.append(ref | info)
        except (ValueError, BadZipFile) as exc:
            invalid.append(f"{path.name}：{exc}")
    require(len(recognized) == 1, "商品目录需能识别唯一原始上架样板：" +
            ("、".join(e["path"] for e in recognized) or "、".join(invalid) or "缺原始 XLSX/XLSM"))
    return recognized[0]


def registered(directory, ref, label, suffix=None):
    require(isinstance(ref, dict) and ref.get("path") and ref.get("sha256"), f"本批缺已登记的{label}")
    file = artifact(directory, ref["path"], suffix)
    require(digest(file) == ref["sha256"], f"已登记{label}的 SHA-256 不符：{file}")
    return file


def freeze_template(directory, discovery):
    directory = Path(directory).resolve(strict=True)
    source = Path(discovery["path"]).resolve(strict=True)
    folder = ensure_folder(directory, "上架输入快照")
    name = "原始样板-" + discovery["sha256"] + source.suffix.lower()
    path = folder / name
    if path.exists():
        require(digest(path) == discovery["sha256"], "批次原始样板快照已变化")
    else:
        archive_copy(source, discovery["sha256"], folder, name)
    return {**discovery, "snapshot_path": str(path)}


def template_file(directory, state):
    ref = state.get("template") or {}
    if ref.get("snapshot_path"):
        return registered(directory, {"path": ref["snapshot_path"], "sha256": ref["sha256"]}, "冻结样板", SUFFIXES)
    return registered(Path(state["product_dir"]).resolve(strict=True), ref, "原始样板", SUFFIXES)


def check_new_numbers(originals, rows):
    previous = None
    for row in rows:
        sku = row["sku"]
        if row["role"] == "child":
            continue
        if sku not in originals:
            prefix = re.fullmatch(r"(.*?)(\d+)", previous or "")
            require(prefix and sku == prefix[1] + str(int(prefix[2]) + 1).zfill(len(prefix[2])),
                    f"新增主 SKU {sku} 未按本批首号和已登记商品组连续分配")
        previous = sku


def validate_template_mapping(directory, state, mapping_path=None, draft_path=None):
    directory = Path(directory).resolve(strict=True)
    path = (artifact(directory, mapping_path, {".json"}) if mapping_path else
            registered(directory, state.get("mapping"), "SKU 图位映射", {".json"}))
    items = read(path).get("items")
    require(isinstance(items, list) and items, "本批目录缺 SKU 与实际图片列映射")
    source = template_file(directory, state)
    draft = artifact(directory, draft_path, SUFFIXES) if draft_path else None
    if draft is None and state.get("listing_draft"):
        draft = registered(directory, state["listing_draft"], "上架草稿", SUFFIXES)
    with Book(source) as original:
        info, fields, labels = template_info(original)
        rows = info["rows"]
        if draft:
            with Book(draft) as staged:
                require(staged.path.suffix.casefold() == source.suffix.casefold() and info["sheet"] in staged.sheets,
                        "草稿未沿用同类目的工作表及扩展名")
                sheet = staged.sheet(info["sheet"])
                require(sheet.headers() == (info["header_row"], labels, fields), "草稿未继承机器属性表头")
                rows = records(sheet, info["header_row"], fields, definitions(original)[1])
            actual = {r["sku"]: r for r in rows}
            require(all(actual.get(r["sku"]) == r for r in info["rows"]), "草稿遗失样板的有效 SKU、角色或父引用")
            check_new_numbers({r["sku"] for r in info["rows"]}, rows)
    by_sku = {r["sku"]: r for r in rows}
    positions = {r["row"]: r["sku"] for r in rows}
    mapped_rows, keys = {}, set()
    for item in items:
        sku, slot = item.get("sku"), item.get("slot")
        target = info["image_fields"].get(str(slot), {})
        coord = CELL.fullmatch(item.get("cell", ""))
        require(isinstance(sku, str) and sku.strip() and type(slot) is int and item.get("sheet") == info["sheet"]
                and coord and coord[1] == target.get("column") and (sku, slot) not in keys,
                f"冻结 SKU {sku} / 图位 {slot} 的工作表或图片列不符")
        keys.add((sku, slot))
        number = int(coord[2])
        require(number > info["header_row"] and positions.setdefault(number, sku) == sku
                and mapped_rows.setdefault(sku, number) == number, f"冻结 SKU {sku} 的目标行错位")
        if sku in by_sku:
            row = by_sku[sku]
            require(number == row["row"] and item.get("role", row["role"]) == row["role"]
                    and item.get("parent_sku", row["parent_sku"]) == row["parent_sku"], f"冻结 SKU {sku} 的行或父子关系不符")
        else:
            require(not draft and number > max(r["row"] for r in rows), f"草稿缺冻结 SKU {sku} 的实际行")
    required = {r["sku"] for r in rows if r["role"] != "parent"}
    require(required <= mapped_rows.keys() and all((sku, 1) in keys for sku in mapped_rows), "冻结映射缺售卖 SKU 或主图")
    return {"sku_count": len(mapped_rows), "images": len(keys), "draft_checked": draft is not None}


def safe_name(value):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", value).strip().rstrip(". ")
    require(value and value not in {".", ".."}, "业务文件名为空")
    return value


def delivery_dirs(directory, state):
    product = Path(state["product_dir"]).resolve(strict=True)
    delivery = Path(state["delivery_dir"]).resolve(strict=True)
    require(directory.is_relative_to(product) and delivery.parent == product and
            re.fullmatch(r"\d{6}第[1-9]\d*批", delivery.name), "本批日期目录必须直接归属本商品")
    final = (product / "01_上架表").resolve()
    require(final.parent == product, "正式上架表目录越出商品目录")
    return product, delivery, final


def inputs(directory, state, data):
    delivery_dirs(directory, state)
    template = template_file(directory, state)
    draft = registered(directory, state.get("listing_draft"), "上架草稿", SUFFIXES)
    require(draft.suffix.casefold() == template.suffix.casefold(), "草稿须沿用原始工作簿类型")
    if data.get("workbook"):
        require(artifact(directory, data["workbook"], SUFFIXES) == draft, "待发布工作簿须是本批已登记草稿")
    mapping = read(registered(directory, state.get("mapping"), "SKU 图位映射", {".json"}))
    cloud = read(registered(directory, state.get("cloud"), "云图回执", {".json"}))
    copy_doc = read(registered(directory, state.get("copy"), "文案定稿", {".json"}))
    require(cloud.get("ready_to_fill") is True and cloud.get("batch_id") == state.get("workbench_batch_id")
            and cloud.get("batch_id") and data.get("manifest_sha256", state["cloud"]["sha256"]) == state["cloud"]["sha256"],
            "云图回执与本批不符")
    require(copy_doc.get("batch_id") == state.get("batch_id") and copy_doc.get("version") == state["copy"].get("version")
            and copy_doc.get("groups"), "文案定稿版本或批次不符")
    slots, urls, products = {}, {}, {}
    for p in mapping.get("products", []):
        require(p["sku"] not in products, f"重复登记的商品：{p['sku']}")
        products[p["sku"]] = dict(p)
    for item in mapping.get("items", []):
        key = (item["sku"], item["slot"])
        require(isinstance(key[0], str) and key[0].strip() and type(key[1]) is int and key[1] > 0 and key not in slots,
                f"SKU 图位缺失或重复：{key}")
        slots[key] = item
        product_meta = products.setdefault(key[0], {})
        for field in ("keyword", "group_id", "role", "parent_sku", "template_row", "variant"):
            if field in item:
                require(product_meta.get(field, item[field]) == item[field], f"{key[0]} 的 {field} 前后不符")
                product_meta[field] = item[field]
    for item in cloud.get("results", []):
        key = (item["sku"], item["slot"])
        url = urlsplit(item.get("url") or "")
        require(type(key[1]) is int and key not in urls and url.scheme == "https" and url.hostname and
                url.username is None and url.password is None, f"云图回执的 SKU、图位或 HTTPS 链接无效：{key}")
        urls[key] = item["url"]
    require(slots and slots.keys() == urls.keys() and state["cloud"].get("images", len(urls)) == len(urls)
            and data.get("applied_count", len(urls)) == len(urls), "云图回执与冻结 SKU＋图位没有逐项配对")
    return template, draft, mapping, slots, urls, products, copy_doc


def boundaries(ref):
    refs = ref.replace("$", "").upper().split(":")
    left, right = CELL.fullmatch(refs[0]), CELL.fullmatch(refs[-1])
    require(left and right, f"无法读取数据验证区域：{ref}")
    return col_number(left[1]), int(left[2]), col_number(right[1]), int(right[2])


class Dropdowns:
    def __init__(self, sheet):
        self.sheet = sheet
        self.rules = defaultdict(list)
        self.cache = {}
        for rule in sheet.root.iter():
            if not rule.tag.endswith("}dataValidation") or rule.get("type") != "list":
                continue
            refs = rule.get("sqref") or next((n.text for n in rule.iter() if n.tag.endswith("}sqref")), "")
            formula = next((n.text for n in rule.iter() if n.tag.endswith(("}formula1", "}f")) and n.text), "")
            for ref in refs.split():
                a, r, b, end = boundaries(ref)
                for index in range(a, b + 1):
                    self.rules[col_letter(index)].append((r, end, formula))

    def allowed(self, number, col):
        choices = None
        for first, end, formula in self.rules.get(col, []):
            if first <= number <= end:
                options = self.resolve(formula, number)
                choices = options if choices is None else choices.intersection(options)
        return choices

    def resolve(self, formula, number):
        formula = formula.strip().removeprefix("=")
        # Amazon's actual INDIRECT list derives the named range from this row's product type.
        derived = re.fullmatch(r'INDIRECT\(IF\(ISNUMBER\(VALUE\(LEFT\((\$?[A-Z]+)\$?\d+,1\)\)\),"_",""\)'
                               r'&SUBSTITUTE\(SUBSTITUTE\(\1\$?\d+,"-","_"\)," ",""\)&"([^"]+)"\)', formula, re.I)
        if derived:
            pt = self.sheet.val(number, derived[1].strip("$"))
            formula = ("_" if pt[:1].isdecimal() else "") + pt.replace("-", "_").replace(" ", "") + derived[2]
        if formula in self.cache:
            return self.cache[formula]
        book = self.sheet.book
        index = book.sheet_indices[self.sheet.name]
        seen = set()
        value = formula
        while value.casefold() not in seen:
            seen.add(value.casefold())
            name = book.names.get((index, value.casefold()), book.names.get((None, value.casefold())))
            if name is None:
                break
            value = name.strip().removeprefix("=")
        if re.fullmatch(r'"[^"]*"', value):
            result = set(value[1:-1].split(","))
        else:
            ref = re.fullmatch(r"(?:'((?:[^']|'')+)'|([^'!]+))!(\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?)", value, re.I)
            require(ref, f"当前行数据验证无法解析真实选项：{self.sheet.name} 第 {number} 行 {formula}")
            source = book.sheet((ref[1] or ref[2]).replace("''", "'"))
            a, r, b, e = boundaries(ref[3])
            require(a == b or r == e, "下拉源不是单行或单列")
            result = {source.val(i, c) for i in source.rows if r <= i <= e for c in source.cells[i]
                      if a <= col_number(c) <= b and source.val(i, c)}
            require(all(not v.startswith("=") for v in result), "下拉源包含未解析的公式值")
        require(result, f"当前行对应的下拉选项为空：{formula}")
        self.cache[formula] = result
        return result


# Amazon's inventory files encode row-specific requiredness in named formulas and ordered
# conditional-formatting rules. Read their applicability and skip precedence, not their colors.
CONDITION_TOKEN = re.compile(r'\s*("(?:[^"]|"")*"|(?:\'[^\']*(?:\'\'[^\']*)*\'!)?[^(),=<>\s]+|<>|<=|>=|[(),=<>])')


@lru_cache(maxsize=6000)
def condition_expression(expression):
    tokens = CONDITION_TOKEN.findall(expression.strip().removeprefix("="))
    pos = 0
    def take(wanted=None):
        nonlocal pos
        require(pos < len(tokens) and (wanted is None or tokens[pos] == wanted), f"无法读取类目必填规则：{expression}")
        token = tokens[pos]
        pos += 1
        return token
    def parse_atom():
        token = take()
        if token == "(":
            value = parse_comparison()
            take(")")
            return value
        if pos < len(tokens) and tokens[pos] == "(":
            take("(")
            args = []
            while pos < len(tokens) and tokens[pos] != ")":
                args.append(parse_comparison())
                if pos == len(tokens) or tokens[pos] != ",":
                    break
                take(",")
            take(")")
            return token.upper(), tuple(args)
        return token
    def parse_comparison():
        val = parse_atom()
        if pos < len(tokens) and tokens[pos] in {"=", "<>", ">", "<", ">=", "<="}:
            op = take()
            return op, (val, parse_atom())
        return val
    result = parse_comparison()
    require(pos == len(tokens), f"类目条件必填公式无法完整解析：{expression}")
    return result


class NativeRequirements:
    def __init__(self, sheet, dropdowns):
        self.sheet, self.dropdowns = sheet, dropdowns
        self.rules = defaultdict(list)
        self.scope = sheet.book.sheet_indices[sheet.name]
        for group in sheet.root.findall(M + "conditionalFormatting"):
            checks = []
            for rule in group.findall(M + "cfRule"):
                formula = rule.findtext(M + "formula", "")
                checks.append((int(rule.get("priority", 0)), formula, "reqptlist" in formula.casefold(),
                               rule.get("stopIfTrue") in {"1", "true"}))
            if not any(r[2] for r in checks):
                continue
            for ref in group.get("sqref", "").split():
                a, start, b, end = boundaries(ref)
                for i in range(a, b + 1):
                    self.rules[col_letter(i)].append((start, end, sorted(checks)))

    def missing(self, number):
        cache = {}
        def value(expr, base, seen=frozenset()):
            if isinstance(expr, tuple):
                op, args = expr
                if op == "IF":
                    return value(args[1] if value(args[0], base, seen) else args[2], base, seen)
                if op == "COUNTIF":
                    options = self.dropdowns.resolve(args[0], number)
                    needle = str(value(args[1], base, seen)).casefold()
                    return sum(v.casefold() == needle for v in options)
                values = (value(arg, base, seen) for arg in args)
                if op == "AND":
                    return all(values)
                if op == "OR":
                    return any(values)
                if op == "NOT":
                    return not next(values)
                if op == "LEN":
                    return len(str(next(values)))
                require(op in {"=", "<>", ">", "<", ">=", "<="}, f"需解析实际类目条件函数：{op}")
                a, b = values
                if isinstance(a, str) or isinstance(b, str):
                    a, b = str(a).casefold(), str(b).casefold()
                return {"=": a == b, "<>": a != b, ">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[op]
            if expr.startswith('"') and expr.endswith('"'):
                return expr[1:-1].replace('""', '"')
            if expr.isdecimal():
                return int(expr)
            if expr.upper() in {"TRUE", "FALSE"}:
                return expr.upper() == "TRUE"
            coord = re.fullmatch(r"(?:(.+)!)?\$?([A-Z]{1,3})(\$?)(\d+)", expr)
            if coord:
                name = (coord[1] or self.sheet.name).strip("'").replace("''", "'")
                n = int(coord[4]) if coord[3] else number + int(coord[4]) - base
                return self.sheet.book.sheet(name).val(n, coord[2], False)
            key = expr.casefold()
            if key not in cache:
                names = self.sheet.book.names
                named = names.get((self.scope, key), names.get((None, key)))
                require(named and key not in seen, f"类目必填引用缺失或循环：{expr}")
                cache[key] = value(condition_expression(named), 1, seen | {key})
            return cache[key]
        outcome = {}
        for col, groups in self.rules.items():
            if self.sheet.val(number, col, False):
                continue
            for start, end, rules in groups:
                if not start <= number <= end:
                    continue
                outcome[col] = False
                for _, formula, required, stop in rules:
                    if value(condition_expression(formula), start):
                        outcome[col] |= required
                        if stop:
                            break
        return outcome


UNIT_FACTORS = {
    "inch": ("in", Decimal(1)), "inches": ("in", Decimal(1)), "in": ("in", Decimal(1)), "英寸": ("in", Decimal(1)),
    "centimeter": ("in", Decimal("2.54")), "centimeters": ("in", Decimal("2.54")), "cm": ("in", Decimal("2.54")),
    "millimeter": ("in", Decimal("25.4")), "millimeters": ("in", Decimal("25.4")), "mm": ("in", Decimal("25.4")),
    "meter": ("in", Decimal("0.0254")), "meters": ("in", Decimal("0.0254")), "m": ("in", Decimal("0.0254")),
    "pound": ("lb", Decimal(1)), "pounds": ("lb", Decimal(1)), "lb": ("lb", Decimal(1)), "lbs": ("lb", Decimal(1)),
    "磅": ("lb", Decimal(1)), "ounces": ("lb", Decimal(16)), "ounce": ("lb", Decimal(16)), "oz": ("lb", Decimal(16)),
    "grams": ("lb", Decimal("453.59237")), "gram": ("lb", Decimal("453.59237")), "g": ("lb", Decimal("453.59237")),
    "kilograms": ("lb", Decimal("0.45359237")), "kilogram": ("lb", Decimal("0.45359237")), "kg": ("lb", Decimal("0.45359237")),
}


def shipping_updates(sheet, number, fields, dropdowns):
    values = {}
    for dim in ("length", "width", "height", "weight"):
        col = fields.get(dim)
        if not col:
            continue
        current = sheet.val(number, col)
        unit_col = fields.get(dim + "_unit")
        unit = sheet.val(number, unit_col)
        category = "lb" if dim == "weight" else "in"
        default = Decimal("0.1") if dim == "weight" else Decimal("0.01")
        info = UNIT_FACTORS.get(unit.strip().casefold())
        force_unit = dim == "length" and info != (category, Decimal(1))
        if unit_col and (not unit or force_unit):
            allowed = dropdowns.allowed(number, unit_col)
            default_unit = "Pounds" if dim == "weight" else "Inches"
            if allowed is not None:
                exact = sorted(v for v in allowed if UNIT_FACTORS.get(v.casefold()) == (category, Decimal(1)))
                require(exact, f"{unit_col}{number} 的真实下拉没有{default_unit}选项")
                default_unit = default_unit if default_unit in exact else exact[0]
            values[unit_col] = default_unit
            info = (category, Decimal(1))
        if dim == "length":
            values[col] = default
        elif current == "":
            require(not unit or (info and info[0] == category), f"{unit_col}{number} 缺可核实的单位换算")
            values[col] = default * (info[1] if info else 1)
    return values


def copy_values(groups, meta, original, draft, fields, row):
    if not any(k in {"title", "description"} or k.startswith("bullet") for k in fields):
        return {}
    ident = meta.get("group_id")
    if not ident and len(groups) == 1:
        ident = next(iter(groups))
    if not ident and meta.get("variant") in groups:
        ident = meta["variant"]
    group = groups.get(ident)
    require(group, f"SKU {row['sku']} 缺唯一的定稿文案组")
    bullets = group.get("bullets")
    require(isinstance(bullets, list) and len(bullets) == 5 and all(isinstance(b, str) and b.strip() for b in bullets)
            and isinstance(group.get("description"), str) and group["description"].strip()
            and isinstance(group.get("title_template"), str) and group["title_template"].strip(), "定稿文案缺标题、五点或描述")
    result = {"description": group["description"], **{f"bullet{i}": v for i, v in enumerate(bullets, 1)}}
    title = group["title_template"]
    for token in ("{关键词}", "{keyword}"):
        if token not in title:
            continue
        keyword = meta.get("keyword")
        if not keyword and fields.get("title"):
            before, after = title.split(token, 1)
            draft_title = draft.val(row["row"], fields["title"])
            if draft_title.startswith(before) and draft_title.endswith(after):
                keyword = draft_title[len(before):len(draft_title)-len(after)]
        if not keyword and original:
            # A literal existing title is protected, including a manually completed parent title.
            title = original
            break
        require(isinstance(keyword, str) and keyword.strip() and token not in keyword,
                f"SKU {row['sku']} 缺该印花的已冻结命名关键词")
        title = title.replace(token, keyword)
    result["title"] = title
    return {fields[k]: v for k, v in result.items() if k in fields}


def template_row(row, originals, child_positions, meta):
    original = next((e for e in originals if e["sku"] == row["sku"]), None)
    if original:
        require(row == original, f"样板商品行、角色或父 SKU 发生变化：{row['sku']}")
        return original
    candidates = [e for e in originals if e["role"] == row["role"]]
    if "template_row" in meta:
        candidates = [e for e in candidates if e["row"] == meta["template_row"]]
    elif row["role"] == "child":
        first_parent = next(e["sku"] for e in originals if e["role"] == "parent")
        prototype = [e for e in candidates if e["parent_sku"] == first_parent]
        index, count = child_positions[row["sku"]]
        require(count == len(prototype), f"SKU {row['parent_sku']} 子体数量与成组样板不符")
        candidates = [prototype[index]]
    require(candidates, f"SKU {row['sku']} 缺同角色的样板行")
    return candidates[0]


FORMULA_PART = re.compile(
    r'"(?:[^"]|"")*"|\'(?:[^\']|\'\')*\'|\[[^\]]*\]|'
    r'(?<![\w.])(?P<row_range>\$?\d+:\$?\d+)(?![\w.])|'
    r'(?<![\w.])(?P<col>\$?[A-Za-z]{1,3})(?P<row>\$?\d+)(?![\w.!\[(])')


def translated_formula(formula, offset):
    """The destination column stays fixed when cloning a role row. Shift only relative A1 rows."""
    def move(row):
        if row.startswith("$"):
            return row
        number = int(row) + offset
        require(1 <= number <= 1048576, "样板相对公式的目标行超出 Excel 范围")
        return str(number)
    def part(token):
        if token["row_range"]:
            return ":".join(move(r) for r in token["row_range"].split(":"))
        if token["col"] and col_number(token["col"].strip("$").upper()) <= 16384:
            return token["col"] + move(token["row"])
        return token[0]
    return FORMULA_PART.sub(part, formula)


def clone_role_row(sheet, prototype, number, draft):
    previous = sheet.rows.get(number)
    require(previous is None or not sheet.labels(number), f"新增商品行 {number} 与样板已有内容冲突")
    if previous is not None:
        sheet.data.remove(previous)
    new = copy.deepcopy(sheet.rows[prototype])
    new.set("r", str(number))
    for cell in new.findall(M + "c"):
        origin, col = cell.get("r"), column(cell)
        address = col + str(number)
        cell.set("r", address)
        formula = cell.find(M + "f")
        if formula is not None:
            require(formula.text and formula.get("t", "normal") == "normal", f"样板共享或数组公式 {origin} 需先核实适用范围")
            formula.text = translated_formula(formula.text, number - prototype)
            draft_cell = draft.cells[number].get(col)
            require(draft.book.value(draft_cell) == "=" + formula.text, f"{address} 未继承正确的相对公式")
            cached = cell.find(M + "v")
            if cached is not None:
                cached.text = draft.book.value(draft_cell, formula=False)
    if not len(sheet.data) or int(sheet.data[-1].get("r")) < number:
        sheet.data.append(new)
    else:
        index = next(i for i, r in enumerate(sheet.data) if int(r.get("r")) > number)
        sheet.data.insert(index, new)
    sheet.rows[number] = new
    sheet.cells[number] = {column(c): c for c in new.findall(M + "c")}


def rule_columns(info, labels, mapping, record):
    required = set()
    for col, name in labels.items():
        scope = info["required_fields"].get(name)
        if scope is None:
            continue
        if record["role"] == "parent" and (parse_field(name) in {"length", "length_unit", "height", "height_unit", "width",
                                                                  "width_unit", "weight", "weight_unit"} or
                                           name.startswith(("amzn1.volt.ca.product_id", "purchasable_offer", "fulfillment_availability"))):
            continue
        if scope in {"all", record["role"]} or (scope == "sale" and record["role"] != "parent"):
            required.add(col)
    for item in mapping.get("required_cells", []):
        require(isinstance(item, dict) and item.get("sheet") == info["sheet"] and CELL.fullmatch(item.get("cell", "")),
                "冻结映射的补充必填单元格无效")
        coord = CELL.fullmatch(item["cell"])
        if int(coord[2]) == record["row"]:
            required.add(coord[1])
    return required


def build_sheet(source, draft, mapping, slots, urls, products, copy_doc):
    info, fields, labels = template_info(source)
    sheet = source.sheet(info["sheet"])
    require(info["sheet"] in draft.sheets, "草稿缺原始机器属性工作表")
    staged = draft.sheet(info["sheet"])
    require(staged.headers() == (info["header_row"], labels, fields), "草稿机器属性字段或列顺序与原始样板不一致")
    _, examples = definitions(source)
    rows = records(staged, info["header_row"], fields, examples)
    originals = {e["sku"]: e for e in info["rows"]}
    check_new_numbers(originals, rows)
    children = defaultdict(list)
    for rec in rows:
        if rec["role"] == "child":
            children[rec["parent_sku"]].append(rec["sku"])
    child_positions = {sku: (i, len(group)) for group in children.values() for i, sku in enumerate(group)}
    ids = {e["sku"] for e in rows}
    mapped = {sku for sku, _ in slots}
    require(originals.keys() <= ids and mapped <= ids and
            {e["sku"] for e in rows if e["role"] != "parent"} <= mapped, "草稿商品行与冻结 SKU、父子组或图位不一致")
    require(all((sku, 1) in slots for sku in mapped), "有 SKU 缺冻结的主图图位 1")
    groups = {g["group_id"]: g for g in copy_doc["groups"]}
    require(len(groups) == len(copy_doc["groups"]), "文案组 ID 重复")
    dropdowns = Dropdowns(sheet)
    native_required = NativeRequirements(sheet, dropdowns)
    row_slots = defaultdict(dict)
    for (sku, slot), item in slots.items():
        col = fields.get(f"image{slot}")
        require(col, f"模板缺 SKU {sku} 图位 {slot} 的机器属性")
        row_slots[sku][col] = (slot, item)
    copy_cols = {v for k, v in fields.items() if k in {"title", "description"} or k.startswith("bullet")}
    image_cols = {v for k, v in fields.items() if k.startswith("image")}
    inherited_copy, row_hashes, required_count, dropdown_count, sale_count = [], {}, 0, 0, 0
    business_values, required_cells, missing_required = {}, [], []
    row_numbers = {r["row"] for r in rows}
    human_labels = sheet.labels(info["header_row"] - 1)
    explicitly_required = set()
    for item in mapping.get("required_cells", []):
        addr = CELL.fullmatch(item.get("cell", "")) if isinstance(item, dict) else None
        require(addr and item.get("sheet") == sheet.name and addr[1] in labels and int(addr[2]) in row_numbers,
                "冻结映射的补充必填位置未命中本批实际商品行和机器字段")
        explicitly_required.add((int(addr[2]), addr[1]))
    # Prototypes must stay pristine as originals receive this batch's copy, URLs and packaging.
    originals_by_row = {e["row"]: copy.deepcopy(sheet.rows[e["row"]]) for e in info["rows"]}
    for rec in rows:
        sku, n, role = rec["sku"], rec["row"], rec["role"]
        meta = dict(products.get(sku, {}))
        if role == "parent":
            for field in ("keyword", "group_id", "variant"):
                values = {products.get(child, {}).get(field) for child in children[sku]}
                if len(values) == 1 and None not in values:
                    meta.setdefault(field, next(iter(values)))
        require(meta.get("role", role) == role and meta.get("parent_sku", rec["parent_sku"]) == rec["parent_sku"],
                f"冻结映射与实际父子角色不符：{sku}")
        proto = template_row(rec, info["rows"], child_positions, meta)
        added = sku not in originals
        p = proto["row"]
        if added:
            current = sheet.rows[p]
            sheet.rows[p] = originals_by_row[p]
            try:
                clone_role_row(sheet, p, n, staged)
            finally:
                sheet.rows[p] = current
        variable = {fields["sku"], fields.get("parent")} | copy_cols | image_cols if added else set()
        forced = {fields.get("length"), fields.get("length_unit")} if role != "parent" else set()
        touched = set()
        for cell in originals_by_row[p].findall(M + "c"):
            col, value = column(cell), source.value(cell)
            if value and col not in variable | forced and not (added and cell.find(M + "f") is not None):
                business_values[n, col] = value
        for col in set(staged.cells[n]) | set(sheet.cells[n]):
            workbook_value = staged.val(n, col)
            original_value = sheet.val(n, col)
            if col in forced:
                continue
            if col in variable:
                if col in copy_cols or col in image_cols:
                    if original_value:
                        sheet.put(n, col, "")
                else:
                    sheet.put(n, col, workbook_value)
                    touched.add(col)
                continue
            if original_value:
                same_number = numeric(sheet, n, col)
                require(workbook_value == original_value or (same_number is not None and same_number == numeric(staged, n, col)),
                        f"{col}{n} 的样板继承值或公式被更改")
            elif workbook_value and col not in image_cols | copy_cols:
                raw = staged.cells[n][col]
                require(raw.find(M + "f") is None and raw.get("t") not in {"e", "b"}, f"{col}{n} 补填值需可核实")
                value = numeric(staged, n, col) if raw.get("t", "n") == "n" else workbook_value
                require(value is not None, f"{col}{n} 数值无效")
                sheet.put(n, col, value)
                touched.add(col)
        literal_title = sheet.val(n, fields.get("title"))
        for col, value in copy_values(groups, meta, literal_title, staged, fields, rec).items():
            inherited = sheet.val(n, col)
            business_values[n, col] = inherited or value
            if not inherited:
                sheet.put(n, col, value)
                touched.add(col)
            elif inherited != value:
                inherited_copy.append(col + str(n))
        for col, (slot, item) in row_slots[sku].items():
            coord = col + str(n)
            require(item.get("sheet", sheet.name) == sheet.name and item.get("cell", coord) == coord,
                    f"冻结图位与工作簿内实际 SKU 行和图片列不符：{sku} / {slot} → {coord}")
            value = urls[(sku, slot)]
            require(sheet.val(n, col) in {"", value}, f"{coord} 已有不同的源模板图片链接，无法核实本批交付")
            sheet.put(n, col, value)
            touched.add(col)
        if role != "parent":
            sale_count += 1
            for col, value in shipping_updates(sheet, n, fields, dropdowns).items():
                business_values[n, col] = str(value)
                if isinstance(value, Decimal) or sheet.val(n, col) != value:
                    sheet.put(n, col, value)
                    touched.add(col)
        for col in touched:
            allowed = dropdowns.allowed(n, col)
            if allowed is not None:
                require(sheet.val(n, col) in allowed, f"{col}{n} 新填值没有命中真实下拉选项")
                dropdown_count += 1
            if added and dropdowns.allowed(p, col) is not None:
                require(allowed is not None, f"{col}{n} 已超出原生数据验证范围，请扩展实际模板规则")
        required = rule_columns(info, labels, mapping, rec)
        conditions = native_required.missing(n)
        required.update(col for col, missing in conditions.items() if missing)
        # The definitions sheet states category-wide requirements. Native row rules specify
        # when parentage, record action or another actual row value exempts that field.
        exemptions = {col for col, missing in conditions.items() if not missing and (n, col) not in explicitly_required and
                      info["required_fields"].get(labels.get(col)) == "all"}
        for col in required - exemptions:
            cell = sheet.cells[n].get(col)
            if cell is not None and (cell.get("t") == "e" or
                    (cell.find(M + "f") is not None and not sheet.val(n, col, False).strip())):
                raise ValueError(f"须修复或重算必填单元格公式：{sheet.name}!{col}{n}（{sku}）")
            if not sheet.val(n, col, False).strip():
                missing_required.append({"sku": sku, "role": role, "sheet": sheet.name, "row": n,
                                         "cell": col + str(n), "field": labels[col],
                                         "label": human_labels.get(col, labels[col])})
            required_count += 1
            required_cells.append((n, col))
        row_hashes[n] = hashlib.sha256(ET.tostring(sheet.rows[n])).digest()
    if missing_required:
        raise MissingRequired(sorted(missing_required, key=lambda i: (i["row"], col_number(CELL.fullmatch(i["cell"])[1]))))
    primary = [e["sku"] for e in rows if e["role"] != "child"]
    receipt = {"sku_count": len(rows), "sale_rows": sale_count, "length_rows": sale_count if "length" in fields else 0,
               "required_checked": required_count, "dropdowns_checked": dropdown_count, "inherited_copy_cells": inherited_copy,
               "sku_range": [primary[0], primary[-1]], "sheet": sheet.name, "reopened": True}
    expected = {"row_hashes": row_hashes, "rows": rows, "urls": urls, "business_values": business_values,
                "required": required_cells}
    return sheet, expected, receipt


DATA_TAG = re.compile(rb"<((?:[A-Za-z_][\w.-]*:)?sheetData)\b[^>]*>")
DIMENSION = re.compile(rb'(<(?:[A-Za-z_][\w.-]*:)?dimension\b[^>]*?\bref=["\'])([^"\']+)(["\'])')


def sheet_slices(xml):
    start = DATA_TAG.search(xml)
    require(start, "原始工作表缺 sheetData")
    closing = b"</" + start[1] + b">"
    end = xml.find(closing, start.end())
    require(end >= 0, "原始工作表数据区不完整")
    return xml[:start.start()], xml[end + len(closing):]


def write_book(source, sheet, path):
    before, after = sheet_slices(source.zip.read(sheet.part))
    def dimension(match):
        first, _, last = match[2].decode().partition(":")
        end = CELL.fullmatch(last or first)
        if not end or max(sheet.rows) <= int(end[2]):
            return match[0]
        return match[1] + f"{first}:{end[1]}{max(sheet.rows)}".encode() + match[3]
    # Keep namespace declarations and everything outside sheetData (including x14 and mc:Ignorable)
    # verbatim. Excel files can refer to prefix names in attribute values that ElementTree cannot infer.
    body = DIMENSION.sub(dimension, before, count=1) + ET.tostring(sheet.data, encoding="utf-8") + after
    with ZipFile(path, "w", allowZip64=True) as output:
        output.comment = source.zip.comment
        for entry in source.zip.infolist():
            with output.open(copy.copy(entry), "w") as dest:
                if entry.filename == sheet.part:
                    dest.write(body)
                else:
                    with source.zip.open(entry) as original:
                        shutil.copyfileobj(original, dest)


def check_reopened(source, path, original_sheet, expected):
    with Book(path) as saved:
        require(saved.zip.testzip() is None and saved.sheets == source.sheets and
                saved.zip.namelist() == source.zip.namelist(), "正式工作簿损坏或遗失原生部件")
        for entry in source.zip.namelist():
            if entry != original_sheet.part:
                require(saved.zip.read(entry) == source.zip.read(entry), f"模板原生部件发生变化：{entry}")
        sheet = saved.sheet(original_sheet.name)
        before, after = sheet_slices(source.zip.read(sheet.part))
        current_before, current_after = sheet_slices(saved.zip.read(sheet.part))
        require(DIMENSION.sub(b"", before) == DIMENSION.sub(b"", current_before) and after == current_after,
                "工作表名称、验证规则或原生元数据发生变化")
        require(sheet.rows.keys() == original_sheet.rows.keys(), "正式工作簿行数与已核实的商品行不符")
        row_hashes = expected["row_hashes"]
        for number, row_hash in row_hashes.items():
            require(hashlib.sha256(ET.tostring(sheet.rows[number])).digest() == row_hash,
                    f"正式表第 {number} 行的单元格、格式或公式重开验证失败")
        for number in original_sheet.rows.keys() - row_hashes.keys():
            require(ET.tostring(sheet.rows[number]) == ET.tostring(original_sheet.rows[number]),
                    f"原样板的说明、示例或非本批行被更改：{number}")
        # Resolve the real SKU rows and machine headers again from the published ZIP. Compare
        # to the source receipts, not merely the values produced by the writer above.
        info, fields, labels = template_info(saved)
        require(info["rows"] == expected["rows"], "重开后真实 SKU、行号或父子引用不符")
        by_sku = {record["sku"]: record for record in info["rows"]}
        for (sku, slot), url in expected["urls"].items():
            col = fields.get(f"image{slot}")
            number = by_sku[sku]["row"]
            require(col and sheet.val(number, col) == url, f"重开后云图与原回执不符：{sku} / {slot}")
        for (number, col), value in expected["business_values"].items():
            require(sheet.val(number, col) == value, f"重开后 {col}{number} 与原样板或定稿文案不符")
        for number, col in expected["required"]:
            require(sheet.val(number, col, False).strip(), f"重开后明确必填 {col}{number} 为空")
        if "length" in fields:
            length = fields["length"]
            for row in by_sku.values():
                if row["role"] == "parent":
                    continue
                n = row["row"]
                require(numeric(sheet, n, length) == Decimal("0.01"), f"售卖行 {length}{n} 的实际包装长度必须为数值 0.01")
                if fields.get("length_unit"):
                    unit = sheet.val(n, fields["length_unit"]).strip().casefold()
                    require(UNIT_FACTORS.get(unit) == ("in", Decimal(1)), f"{row['sku']} 的实际包装长度单位须为英寸")
                else:
                    unit_text = labels[length] + " " + sheet.val(info["header_row"] - 1, length)
                    require(re.search(r"inch|英寸|\(in\)", unit_text, re.I), "包装长度缺英寸单位列或明确的固定单位")


def input_hashes(state):
    return {name: state[name]["sha256"] for name in ("template", "listing_draft", "mapping", "copy", "cloud")}


def file_prefix(skus):
    first, last = skus
    a, b = re.fullmatch(r"(.*?)(\d+)", first), re.fullmatch(r"(.*?)(\d+)", last)
    return safe_name(first + "-" + (b[2] if a and b and a[1] == b[1] else last))


def install_new(staged, target):
    # Both names reside on the destination volume. Never replace a workbook belonging to another batch.
    if os.name == "nt":
        os.rename(staged, target)
    else:
        os.link(staged, target)


def atomic_json(path, value):
    from production import save
    save(path, value)


def ensure_folder(parent, name):
    dest = (parent / name).resolve()
    require(dest.parent == parent, f"交付目录越界：{name}")
    dest.mkdir(exist_ok=True)
    return dest


def claim_destination(directory, product, target, previous):
    from production import exclusive
    control = ensure_folder(product, "批次结果")
    registry = control / ".htc-listing-owners.json"
    owner = os.path.normcase(str(directory))
    key = target.name.casefold()
    with exclusive(control / ".htc-listing-owners.lock"):
        claims = read(registry) if registry.is_file() else {}
        require(claims.get(key, owner) == owner, f"正式文件名已属于另一批次：{target.name}")
        if key not in claims:
            require(not target.exists() or (previous.get("path") == str(target) and
                    digest(target) in {previous.get("sha256"), previous.get("prior_sha256")}),
                    f"正式表位置已有未经本批登记的其他文件：{target}")
            claims[key] = owner
            atomic_json(registry, claims)


def archive_copy(file, checksum, folder, name=None):
    name = safe_name(name or file.name)
    dest = (folder / name).resolve()
    require(dest.parent == folder and file.is_file() and digest(file) == checksum, f"交付文件位置或哈希不符：{file}")
    if dest.exists() and digest(dest) != checksum:
        dest = (folder / f"{dest.stem}-{checksum[:12]}{dest.suffix}").resolve()
        require(dest.parent == folder, "交付文件越出所属目录")
    if not dest.exists():
        fd, temporary = tempfile.mkstemp(prefix=".htc-copy-", dir=folder)
        os.close(fd)
        temp = Path(temporary)
        try:
            shutil.copyfile(file, temp)
            require(digest(temp) == checksum, f"复制期间文件发生变化：{file}")
            try:
                install_new(temp, dest)
            except FileExistsError:
                pass
        finally:
            temp.unlink(missing_ok=True)
    require(digest(dest) == checksum, f"交付目录中已有不同文件：{dest}")
    return reference(dest)


def publish_inventory(path, content, checksum, prior):
    if prior != checksum:
        fd, filename = tempfile.mkstemp(prefix=".htc-inventory-", dir=path.parent)
        staged = Path(filename)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content)
            if prior:
                require(digest(path) == prior, "库存补充表在发布前被更改")
                os.replace(staged, path)
            else:
                install_new(staged, path)
        finally:
            staged.unlink(missing_ok=True)
    require(digest(path) == checksum, "库存补充表落盘哈希与验收内容不符")


def validate_and_publish(directory, state, data):
    directory = Path(directory).resolve(strict=True)
    product, delivery, final = delivery_dirs(directory, state)
    previous = read(directory / JOURNAL) if (directory / JOURNAL).exists() else {}
    require(not previous or previous.get("batch_id") == state["batch_id"], "正式表发布记录属于另一批次")
    template, draft, mapping, slots, urls, products, copy_doc = inputs(directory, state, data)
    hashes = input_hashes(state)
    final.mkdir(exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".htc-publish-", suffix=template.suffix.lower(), dir=final)
    os.close(fd)
    temp = Path(temporary)
    try:
        with Book(template) as source, Book(draft) as staged:
            sheet, expected, validation = build_sheet(source, staged, mapping, slots, urls, products, copy_doc)
            write_book(source, sheet, temp)
            check_reopened(source, temp, sheet, expected)
        stamp = previous.get("date") or date.today().strftime("%y%m%d")
        name = f"{file_prefix(validation['sku_range'])} {safe_name(state['product'])} {stamp}{template.suffix.lower()}"
        target = (final / name).resolve()
        require(target.parent == final, "正式工作簿位置越界")
        checksum = digest(temp)
        inventory_path = (final / f"{Path(name).stem} 库存补充表.csv").resolve()
        require(inventory_path.parent == final, "库存补充表位置越界")
        sale_skus = [row["sku"] for row in expected["rows"] if row["role"] != "parent"]
        inventory_text = io.StringIO(newline="")
        writer = csv.writer(inventory_text)
        writer.writerow(INVENTORY_HEADER)
        writer.writerows(("Default", sku, 5, "GOOD", "", "") for sku in sale_skus)
        inventory_bytes = inventory_text.getvalue().encode("utf-8")
        inventory_hash = hashlib.sha256(inventory_bytes).hexdigest()
        inventory = {"path": str(inventory_path), "sha256": inventory_hash, "sku_count": len(sale_skus)}
        receipt = {"batch_id": state["batch_id"], "path": str(target), "sha256": checksum, "date": stamp,
                   "input_sha256": hashes, "applied_count": len(urls), "validation": validation, "inventory": inventory}
        if previous:
            require(previous.get("path") == str(target), "修订版 SKU 范围或商品名与本批正式表不符")
        for ref in hashes:
            path = template if ref == "template" else Path(state[ref]["path"])
            require(digest(path) == hashes[ref], f"成表期间 {ref} 输入发生变化，请用新版本重试")
        pending = previous.get("status") == "publishing"
        previous_inventory = previous.get("inventory", {})
        if pending:
            require(previous.get("sha256") == checksum and previous.get("input_sha256") == hashes,
                    "本批已有发布中的工作簿，须先按原输入恢复")
            require(not previous_inventory or all(previous_inventory.get(k) == v for k, v in inventory.items()),
                    "本批已有发布中的库存补充表，须先按原输入恢复")
        claim_destination(directory, product, target, previous)
        claim_destination(directory, product, inventory_path, previous_inventory)
        prior_inventory = digest(inventory_path) if inventory_path.exists() else None
        if prior_inventory:
            require(prior_inventory in {previous_inventory.get("sha256"), previous_inventory.get("prior_sha256")},
                    "库存补充表位置已有其他批次或外部改动的文件")
        prior = digest(target) if target.exists() else None
        if prior:
            owned = {previous.get("sha256"), previous.get("prior_sha256")} if previous else set()
            require(prior in owned, f"正式表位置已有其他批次或外部改动的文件：{target}")
            if prior != checksum:
                require(prior == (previous.get("prior_sha256") if pending else previous.get("sha256")),
                        "交付工作簿已被外部改写")
                archive_copy(target, prior, ensure_folder(delivery, FOLDERS[-1]), f"旧版-{target.name}")
        elif previous and not pending:
            require(previous["sha256"] == checksum, "旧版正式表已丢失，无法完成修订归档")
        if prior_inventory and prior_inventory != inventory_hash:
            archive_copy(inventory_path, prior_inventory, ensure_folder(delivery, FOLDERS[-1]), f"旧版-{inventory_path.name}")
        atomic_json(directory / JOURNAL, receipt | {"status": "publishing", "prior_sha256": prior,
                    "inventory": inventory | {"prior_sha256": prior_inventory}})
        if prior != checksum:
            if prior:
                require(digest(target) == prior, "正式表在发布前被更改")
                os.replace(temp, target)
            else:
                install_new(temp, target)
        require(digest(target) == checksum, "正式表落盘哈希与验收文件不符")
        with Book(template) as source:
            check_reopened(source, target, sheet, expected)
        publish_inventory(inventory_path, inventory_bytes, inventory_hash, prior_inventory)
        atomic_json(directory / JOURNAL, receipt | {"status": "published"})
        return receipt
    finally:
        temp.unlink(missing_ok=True)


def check_publication_receipt(directory, state):
    directory = Path(directory).resolve(strict=True)
    _, _, final = delivery_dirs(directory, state)
    receipt = state.get("listing_final", {})
    require((directory / JOURNAL).is_file(), "本批缺经过重开验证的正式发布记录")
    log = read(directory / JOURNAL)
    require(log.get("status") == "published" and log.get("batch_id") == state.get("batch_id") and
            all(log.get(key) == receipt.get(key) for key in
                ("path", "sha256", "input_sha256", "applied_count", "validation", "inventory")) and
            log["input_sha256"] == input_hashes(state), "正式表、当前输入和本批发布回执不一致")
    path = Path(log["path"]).resolve(strict=True)
    require(path.parent == final and digest(path) == log["sha256"], "正式表已丢失、移动或内容发生变化")
    if inventory := log.get("inventory"):
        inventory_path = Path(inventory["path"]).resolve(strict=True)
        require(inventory_path.parent == final and digest(inventory_path) == inventory["sha256"],
                "库存补充表已移动或内容发生变化")
    return receipt


def verify_published(directory, state):
    directory = Path(directory).resolve(strict=True)
    receipt = check_publication_receipt(directory, state)
    template, draft, mapping, slots, urls, products, copy_doc = inputs(directory, state, {})
    with Book(template) as source, Book(draft) as staged:
        sheet, expected, validation = build_sheet(source, staged, mapping, slots, urls, products, copy_doc)
        check_reopened(source, Path(receipt["path"]), sheet, expected)
    require(validation == receipt["validation"] and len(urls) == receipt["applied_count"], "正式表实际验收与发布回执不符")
    return receipt


def organize_delivery(directory, state):
    directory = Path(directory).resolve(strict=True)
    verify_published(directory, state)
    product, delivery, _ = delivery_dirs(directory, state)
    folders = {name: ensure_folder(delivery, name) for name in FOLDERS}
    files = {name: {} for name in FOLDERS}
    def add(category, path, checksum=None, name=None):
        file = Path(path).resolve(strict=True)
        require(file.is_file() and file.is_relative_to(product), f"交付产物越出本商品：{path}")
        if category == "图片命名":
            from packaged import check_keyword
            check_keyword(Path(safe_name(name or file.name)).stem)
        ref = archive_copy(file, checksum or digest(file), folders[category], name)
        files[category][ref["path"]] = ref

    mapping = read(registered(directory, state.get("mapping"), "SKU 映射", {".json"}))
    for declared in (mapping.get("delivery_files", {}), state.get("delivery_files", {})):
        require(isinstance(declared, dict) and declared.keys() <= folders.keys(), "业务交付目录名称不符")
        for category, entries in declared.items():
            for entry in entries:
                path = registered(directory, entry, "命名或产物")
                add(category, path, entry["sha256"], entry.get("name"))
    by_source = {"SKU命名": "SKU命名", "03_SKU命名图片": "SKU命名", "图片命名": "图片命名", "02_关键词命名图片": "图片命名",
                 "产品命名": "产品命名", "第一工作流成果": "第一工作流成果", "其他相关资料": "其他相关资料"}
    for root in (directory, directory / "上架交付"):
        for original, category in by_source.items():
            source_dir = root / original
            if source_dir.is_dir() and source_dir.resolve() != folders[category]:
                for f in sorted(source_dir.rglob("*")):
                    if f.is_file() and not f.name.startswith(("~$", ".")):
                        add(category, f)
    for f in sorted(directory.rglob("*.xls*")):
        parents = set(f.relative_to(directory).parts[:-1])
        if (f.is_file() and f.suffix.lower() in SUFFIXES and not f.name.startswith(("~$", ".")) and
                not parents.intersection(by_source.keys() | {"上架输入快照"})):
            add("其他相关资料", f)
    for key, category in (("gallery", FOLDERS[0]), ("copy", FOLDERS[0]),
                          ("cloud", FOLDERS[-1]), ("mapping", FOLDERS[-1]), ("listing_draft", FOLDERS[-1])):
        if state.get(key):
            entry = state[key]
            add(category, registered(directory, entry, key), entry["sha256"])
    psd = state.get("psd", {})
    for entry in psd.get("templates", {}).values() or ([psd] if psd.get("path") else []):
        add(FOLDERS[0], registered(directory, entry, "PSD"), entry["sha256"])
        for key in ("review", "index", "workbench_trial"):
            if entry.get(key):
                add(FOLDERS[-1], registered(directory, entry[key], "PSD 验收记录"), entry[key]["sha256"])
    review = state.get("gallery", {}).get("review")
    if review:
        path = registered(directory, review, "轮播审查")
        add(FOLDERS[-1], path, review["sha256"])
        for suite in read(path).get("suites", []):
            for shot in suite["slots"]:
                add(FOLDERS[0], path.parent / shot["image"], shot["sha256"])
            proof = suite.get("print_proof", {})
            contact = proof.get("contact_sheet")
            if contact:
                add(FOLDERS[0], path.parent / contact["path"], contact["sha256"])
            for kind, sample in proof.get("classes", {}).items():
                for slot, item in sample["slots"].items():
                    file = path.parent / item["path"]
                    add(FOLDERS[0], file, item["sha256"], f"{safe_name(suite['variant'])}-实套-{kind}-{slot}{file.suffix}")
    plan = state.get("workbench_plan", {})
    export = None
    if plan.get("path"):
        path = registered(directory, plan, "工作台清单")
        export = (path.parent / read(path)["export"]["output"]).resolve()
        require(export.is_relative_to(directory), "工作台成品目录越出当前批次")
    cloud = read(registered(directory, state["cloud"], "云图回执"))
    for entry in cloud["results"]:
        checksum = entry.get("sha256")
        if not checksum:
            continue
        paths = [Path(entry[key]) for key in ("local_path", "nas_path") if entry.get(key)]
        if export and entry.get("relative_path"):
            candidate = (export / entry["relative_path"]).resolve()
            require(candidate.is_relative_to(export), "套图成品相对路径越出工作台交付目录")
            paths.append(candidate)
        source = next((p for p in paths if p.suffix.casefold() in {".jpg", ".jpeg"} and p.is_file() and digest(p) == checksum), None)
        require(source, f"须归集本批实际套图成品：{entry['sku']} / {entry['slot']}")
        # The native uploader may return a NAS location outside the product directory.
        # Read only this rendered image, bound by its agreed SKU, slot, format and digest.
        ref = archive_copy(source, checksum, folders[FOLDERS[0]], f"{safe_name(entry['sku'])}-{entry['slot']:02}.jpg")
        files[FOLDERS[0]][ref["path"]] = ref
    named = set()
    mapping_dir = Path(state["mapping"]["path"]).parent
    products = {p["sku"]: p for p in mapping.get("products", [])}
    for item in mapping["items"]:
        sku = item["sku"]
        if sku in named or not item.get("source_path"):
            continue
        named.add(sku)
        original = Path(item["source_path"])
        source = (mapping_dir / original).resolve(strict=True)
        require(item.get("source_sha256"), f"SKU {sku} 缺冻结的原图哈希")
        add("SKU命名", source, item["source_sha256"], safe_name(sku) + source.suffix)
        keyword = item.get("keyword") or products.get(sku, {}).get("keyword")
        if keyword:
            add("图片命名", source, item["source_sha256"], safe_name(keyword) + source.suffix)
    if not files["产品命名"]:
        # The per-SKU titles in the verified workbook are the actual product names the listing operator needs.
        with Book(state["listing_final"]["path"]) as book:
            info, fields, _ = template_info(book)
            require("title" in fields, "缺可交付的产品命名成果或正式表商品标题")
            names = io.StringIO(newline="")
            writer = csv.writer(names)
            writer.writerow(("SKU", "父SKU", "产品标题"))
            for rec in info["rows"]:
                writer.writerow((rec["sku"], rec["parent_sku"], book.sheet(info["sheet"]).val(rec["row"], fields["title"])))
        fd, filename = tempfile.mkstemp(prefix=".htc-names-", dir=directory)
        material = Path(filename)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(names.getvalue().encode("utf-8-sig"))
            add("产品命名", material, name="产品命名.csv")
        finally:
            material.unlink(missing_ok=True)
    require(all(files.values()), "业务批次仍缺实际交付成果：" + "、".join(k for k, v in files.items() if not v))
    return {category: list(items.values()) for category, items in files.items()}


def verify_organized(directory, state):
    directory = Path(directory).resolve(strict=True)
    _, delivery, _ = delivery_dirs(directory, state)
    files = state.get("organized") or {}
    require(files.keys() == set(FOLDERS) and all(files.values()), "业务目录归集回执不完整")
    for category, entries in files.items():
        folder = (delivery / category).resolve(strict=True)
        require(folder.parent == delivery, "业务归集位置越出本批")
        for entry in entries:
            file = Path(entry["path"]).resolve(strict=True)
            require(file.parent == folder and file.is_file() and digest(file) == entry["sha256"], f"已归集的{category}文件发生变化：{file}")
    return files
