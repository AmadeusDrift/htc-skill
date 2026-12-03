import copy
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "htc-pod-production" / "server"))
import listing_delivery as ld
from artifacts import reference


SHEET = "模板"
PARENT = "HUC.FBB-JIT-00001"
CHILDREN = ["HUC.FBB-1820-JIT-00001", "HUC.FBB-2230-JIT-00001", "HUC.FBB-3040-JIT-00001"]
MKT = "[marketplace_id=ATVPDKIKX0DER]"
HEADERS = {"A": "::upload_status", "B": "contribution_sku#1.value", "C": "parentage_level" + MKT + "#1.value",
           "D": "child_parent_sku_relationship" + MKT + "#1.parent_sku", "E": "item_name" + MKT + "#1.value",
           "F": "product_description" + MKT + "#1.value", "L": "main_product_image_locator" + MKT + "#1.media_location",
           "M": "other_product_image_locator_1" + MKT + "#1.media_location", "V": "dummy_formula", "W": "brand#1.value",
           "X": "country_of_origin#1.value", "Y": "product_type#1.value", "Z": "item_dimensions#1.length.value",
           "AA": "special_material", "AB": "is_regulated"}
for index, col in enumerate("GHIJK", 1):
    HEADERS[col] = "bullet_point" + MKT + f"#{index}.value"
for dim, pair in zip(("length", "width", "height", "weight"), ("NO", "PQ", "RS", "TU")):
    name = "item_package_weight" + MKT + "#1" if dim == "weight" else "item_package_dimensions" + MKT + "#1." + dim
    HEADERS[pair[0]], HEADERS[pair[1]] = name + ".value", name + ".unit"


