"""Edit the original XLSX parts directly to retain WPS cell images and template layout."""

from collections import defaultdict
from copy import deepcopy
from io import BytesIO
import posixpath
import re
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from lxml import etree as xml
from special_products import is_triptych_3040, panel_orders, shishi_reference_prices

S = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PR = "http://schemas.openxmlformats.org/package/2006/relationships"
CT = "http://schemas.openxmlformats.org/package/2006/content-types"
ETC = "http://www.wps.cn/officeDocument/2017/etCustomData"
XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
CELL_RE = re.compile(r"(?<![A-Za-z0-9_])([$]?[A-Z]{1,3}[$]?)([1-9][0-9]*)(?![\w(])")
IMAGE_PART = "xl/cellimages.xml"
IMAGE_RELS = "xl/_rels/cellimages.xml.rels"
IMAGE_CONTENT_TYPE = "application/vnd.wps-officedocument.cellimage+xml"
IMAGE_REL_TYPE = "http://www.wps.cn/officeDocument/2020/cellImage"


def q(namespace, name):
    return f"{{{namespace}}}{name}"


def add(parent, namespace, name, attrs=None):
    return xml.SubElement(parent, q(namespace, name), attrs or {})


def render(node):
    return xml.tostring(node, encoding="UTF-8", xml_declaration=True, standalone=True)


def related_path(part, target):
    if target.startswith("/"):
        return target.lstrip("/")
    return posixpath.normpath(posixpath.join(posixpath.dirname(part), target))


def relationships_path(part):
    parent, name = posixpath.split(part)
    return f"{parent}/_rels/{name}.rels"


def set_value(cell, value, formula=False):
    for child in list(cell):
        if child.tag in {q(S, "v"), q(S, "is"), q(S, "f")}:
            cell.remove(child)
    for attr in ("t", "cm", "vm"):
        cell.attrib.pop(attr, None)
    if formula:
        add(cell, S, "f").text = value
        if value.startswith("_xlfn.DISPIMG"):
            cell.set("t", "str")
            add(cell, S, "v").text = "=" + value.replace("_xlfn.", "")
    elif value is None or value == "":
        return
    elif isinstance(value, (float, int)):
        add(cell, S, "v").text = str(value)
    else:
        cell.set("t", "inlineStr")
        text = add(add(cell, S, "is"), S, "t")
        text.set(q("http://www.w3.org/XML/1998/namespace", "space"), "preserve")
        text.text = str(value)


def row_num(row):
    return int(row.get("r"))


def col_num(cell):
    result = 0
    for letter in re.match(r"[A-Z]+", cell.get("r")).group():
        result = result * 26 + ord(letter) - 64
    return result


def get_cell(row, column):
    ref = f"{column}{row_num(row)}"
    for cell in row.findall(q(S, "c")):
        if cell.get("r") == ref:
            return cell
    cell = xml.Element(q(S, "c"), r=ref)
    for sibling in row.findall(q(S, "c")):
        if col_num(sibling) > col_num(cell):
            sibling.addprevious(cell)
            return cell
    row.append(cell)
    return cell


def move_refs(text, transform):
    return CELL_RE.sub(lambda match: f"{match[1]}{transform(int(match[2]))}", text)


def renumber(row, number):
    row.set("r", str(number))
    for cell in row.findall(q(S, "c")):
        cell.set("r", re.sub(r"\d+$", str(number), cell.get("r")))


class Book:
    def __init__(self, source):
        if isinstance(source, bytes):
            source = BytesIO(source)
        with ZipFile(source) as workbook:
            self.parts = {name: workbook.read(name) for name in workbook.namelist()}
        self.book = self.part("xl/workbook.xml")
        self.book_rels = self.part("xl/_rels/workbook.xml.rels")
        self.types = self.part("[Content_Types].xml")
        self.sheets = self.book.find(q(S, "sheets"))
        self.images = self.part(IMAGE_PART, ETC, "cellImages", {"etc": ETC, "xdr": XDR, "r": R, "a": A})
        self.image_rels = self.part(IMAGE_RELS, PR, "Relationships", {None: PR})
        self.image_ids = set()

    def part(self, path, ns=None, name=None, nsmap=None):
        if path in self.parts:
            return xml.fromstring(self.parts[path], parser=xml.XMLParser(resolve_entities=False, no_network=True))
        return xml.Element(q(ns, name), nsmap=nsmap)

    def sheet(self, name):
        info = next((sheet for sheet in self.sheets if sheet.get("name") == name), None)
        if info is None:
            raise ValueError(f"模板缺少工作表 {name}")
        relation = next(rel for rel in self.book_rels if rel.get("Id") == info.get(q(R, "id")))
        path = related_path("xl/workbook.xml", relation.get("Target"))
        return path, self.part(path)

    def set_sheet(self, path, sheet):
        self.parts[path] = render(sheet)

    def set_image(self, cell, image, width_px=170):
        if image is None:
            set_value(cell, None)
            return
        from PIL import Image
        image_id = f"ID_{uuid4().hex.upper()}"
        relation_id = f"rId_{uuid4().hex}"
        media = f"media/fulfillment_{uuid4().hex}.png"
        with Image.open(image) as source:
            width, height = source.size
            stream = BytesIO()
            source.convert("RGBA").save(stream, format="PNG")
            self.parts[f"xl/{media}"] = stream.getvalue()
        self.image_ids.add(image_id)
        add(self.image_rels, PR, "Relationship", {"Id": relation_id, "Type": f"{R}/image", "Target": media})
        picture = add(add(self.images, ETC, "cellImage"), XDR, "pic")
        props = add(picture, XDR, "nvPicPr")
        add(props, XDR, "cNvPr", {"id": str(1 + max(
            (int(n.get("id")) for n in self.images.iter(q(XDR, "cNvPr"))), default=0
        )), "name": image_id})
        add(add(props, XDR, "cNvPicPr"), A, "picLocks", {"noChangeAspect": "1"})
        blip = add(picture, XDR, "blipFill")
        add(blip, A, "blip", {q(R, "embed"): relation_id})
        add(add(blip, A, "stretch"), A, "fillRect")
        shape = add(picture, XDR, "spPr")
        transform = add(shape, A, "xfrm")
        add(transform, A, "off", {"x": "0", "y": "0"})
        scale = width_px * 9525 / max(width, height)
        add(transform, A, "ext", {"cx": str(int(width * scale)), "cy": str(int(height * scale))})
        add(add(shape, A, "prstGeom", {"prst": "rect"}), A, "avLst")
        add(shape, A, "noFill")
        add(add(shape, A, "ln"), A, "noFill")
        set_value(cell, f'_xlfn.DISPIMG("{image_id}",1)', formula=True)

    def expand_rows(self, path, sheet, first, last, count):
        data = sheet.find(q(S, "sheetData"))
        rows = {row_num(row): row for row in data.findall(q(S, "row"))}
        style_sample = next((rows[n] for n in range(last, first - 1, -1) if n in rows), None)
        growth = max(0, first + count - 1 - last)
        if growth:
            shift = lambda n: n + growth if n > last else n
            for number, row in sorted(rows.items(), reverse=True):
                if number > last:
                    renumber(row, shift(number))
            for node in sheet.iter():
                for attr in ("ref", "sqref"):
                    if attr in node.attrib:
                        node.set(attr, move_refs(node.get(attr), shift))
                if node.tag == q(S, "f") and node.text and "DISPIMG" not in node.text:
                    node.text = move_refs(node.text, shift)
                    node.text = re.sub(rf"(:\$?[A-Z]{{1,3}}\$?){last}\b", r"\g<1>" + str(last + growth), node.text)
            sheet_index = next(index for index, info in enumerate(self.sheets)
                               if related_path("xl/workbook.xml", next(rel.get("Target") for rel in self.book_rels if rel.get("Id") == info.get(q(R, "id")))) == path)
            for node in self.book.iter(q(S, "definedName")):
                if node.get("localSheetId") == str(sheet_index) and node.text:
                    if node.get("name") == "_xlnm.Print_Area":
                        node.text = move_refs(node.text, shift)
                        node.text = re.sub(rf"(:\$?[A-Z]{{1,3}}\$?){last}\b", r"\g<1>" + str(last + growth), node.text)
                    elif node.get("name") == "_xlnm.Print_Titles":
                        node.text = re.sub(r"(\$)([1-9][0-9]*)", lambda match: "$" + str(shift(int(match[2]))), node.text)
            rels = relationships_path(path)
            if rels in self.parts:
                for rel in self.part(rels):
                    if rel.get("Type") != f"{R}/drawing":
                        continue
                    drawing_path = related_path(path, rel.get("Target"))
                    drawing = self.part(drawing_path)
                    for anchor_row in drawing.iter(q(XDR, "row")):
                        if anchor_row.text and int(anchor_row.text) >= last:
                            anchor_row.text = str(int(anchor_row.text) + growth)
                    self.parts[drawing_path] = render(drawing)
        rows = {row_num(row): row for row in data.findall(q(S, "row"))}
        for number in range(first, last + growth + 1):
            if number not in rows:
                row = deepcopy(style_sample) if style_sample is not None else xml.Element(q(S, "row"))
                renumber(row, number)
                for cell in row.findall(q(S, "c")):
                    set_value(cell, None)
                follower = next((child for child in data.findall(q(S, "row")) if row_num(child) > number), None)
                if follower is not None:
                    follower.addprevious(row)
                else:
                    data.append(row)
                rows[number] = row
        return rows, last + growth

    def save(self, dest):
        if IMAGE_PART in self.parts or self.image_ids:
            self.remove_unused_cell_images()
            if IMAGE_PART not in self.parts:
                add(self.book_rels, PR, "Relationship", {
                    "Id": f"rId_{uuid4().hex}", "Type": IMAGE_REL_TYPE, "Target": "cellimages.xml"
                })
                add(self.types, CT, "Override", {"PartName": f"/{IMAGE_PART}", "ContentType": IMAGE_CONTENT_TYPE})
            if not any(node.get("Extension", "").lower() == "png" for node in self.types):
                add(self.types, CT, "Default", {"Extension": "png", "ContentType": "image/png"})
            self.parts[IMAGE_PART] = render(self.images)
            self.parts[IMAGE_RELS] = render(self.image_rels)
        calc_chain = next((rel for rel in self.book_rels if rel.get("Type") == f"{R}/calcChain"), None)
        if calc_chain is not None:
            calc_path = related_path("xl/workbook.xml", calc_chain.get("Target"))
            self.parts.pop(calc_path, None)
            self.book_rels.remove(calc_chain)
            for node in list(self.types):
                if node.get("PartName") == "/" + calc_path:
                    self.types.remove(node)
        self.parts["xl/workbook.xml"] = render(self.book)
        self.parts["xl/_rels/workbook.xml.rels"] = render(self.book_rels)
        self.parts["[Content_Types].xml"] = render(self.types)
        with ZipFile(dest, "w", compression=ZIP_DEFLATED) as output:
            for path, data in self.parts.items():
                output.writestr(path, data)

    def remove_unused_cell_images(self):
        used_ids = set()
        for path, data in self.parts.items():
            if path.startswith("xl/worksheets/") and path.endswith(".xml") and "/_rels/" not in path:
                used_ids.update(re.findall(rb'ID_[A-Za-z0-9_-]+', data))
        for asset in list(self.images):
            properties = next(asset.iter(q(XDR, "cNvPr")), None)
            if properties is not None and properties.get("name", "").encode() not in used_ids:
                self.images.remove(asset)
        used_relations = {node.get(q(R, "embed")) for node in self.images.iter(q(A, "blip"))}
        obsolete_media = set()
        for rel in list(self.image_rels):
            if rel.get("Type") == f"{R}/image" and rel.get("Id") not in used_relations:
                obsolete_media.add(related_path(IMAGE_PART, rel.get("Target")))
                self.image_rels.remove(rel)
        retained_media = {related_path(IMAGE_PART, rel.get("Target")) for rel in self.image_rels}
        for path in self.parts:
            if path == IMAGE_RELS or not path.endswith(".rels") or "/_rels/" not in path:
                continue
            target_base = path.replace("/_rels/", "/").removesuffix(".rels")
            for rel in self.part(path):
                if rel.get("Type") == f"{R}/image" and rel.get("Target"):
                    retained_media.add(related_path(target_base, rel.get("Target")))
        for path in obsolete_media - retained_media:
            self.parts.pop(path, None)