def xml_sheet(rows, validation=False):
    root = ET.Element("worksheet", xmlns=ld.MAIN)
    ET.SubElement(root, "dimension", ref=f"A1:AB{max(rows)}")
    data = ET.SubElement(root, "sheetData")
    for n, values in sorted(rows.items()):
        row = ET.SubElement(data, "row", r=str(n))
        for col, value in sorted(values.items(), key=lambda item: ld.col_number(item[0])):
            if value is None:
                continue
            c = ET.SubElement(row, "c", r=col + str(n))
            if isinstance(value, tuple):
                ET.SubElement(c, "f").text = value[0]
                ET.SubElement(c, "v").text = str(value[1])
            elif isinstance(value, (int, float)):
                ET.SubElement(c, "v").text = str(value)
            else:
                c.set("t", "inlineStr")
                ET.SubElement(ET.SubElement(c, "is"), "t").text = value
    if validation:
        conditions = ET.SubElement(root, "conditionalFormatting", sqref="AA7:AA1048576")
        rule = ET.SubElement(conditions, "cfRule", type="expression", priority="1", stopIfTrue="1")
        ET.SubElement(rule, "formula").text = "reqPTList0special_material"
        rules = ET.SubElement(root, "dataValidations", count="2")
        r = ET.SubElement(rules, "dataValidation", type="list", sqref="O7:O1048576 Q7:Q1048576 S7:S1048576")
        ET.SubElement(r, "formula1").text = 'INDIRECT(IF(ISNUMBER(VALUE(LEFT(Y7,1))),"_","")&SUBSTITUTE(SUBSTITUTE(Y7,"-","_")," ","")&"LengthUnits")'
        r = ET.SubElement(rules, "dataValidation", type="list", sqref="U7:U1048576")
        ET.SubElement(r, "formula1").text = '"pounds,ounces"'
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def workbook(path, rows):
    macro = path.suffix == ".xlsm"
    ns = "http://schemas.openxmlformats.org/package/2006"
    doc = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    root = ET.Element("workbook", {"xmlns": ld.MAIN, "xmlns:r": doc})
    subjects = ET.SubElement(root, "sheets")
    rels = ET.Element("Relationships", xmlns=ns + "/relationships")
    types = ET.Element("Types", xmlns=ns + "/content-types")
    ET.SubElement(types, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    ET.SubElement(types, "Default", Extension="xml", ContentType="application/xml")
    typ = ("application/vnd.ms-excel.sheet.macroEnabled.main+xml" if macro else
           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml")
    ET.SubElement(types, "Override", PartName="/xl/workbook.xml", ContentType=typ)
    for i, name in enumerate((SHEET, "数据定义", "Dropdown Lists"), 1):
        attr = {"name": name, "sheetId": str(i), "r:id": f"rId{i}"}
        if i == 3:
            attr["state"] = "hidden"
        ET.SubElement(subjects, "sheet", attr)
        ET.SubElement(rels, "Relationship", Id=f"rId{i}", Type=doc + "/worksheet", Target=f"worksheets/sheet{i}.xml")
        ET.SubElement(types, "Override", PartName=f"/xl/worksheets/sheet{i}.xml",
                      ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml")
    names = ET.SubElement(root, "definedNames")
    ET.SubElement(names, "definedName", name="HANDBAGLengthUnits").text = "'Dropdown Lists'!$A$1:$A$2"
    ET.SubElement(names, "definedName", name="reqPTList0special_material").text = (
        'AND(模板!$AB1="YES",NOT(模板!$C1="Parent"),LEN(模板!$AA1)=0)')
    pkg = ET.Element("Relationships", xmlns=ns + "/relationships")
    ET.SubElement(pkg, "Relationship", Id="rId1", Type=doc + "/officeDocument", Target="xl/workbook.xml")
    defs = {2: {"A": "字段名称", "B": "必填？", "C": "示例"},
            3: {"A": HEADERS["B"], "B": "必填", "C": "ABC123"}, 4: {"A": HEADERS["X"], "B": "售卖行必填"}}
    with ZipFile(path, "w", ZIP_DEFLATED) as z:
        if macro:
            ET.SubElement(types, "Default", Extension="bin", ContentType="application/vnd.ms-office.vbaProject")
            ET.SubElement(rels, "Relationship", Id="rId9", Type="http://schemas.microsoft.com/office/2006/relationships/vbaProject",
                          Target="vbaProject.bin")
            z.writestr("xl/vbaProject.bin", b"\xd0\xcf-native-macro-payload")
        for name, node in (("[Content_Types].xml", types), ("_rels/.rels", pkg), ("xl/workbook.xml", root),
                           ("xl/_rels/workbook.xml.rels", rels)):
            z.writestr(name, ET.tostring(node, encoding="utf-8", xml_declaration=True))
        for i, data in enumerate((xml_sheet(rows, True), xml_sheet(defs), xml_sheet({1: {"A": "inches"}, 2: {"A": "cm"}})), 1):
            z.writestr(f"xl/worksheets/sheet{i}.xml", data)


def variant_rows():
    rows = {4: {"A": "上传状态", "B": "SKU"}, 5: HEADERS, 6: {"B": "ABC123", "C": "Parent", "D": "ABC123"},
            7: {"B": PARENT, "C": "Parent", "E": "Existing parent title", "W": "Inherited brand", "Y": "HANDBAG"}}
    for i, sku in enumerate(CHILDREN, 8):
        rows[i] = {"B": sku, "C": "Child", "D": PARENT, "V": ("Z" + str(i) + "*2", 12),
                   "W": "Inherited brand", "X": "China", "Y": "HANDBAG", "Z": 6}
    rows[8].update({"N": 0.1, "O": "cm", "P": 3, "Q": "cm", "T": 5, "U": "ounces"})
    rows[9].update({"N": 2, "O": "inches", "S": "cm"})
    return rows


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.product = Path(temp.name) / "帆布包"
        inputs = self.product / "上架样板"
        inputs.mkdir(parents=True)
        self.template = inputs / "HANDBAG.xlsm"
        self.rows = variant_rows()
        workbook(self.template, self.rows)
        self.batch = self.product / "批次结果" / "B1"
        self.batch.mkdir(parents=True)
        self.delivery = self.product / "261202第1批"
        self.delivery.mkdir()
        self.draft = self.batch / "预填草稿.xlsm"
        shutil.copyfile(self.template, self.draft)
        self.state = {"batch_id": "B1", "workbench_batch_id": "wb1", "product_dir": str(self.product),
                      "product": self.product.name, "batch_dir": str(self.batch), "delivery_dir": str(self.delivery),
                      "template": ld.discover_template(self.product), "listing_draft": reference(self.draft)}
        self.items = [{"sku": sku, "slot": s, "cell": ("L" if s == 1 else "M") + str(r), "sheet": SHEET,
                       "keyword": f"Flower {r}", "parent_sku": PARENT, "role": "child"} for r, sku in enumerate(CHILDREN, 8)
                      for s in (1, 2)]
        self.rows = copy.deepcopy(self.rows)
        self.cloud_and_mapping()
        self.copy = {"version": 1, "batch_id": "B1", "groups": [{"group_id": "US", "product_name": "帆布包",
                     "title_template": "Tote Bag, {关键词}", "bullets": ["One", "Two", "Three", "Four", "Five"],
                     "description": "Reusable tote bag."}]}
        self.state["copy"] = self.write_json("copy.json", self.copy) | {"version": 1}

    def write_json(self, name, obj):
        path = self.batch / name
        path.write_text(json.dumps(obj), encoding="utf-8")
        return reference(path)

    def cloud_and_mapping(self, extra=None):
        self.state["mapping"] = self.write_json("map.json", {"items": self.items, **(extra or {})}) | {"images": len(self.items)}
        results = [{"sku": i["sku"], "slot": i["slot"], "url": f"https://img.example/{i['sku']}/{i['slot']}.jpg"}
                   for i in reversed(self.items)]
        self.state["cloud"] = self.write_json("cloud.json", {"ready_to_fill": True, "status": "done",
                                              "batch_id": "wb1", "results": results}) | {"images": len(results)}

    def save_draft(self):
        workbook(self.draft, self.rows)
        self.state["listing_draft"] = reference(self.draft)

    def publish(self):
        receipt = ld.validate_and_publish(self.batch, self.state, {"workbook": self.draft.name,
                                         "manifest_sha256": self.state["cloud"]["sha256"],
                                         "applied_count": len(self.items), "missing_required": []})
        self.state["listing_final"] = receipt
        return receipt

    def test_discovery_skips_example_and_uses_real_parent_references(self):
        info = self.state["template"]
        self.assertEqual((info["first_sku"], info["first_sku_cell"]), (PARENT, "B7"))
        self.assertEqual(info["target_ids"], [PARENT, *CHILDREN])
        self.assertEqual(info["rows"][1]["parent_sku"], PARENT)
        self.assertEqual(info["image_fields"]["2"]["column"], "M")
        folder = self.template.parent.rename(self.product / "上架表模板")
        (folder / "~$ignored.xlsx").write_bytes(b"in use")
        self.assertEqual(ld.discover_template(self.product)["first_sku"], PARENT)
        shutil.copyfile(folder / self.template.name, folder / "other.xlsm")
        with self.assertRaisesRegex(ValueError, "唯一"):
            ld.discover_template(self.product)

    def test_native_reopen_and_shipment_on_every_sale_row(self):
        receipt = self.publish()
        path = Path(receipt["path"])
        self.assertEqual(path.parent, self.product / "01_上架表")
        self.assertRegex(path.name, r"^HUC\.FBB-JIT-00001-00001 帆布包 \d{6}\.xlsm$")
        with ld.Book(path) as output, ld.Book(self.template) as source:
            ws = output.sheet(SHEET)
            self.assertEqual(output.zip.read("xl/vbaProject.bin"), source.zip.read("xl/vbaProject.bin"))
            self.assertEqual(ws.val(7, "N"), "")
            for n, sku in enumerate(CHILDREN, 8):
                self.assertEqual(ws.val(n, "N"), "0.01")
                self.assertEqual(ws.val(n, "O"), "inches")
                self.assertEqual(ws.val(n, "L"), f"https://img.example/{sku}/1.jpg")
                self.assertEqual(ws.val(n, "M"), f"https://img.example/{sku}/2.jpg")
                self.assertEqual(ws.val(n, "E"), f"Tote Bag, Flower {n}")
                self.assertEqual(ws.val(n, "K"), "Five")
                self.assertEqual(ws.val(n, "Z"), "6")
                self.assertEqual(ws.val(n, "V"), f"=Z{n}*2")
            self.assertEqual([ws.val(8, c) for c in "PQTU"], ["3", "cm", "5", "ounces"])
            self.assertEqual([ws.val(9, c) for c in "RSTU"], ["0.0254", "cm", "0.1", "pounds"])
            self.assertEqual([ws.val(10, c) for c in "PQRSTU"], ["0.01", "inches", "0.01", "inches", "0.1", "pounds"])
            self.assertEqual(ws.val(7, "E"), "Existing parent title")
        self.assertEqual(receipt, self.publish())
        self.assertEqual(receipt, ld.verify_published(self.batch, self.state))
        self.assertEqual(len(list(path.parent.glob("*.xlsm"))), 1)
        (self.batch / "art.png").write_bytes(b"original test art")
        art = reference(self.batch / "art.png")
        self.items[0].update({"source_path": art["path"], "source_sha256": art["sha256"]})
        self.cloud_and_mapping()
        with self.assertRaisesRegex(ValueError, "回执"):
            ld.organize_delivery(self.batch, self.state)

    def test_required_cell_and_misdirected_slot_cannot_be_waived_by_report(self):
        self.rows[9].pop("X")
        workbook(self.template, self.rows)
        self.state["template"] = ld.discover_template(self.product)
        self.save_draft()
        with self.assertRaisesRegex(ValueError, "X9"):
            self.publish()
        self.rows[9]["X"] = "China"
        self.save_draft()
        self.items[0]["cell"] = "M8"
        self.cloud_and_mapping()
        with self.assertRaisesRegex(ValueError, "图位"):
            self.publish()
        self.assertFalse(list((self.product / "01_上架表").glob("*.xlsm")))

    def test_conditional_required_uses_the_actual_row(self):
        self.rows[7]["AB"] = self.rows[9]["AB"] = "YES"
        self.save_draft()
        with self.assertRaisesRegex(ValueError, "AA9"):
            self.publish()
        self.rows[9]["AA"] = "Verified material"
        self.save_draft()
        self.publish()

    def test_absent_business_facts_are_aggregated_and_formula_failures_remain_technical(self):
        self.rows[8].pop("X")
        self.rows[10].pop("X")
        workbook(self.template, self.rows)
        self.state["template"] = ld.discover_template(self.product)
        self.save_draft()
        with self.assertRaises(ld.MissingRequired) as blocked:
            self.publish()
        self.assertEqual([(i["sku"], i["cell"]) for i in blocked.exception.items], [(CHILDREN[0], "X8"), (CHILDREN[2], "X10")])
        self.assertEqual(blocked.exception.items[0]["field"], HEADERS["X"])
        self.rows[8]["X"] = ("Z8", "")
        workbook(self.template, self.rows)
        self.state["template"] = ld.discover_template(self.product)
        self.save_draft()
        with self.assertRaisesRegex(ValueError, "重算") as technical:
            self.publish()
        self.assertNotIsInstance(technical.exception, ld.MissingRequired)

    def test_crosscheck_frozen_workbook_columns_before_render(self):
        self.assertTrue(ld.validate_template_mapping(self.batch, self.state)["draft_checked"])
        self.items[0]["cell"] = "L9"
        self.cloud_and_mapping()
        with self.assertRaisesRegex(ValueError, "行"):
            ld.validate_template_mapping(self.batch, self.state)
        self.items[0]["cell"] = "M8"
        self.cloud_and_mapping()
        with self.assertRaisesRegex(ValueError, "图片列"):
            ld.validate_template_mapping(self.batch, {k: v for k, v in self.state.items() if k != "listing_draft"})

    def test_independent_reopen_catches_writer_dropping_actual_url(self):
        original_put = ld.Sheet.put
        def bad_write(sheet, row, col, value):
            if col == "M" and row == 8:
                value = "https://img.example/incorrect.jpg"
            return original_put(sheet, row, col, value)
        with patch.object(ld.Sheet, "put", bad_write):
            with self.assertRaisesRegex(ValueError, "云图与原回执不符"):
                self.publish()
        self.assertFalse(list((self.product / "01_上架表").glob("*.xlsm")))

    def test_single_xlsx_and_multiple_batches_have_separate_finals(self):
        self.template.unlink()
        self.template = self.template.with_suffix(".xlsx")
        state1 = None
        for number in (1, 2):
            sku = f"ART{number:03}"
            rows = {5: HEADERS, 6: {"B": "ABC123", "Y": "ACCESSORY"},
                    7: {"B": sku, "Y": "HANDBAG", "X": "China", "N": 0.1}}
            workbook(self.template, rows)
            batch = self.product / "批次结果" / f"single-{number}"
            batch.mkdir()
            self.batch = batch
            self.draft = self.batch / "单品草稿.xlsx"
            shutil.copyfile(self.template, self.draft)
            delivery = self.product / f"261203第{number}批"
            delivery.mkdir()
            self.copy["batch_id"] = batch.name
            self.state.update(batch_id=batch.name, batch_dir=str(batch), delivery_dir=str(delivery),
                              template=ld.freeze_template(batch, ld.discover_template(self.product)),
                              listing_draft=reference(self.draft), copy=self.write_json("copy.json", self.copy) | {"version": 1})
            self.items = [{"sku": sku, "slot": 1, "cell": "L7", "sheet": SHEET, "keyword": "Abstract"}]
            self.cloud_and_mapping()
            result = self.publish()
            self.assertTrue(Path(result["path"]).is_file())
            if number == 1:
                state1 = copy.deepcopy(self.state)
        self.assertEqual(len(list((self.product / "01_上架表").glob("*.xlsx"))), 2)
        self.assertEqual(ld.verify_published(Path(state1["batch_dir"]), state1), state1["listing_final"])

    def test_inherited_data_formula_and_parent_tampering(self):
        for field, value in (("V", ("Z8*3", 18)), ("W", "changed"), ("P", 22), ("D", "unknown parent")):
            with self.subTest(field=field):
                self.rows = variant_rows()
                self.rows[8][field] = value
                self.save_draft()
                with self.assertRaises(ValueError):
                    self.publish()
        self.draft.write_bytes(b"not an Excel workbook")
        self.state["listing_draft"] = reference(self.draft)
        with self.assertRaisesRegex(ValueError, "工作簿"):
            self.publish()

    def test_more_than_one_group_inherits_role_and_formula(self):
        for n in range(7, 11):
            row = copy.deepcopy(self.rows[n])
            row["B"] = row["B"].replace("00001", "00002")
            if n > 7:
                row["D"] = row["D"].replace("00001", "00002")
                row["V"] = (f"Z{n + 4}*2", 12)
            self.rows[n + 4] = row
            self.items.append({"sku": row["B"], "slot": 1, "keyword": "Fern", "sheet": SHEET, "cell": f"L{n + 4}"})
        self.save_draft()
        self.cloud_and_mapping()
        receipt = self.publish()
        self.assertEqual(receipt["validation"]["sku_range"], [PARENT, PARENT.replace("00001", "00002")])
        with ld.Book(receipt["path"]) as output:
            self.assertEqual(output.sheet(SHEET).val(12, "V"), "=Z12*2")
            self.assertEqual(output.sheet(SHEET).val(12, "P"), "3")

    def test_vertical_formula_translation_preserves_literals_names_and_absolute_rows(self):
        expression = '''IF(AND(A8="A8",LOG10($B8)>0),SUM('外部 A8'!A8:$B$12,2:4,Named_A8,Data[A8]),C$7)'''
        target = '''IF(AND(A12="A8",LOG10($B12)>0),SUM('外部 A8'!A12:$B$12,6:8,Named_A8,Data[A8]),C$7)'''
        self.assertEqual(ld.translated_formula(expression, 4), target)

    def test_foreign_file_not_replaced_and_lost_response_recovers(self):
        real_atomic = ld.atomic_json
        def fail_after_rename(path, value):
            if value.get("status") == "published":
                raise OSError("simulated lost response")
            real_atomic(path, value)
        with patch.object(ld, "atomic_json", side_effect=fail_after_rename):
            with self.assertRaisesRegex(OSError, "lost"):
                self.publish()
        result = self.publish()
        path = Path(result["path"])
        path.write_bytes(b"file changed outside the plugin")
        with self.assertRaisesRegex(ValueError, "内容"):
            ld.verify_published(self.batch, self.state)
        with self.assertRaisesRegex(ValueError, "外部"):
            self.publish()
        self.assertEqual(path.read_bytes(), b"file changed outside the plugin")

    def test_revision_archive_and_flat_directory_materials(self):
        gallery = self.batch / "首套总览.png"
        gallery.write_bytes(b'gallery')
        self.state["gallery"] = reference(gallery)
        art = self.product / "原图.png"
        art.write_bytes(b'picture')
        for i in self.items:
            i.update({"source_path": str(art), "source_sha256": ld.digest(art)})
        self.cloud_and_mapping()
        old = self.publish()
        self.copy["groups"][0]["description"] = "Revised final."
        self.copy["version"] = 2
        self.state["copy"] = self.write_json("copy-v2.json", self.copy) | {"version": 2}
        real_atomic = ld.atomic_json
        def disconnect(path, value):
            if value.get("status") == "published":
                raise OSError("lost revision acknowledgement")
            real_atomic(path, value)
        with patch.object(ld, "atomic_json", side_effect=disconnect):
            with self.assertRaisesRegex(OSError, "lost revision"):
                self.publish()
        new = self.publish()
        self.assertEqual(old["path"], new["path"])
        self.assertNotEqual(old["sha256"], new["sha256"])
        archived = list((self.delivery / "其他相关资料").glob("旧版-*.xlsm"))
        self.assertEqual(len(archived), 1)
        self.assertEqual(ld.digest(archived[0]), old["sha256"])
        old_drafts = self.batch / "上架交付" / "工作底稿"
        old_drafts.mkdir(parents=True)
        shutil.copyfile(self.draft, old_drafts / "草稿-v1.xlsm")
        real_copy = ld.archive_copy
        def fail_one_file(file, checksum, folder, name=None):
            if name and name.endswith(".png"):
                raise OSError("test disconnected midway through organizing")
            return real_copy(file, checksum, folder, name)
        with patch.object(ld, "archive_copy", side_effect=fail_one_file):
            with self.assertRaisesRegex(OSError, "disconnected"):
                ld.organize_delivery(self.batch, self.state)
        files = ld.organize_delivery(self.batch, self.state)
        self.assertTrue((self.delivery / "其他相关资料" / "草稿-v1.xlsm").is_file())
        self.assertTrue(all(files.values()))
        self.assertTrue(all(Path(e["path"]).parent == self.delivery / kind for kind, entries in files.items() for e in entries))
        self.assertEqual(files, ld.organize_delivery(self.batch, self.state))
        self.assertEqual(files, ld.verify_organized(self.batch, self.state | {"organized": files}))
        Path(files["图片命名"][0]["path"]).write_bytes(b"changed outside plugin")
        with self.assertRaisesRegex(ValueError, "发生变化"):
            ld.verify_organized(self.batch, self.state | {"organized": files})
        self.assertTrue(art.is_file())
        self.assertEqual(len(list((self.product / "01_上架表").iterdir())), 1)


if __name__ == "__main__":
    unittest.main()