def group_lines(lines, price_sensitive=True):
    groups = {}
    for line in lines:
        key = (line.sku, line.fnsku, line.price if price_sensitive else None)
        if key not in groups:
            groups[key] = [line, 0]
        groups[key][1] += line.units
    return list(groups.values())


def ordinary_order(book, factory, date, lines):
    path, sheet = book.sheet("订单明细")
    capacity = 14 if factory == "高璐工厂" else 10
    for row in sheet.find(q(S, "sheetData")):
        number = row_num(row)
        if number > capacity:
            sku_cell = row.find(f"{q(S, 'c')}[@r='G{number}']")
            if sku_cell is not None and (sku_cell.find(q(S, "v")) is not None or sku_cell.find(q(S, "is")) is not None):
                capacity = number
    production = []
    for line in lines:
        panels = list(panel_orders(line)) if is_triptych_3040(line) else []
        production.extend(panels or [line])
    groups = group_lines(production)
    rows, end = book.expand_rows(path, sheet, 5, capacity, len(groups))
    title = f"{factory} {date} 共{sum(line.units for line in production)}件-备货单"
    set_value(get_cell(rows[1], "A"), title)
    set_value(get_cell(rows[3], "I"), f"SUM(I5:I{end})", formula=True)
    set_value(get_cell(rows[3], "L"), f"SUM(L5:L{end})", formula=True)
    for number in range(5, end + 1):
        row = rows[number]
        for cell in row.findall(q(S, "c")):
            set_value(cell, None)
    for number, (line, units) in enumerate(groups, 5):
        row = rows[number]
        for column, value in {
            "A": number - 4, "B": line.product_name, "C": line.spec, "D": line.material,
            "G": line.sku, "H": line.fnsku, "I": units, "J": line.price,
            "K": line.packaging, "M": line.accessories, "N": line.note,
        }.items():
            set_value(get_cell(row, column), value)
        set_value(get_cell(row, "L"), f'IF(J{number}="","",I{number}*J{number})', formula=True)
        book.set_image(get_cell(row, "E"), line.product_image)
        book.set_image(get_cell(row, "F"), line.work_image)
    book.set_sheet(path, sheet)
    if any(info.get("name") == "原始订单" for info in book.sheets):
        raw_order(book, lines)


def raw_order(book, lines):
    path, sheet = book.sheet("原始订单")
    rows, end = book.expand_rows(path, sheet, 2, 2, len(lines))
    data = sheet.find(q(S, "sheetData"))
    for row in data.findall(q(S, "row")):
        if row_num(row) >= 2 and row_num(row) > end:
            data.remove(row)
    for number, line in enumerate(lines, 2):
        for col, value in zip("ABCDE", (line.product_name, line.sku, line.fnsku, line.transfer_id, line.units)):
            set_value(get_cell(rows[number], col), value)
    dimension = sheet.find(q(S, "dimension"))
    if dimension is not None:
        dimension.set("ref", f"A1:E{max(1, len(lines) + 1)}")
    book.set_sheet(path, sheet)


def shishi_order(book, date, lines):
    path, sheet = book.sheet("画芯订单")
    groups = group_lines(lines)
    rows, end = book.expand_rows(path, sheet, 10, 130, len(groups))
    set_value(get_cell(rows[1], "A"), f"{date[2:].replace('-', '')} 共{sum(line.units for line in lines)}件-石狮帆布画芯货单")
    for number in range(10, end + 1):
        for cell in rows[number].findall(q(S, "c")):
            set_value(cell, None)
    prices = defaultdict(list)
    for number, (line, units) in enumerate(groups, 10):
        row = rows[number]
        lane = line.quantity_column or "J"
        if lane not in "EFGHIJ" or len(lane) != 1:
            raise ValueError(f"石狮备货单无此数量栏：{lane}")
        prices[lane].append((number, line.price))
        for col, value in {"A": number - 9, "C": line.sku, "D": line.fnsku, lane: units}.items():
            set_value(get_cell(row, col), value)
        book.set_image(get_cell(row, "B"), line.work_image or line.product_image)
    reference_prices = shishi_reference_prices()
    needs_price = False
    for col in "EFGHIJ":
        lane_rows = prices[col]
        if not lane_rows:
            continue
        set_value(get_cell(rows[9], col), f"SUM({col}10:{col}{end})", formula=True)
        set_value(get_cell(rows[6], col), f"{col}7*{col}9", formula=True)
        distinct = {price for _, price in lane_rows}
        price_cell = get_cell(rows[4], col)
        existing = price_cell.findtext(q(S, "v")) if price_cell.get("t") in (None, "n") else None
        fallback = float(existing) if existing else reference_prices.get(col)
        if len(distinct) == 1:
            price = distinct.pop()
            set_value(price_cell, fallback if price is None else price)
            formula = f'IF({col}4="","",{col}4*{col}9)'
            if price is None and fallback is None:
                needs_price = True
                formula = f'IF({col}4="","待补单价",{col}4*{col}9)'
        else:
            set_value(price_cell, fallback if None in distinct else None)
            known_prices = defaultdict(list)
            for row, price in lane_rows:
                if price is not None:
                    known_prices[price].append(f"{col}{row}")
            known = "+".join(f"SUM({','.join(cells)})*{price}" for price, cells in known_prices.items())
            missing_qty = f"{col}9-SUM({','.join(cell for cells in known_prices.values() for cell in cells)})"
            if None in distinct:
                formula = f'{known}+IF({col}4="",0,({missing_qty})*{col}4)'
                if fallback is None:
                    needs_price = True
                    formula = f'IF({col}4="","待补单价",{known}+({missing_qty})*{col}4)'
            else:
                formula = known
        set_value(get_cell(rows[5], col), formula, formula=True)
    total = 'IF(COUNTIF(E5:J5,"待补单价")>0,"待补单价",SUM(E5:J5))' if needs_price else "SUM(E5:J5)"
    set_value(get_cell(rows[3], "C"), total, formula=True)
    set_value(get_cell(rows[3], "E"), "SUM(E6:J6)", formula=True)
    book.set_sheet(path, sheet)


def factory_order(source, dest, factory, date, lines):
    book = Book(source)
    if factory == "石狮工厂":
        shishi_order(book, date, lines)
    else:
        ordinary_order(book, factory, date, lines)
    book.save(dest)


def eight_order(source, dest, date, lines):
    book = Book(source)
    path, sheet = book.sheet("订单")
    data = sheet.find(q(S, "sheetData"))
    rows = {row_num(row): row for row in data.findall(q(S, "row"))}
    if 1 not in rows or 2 not in rows:
        raise ValueError("八点半订单模板缺少第 2 行固定收货信息")
    sample = deepcopy(rows[2])
    for row in data.findall(q(S, "row")):
        if row_num(row) >= 2:
            data.remove(row)
    groups = group_lines([line for line in lines if not is_triptych_3040(line)], price_sensitive=False)
    groups.extend((panel, panel.units) for line in lines if is_triptych_3040(line) for panel in panel_orders(line))
    for number, (line, units) in enumerate(groups, 2):
        row = deepcopy(sample)
        renumber(row, number)
        for cell in row.findall(q(S, "c")):
            if not re.match(r"[I-R]\d+$", cell.get("r")):
                set_value(cell, None)
        order = date.replace("-", "") + "HUC"
        if getattr(line, "panel_order", None):
            order += "-" + line.panel_order
        for col, value in {"A": order, "C": line.sku, "D": units, "E": line.product_name}.items():
            set_value(get_cell(row, col), value)
        data.append(row)
    dimension = sheet.find(q(S, "dimension"))
    if dimension is not None:
        dimension.set("ref", f"A1:Z{max(1, len(groups) + 1)}")
    book.set_sheet(path, sheet)
    book.save(dest)
