import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import unittest
from zipfile import ZipFile
from io import BytesIO

import pymupdf as fitz
from openpyxl import Workbook, load_workbook
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fulfillment
import print_library
import workbooks


class FulfillmentTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "印花库").mkdir()
        self.art = self.root / "approved"
        self.art.mkdir()
        for sku in ("C-001", "C-002", "C-003"):
            image = Image.new("RGBA", (230, 120), (127, 20, 30, 255))
            image.putpixel((0, 0), (0, 0, 0, 0))
            image.save(self.art / f"{sku}.png")
        self.worker = self.root / "worker.jsx"
        self.worker.write_text("#target photoshop\n", encoding="utf-8")

    def test_source_main_image_can_produce_transparent_art_without_an_extra_input(self):
        source = self.root / 'main.jpg'
        result = self.root / 'art.png'
        image = Image.new('RGB', (200, 200), 'white')
        drawer = ImageDraw.Draw(image)
        drawer.rectangle((40, 40, 160, 160), fill='red')
        drawer.rectangle((75, 75, 125, 125), fill='white')
        image.save(source, quality=95)
        fulfillment.print_art(source, result, extract=True)
        with Image.open(result) as artwork:
            self.assertEqual(artwork.size, (1000, 1000))
            self.assertEqual(artwork.getpixel((0, 0))[3], 0)
            self.assertEqual(artwork.getpixel((500, 500)), (255, 255, 255, 255))

    def package(self, number, records):
        package = self.root / f"erp{number}"
        package.mkdir()
        manifest = {"schemaVersion": 1, "date": "2026-11-27", "batches": [{"number": number, "rows": []}]}
        workbook = Workbook()
        workbook.active.title = "拣货明细"
        workbook.active.append(fulfillment.HEADERS)
        for transfer, sku, code, units, factory, process, review, eight in records:
            directory = package / factory
            (directory / "标签").mkdir(parents=True, exist_ok=True)
            with fitz.open() as pdf:
                for _ in range(units):
                    pdf.new_page().insert_text((30, 40), code)
                pdf.save(directory / "标签" / f"{code}.pdf")
            (directory / "产品主图").mkdir(exist_ok=True)
            (directory / "产品主图" / f"{sku}.png").write_bytes((self.art / f"{sku}.png").read_bytes())
            manifest["batches"][0]["rows"].append(dict(transferId=transfer, sku=sku, fnsku=code, units=units))
            workbook.active.append([number, transfer, sku, code, units, factory, process, review or None, "陶瓷", None, None, 3, None, None, None, eight])
        (package / "批次说明.json").write_text(json.dumps(manifest), encoding="utf-8")
        workbook.save(package / "拣货明细.xlsx")
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "订单明细"
        sheet["A1"] = "旧数据"
        sheet["A2"] = "包装说明"
        sheet["H3"] = "数量总计"
        sheet["A4"], sheet["E4"], sheet["F4"], sheet["G4"], sheet["H4"], sheet["I4"] = "序号", "主图效果", "图片", "货号/亚马逊sku", "产品条形码/FNSKU", "采购数量"
        sheet["A5"] = 1
        sheet["C16"] = '=SUMIFS($I$5:$I$14,$B$5:$B$14,"陶瓷")'
        sheet["J16"] = "保留说明"
        sheet.merge_cells("J16:M32")
        workbook.create_sheet("亚马逊操作流程")["A1"] = "保留"
        workbook.create_sheet("原始订单").append(["Product title", "SKU", "FNSKU", "Transfer Id", "Units"])
        workbook.save(package / "高璐工厂" / "备货单.xlsx")
        eight = package / "8点半"
        eight.mkdir()
        workbook = Workbook()
        workbook.active.title = "订单"
        workbook.active["A1"], workbook.active["C1"], workbook.active["D1"] = "店铺订单号", "SKU", "数量"
        workbook.active["A2"], workbook.active["I2"] = "旧订单号", "固定收货组"
        workbook.create_sheet("填写说明")["A1"] = "保留说明"
        workbook.save(eight / "八点半.xlsx")
        return package

    def stage(self, package, run, previous=None, factory_overrides=None, artwork=None, library=None):
        return fulfillment.stage(argparse.Namespace(
            package=[package], run=run, previous_run=previous, artwork=[self.art] if artwork is None else artwork,
            worker=self.worker, factory_overrides=factory_overrides, template=[],
            library_root=library or self.root / "印花库",
        ))

    def layout_receipt(self, run, batch, transparent=True, color=(255, 0, 0)):
        layout = run / "_local" / "排版" / batch
        result = layout / "成品" / "排版_01_1张_300ppi.png"
        image = Image.new("RGBA" if transparent else "RGB", (6732, 3307))
        image.putpixel((100, 100), (*color, 255) if transparent else color)
        image.save(result, dpi=(300, 300))
        fulfillment.write_json(layout / "result.json", {"success": True, "completed": [0]})
        return result

    def test_heat_transfer_uses_only_png_and_reuses_a_previous_layout(self):
        first_package = self.package(1, [("transfer-1", "C-001", "X01", 1, "高璐工厂", "烫画", "", False)])
        second_package = self.package(2, [("transfer-2", "C-002", "X02", 1, "高璐工厂", "烫画", "", False)])
        first, second = self.root / "first", self.root / "second"
        self.stage(first_package, first)
        job = first / "_local" / "排版" / "第一批" / "job.jsx"
        self.assertIn('"savePsd": false', job.read_text(encoding="ascii"))
        print_png = self.layout_receipt(first, "第一批")
        print_png.with_suffix(".psd").write_bytes(b"old layout")

        self.stage(second_package, second, first)
        reused = second / "_local" / "排版" / "第一批" / "成品" / print_png.name
        self.assertEqual(print_png.read_bytes(), reused.read_bytes())
        self.assertFalse(reused.with_suffix(".psd").exists())
        self.layout_receipt(second, "第二批", color=(0, 0, 255))
        daily = second / "交付" / "烫画" / "当日汇总" / "烫画排版"
        daily.mkdir(parents=True)
        (daily / f"第一批_{print_png.name}").write_bytes(print_png.read_bytes())
        stale = second / "交付" / "烫画" / "第一批" / "烫画排版" / "旧文件.psd"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_bytes(b"old delivery")
        with ZipFile(fulfillment.finalize(second)) as archive:
            layouts = [name for name in archive.namelist() if "/当日汇总/烫画排版/" in name and not name.endswith("/")]
            self.assertEqual(["烫画/当日汇总/烫画排版/当日汇总_烫画整版_300ppi.png"], layouts)
            with Image.open(BytesIO(archive.read(layouts[0]))) as merged:
                self.assertEqual((6732, 3307 * 2 + 118), merged.size)
                self.assertEqual((300, 300), tuple(round(value) for value in merged.info["dpi"]))
                self.assertEqual((255, 0, 0, 255), merged.getpixel((100, 100)))
                self.assertEqual((0, 0, 0, 0), merged.getpixel((100, 3307)))
                self.assertEqual((0, 0, 255, 255), merged.getpixel((100, 3307 + 118 + 100)))
            self.assertFalse(any(name.lower().endswith(".psd") for name in archive.namelist()))

    def test_heat_transfer_rejects_an_opaque_layout(self):
        package = self.package(1, [("transfer-1", "C-001", "X01", 1, "高璐工厂", "烫画", "", False)])
        run = self.root / "opaque"
        self.stage(package, run)
        self.layout_receipt(run, "第一批", transparent=False)
        with self.assertRaisesRegex(ValueError, "透明背景"):
            fulfillment.finalize(run)

    def test_followup_preserves_first_batch_and_blocks_pending_ids(self):
        one = self.package(1, [("123:456:000001", "C-002", "X01", 2, "高璐工厂", "水晶标", "", False)])
        two = self.package(2, [
            ("123:456:000002", "C-002", "X02", 1, "高璐工厂", "水晶标", "跨工厂", False),
            ("123:456:000003", "C-003", "X03", 1, "高璐工厂", "UV", "", True),
        ])
        first, second = self.root / "run1", self.root / "run2"
        self.stage(one, first)
        state_path = first / "_local" / "run.json"
        legacy = fulfillment.read_json(state_path)
        legacy.pop("printNamingVersion", None)
        legacy["units"][0]["names"] = ["1.png", "2.png"]
        fulfillment.write_json(state_path, legacy)
        self.stage(two, second, first)
        delivery = second / "交付"
        self.assertEqual(
            ["C-002-2.png", "C-002-3.png", "C-002.png"],
            sorted(p.name for p in (delivery / "水晶标" / "当日汇总").glob("*.png")),
        )
        self.assertEqual(
            (first / legacy["units"][0]["path"]).read_bytes(),
            (delivery / "水晶标" / "第一批" / "C-002.png").read_bytes(),
        )
        with Image.open(delivery / "水晶标" / "第二批" / "C-002-3.png") as image:
            self.assertEqual(("RGBA", (1000, 1000), 0), (image.mode, image.size, image.getpixel((0, 0))[3]))
        factory = delivery / "高璐工厂" / "当日汇总"
        self.assertEqual(["123:456:000001", "123:456:000003"], next(factory.glob("*.txt")).read_text(encoding="utf-8").splitlines())
        with fitz.open(next(factory.glob("*.pdf"))) as pdf:
            self.assertEqual(["X01", "X01", "X02", "X03"], [p.get_text().strip() for p in pdf])
        with ZipFile(next(factory.glob("*.xlsx"))) as book:
            self.assertIn("xl/cellimages.xml", book.namelist())
            sheet_xml = book.read("xl/worksheets/sheet1.xml")
            self.assertIn(b'DISPIMG', sheet_xml)
            self.assertIn(b'r="E5"', sheet_xml)
            self.assertIn(b'r="F5"', sheet_xml)
        self.assertTrue((delivery / "待核对" / "当日汇总" / "待核对.csv").is_file())
        eight = load_workbook(next((delivery / "8点半" / "当日汇总").glob("*.xlsx")))
        self.assertEqual(["订单", "填写说明"], eight.sheetnames)
        self.assertEqual(("20261127HUC", "C-003", 1, "固定收货组"), tuple(eight.active[c].value for c in ("A2", "C2", "D2", "I2")))
        archive = fulfillment.finalize(second)
        with ZipFile(archive) as exported:
            self.assertEqual(set(fulfillment.DELIVERY) | {"待核对"}, {n.split("/")[0] for n in exported.namelist()})
            self.assertFalse(any("拣货明细" in n for n in exported.namelist()))

    def test_eight_prints_one_file_per_sku_in_each_batch_and_daily_total(self):
        one = self.package(1, [("first-id", "C-001", "X01", 2, "高璐工厂", "UV", "", True)])
        two = self.package(2, [
            ("second-id", "C-001", "X02", 3, "高璐工厂", "UV", "", True),
            ("third-id", "C-002", "X03", 1, "高璐工厂", "帆布画", "", True),
        ])
        first, second = self.root / "first", self.root / "second"
        self.stage(one, first)
        self.stage(two, second, first)
        expectations = {
            "第一批": ({"C-001.png"}, {"C-001": 2}),
            "第二批": ({"C-001.png", "C-002.png"}, {"C-001": 3, "C-002": 1}),
            "当日汇总": ({"C-001.png", "C-002.png"}, {"C-001": 5, "C-002": 1}),
        }
        for group, (names, units) in expectations.items():
            with self.subTest(group=group):
                folder = second / "交付" / "8点半" / group
                self.assertEqual(names, {file.name for file in (folder / "八点半印花").glob("*.png")})
                workbook = load_workbook(next(folder.glob("*.xlsx")), read_only=True)
                try:
                    totals = {}
                    for sku, quantity in workbook["订单"].iter_rows(min_row=2, min_col=3, max_col=4, values_only=True):
                        totals[sku] = totals.get(sku, 0) + quantity
                    self.assertEqual(units, totals)
                finally:
                    workbook.close()

    def test_library_archives_only_after_approval_and_reuses_matching_source(self):
        package = self.package(1, [("first-id", "C-001", "F01", 2, "高璐工厂", "水晶标", "", False)])
        first = self.root / "first"
        library = self.root / "印花库"
        self.stage(package, first, artwork=[])
        archived = library / "水晶标" / "C-001.png"
        self.assertFalse(archived.exists())
        fulfillment.finalize(first)
        self.assertFalse(archived.exists())
        fulfillment.finalize(first, approve_art=True)
        self.assertTrue(archived.is_file())
        with patch.object(fulfillment, "print_art", side_effect=AssertionError("reviewed image should be reused")):
            self.stage(package, self.root / "cached", artwork=[])
        changed = package / "高璐工厂" / "产品主图" / "C-001.png"
        changed.write_bytes((self.art / "C-002.png").read_bytes() + b"new source")
        self.stage(package, self.root / "recomputed", artwork=[])
        state = fulfillment.read_json(self.root / "recomputed" / "_local" / "run.json")
        self.assertEqual("auto", state["units"][0]["art"]["origin"])
        second_library = self.root / "补传印花库"
        self.assertEqual(1, fulfillment.seed_run(first, second_library, False))
        self.assertTrue((second_library / "水晶标" / "C-001.png").is_file())

    def test_unavailable_library_does_not_block_local_delivery(self):
        package = self.package(1, [("first-id", "C-001", "F01", 1, "高璐工厂", "水晶标", "", False)])
        invalid_root = self.root / "not-a-directory"
        invalid_root.write_text("fixture", encoding="ascii")
        run = self.root / "first"
        with patch("sys.stderr") as stderr:
            self.stage(package, run, artwork=[], library=invalid_root)
            self.assertTrue(fulfillment.finalize(run, approve_art=True).is_file())
        self.assertIn("印花库", str(stderr.write.call_args_list))
        self.assertIn("按本地源图继续出单", str(stderr.write.call_args_list))
        self.assertIn("本地交付 ZIP 已保留", str(stderr.write.call_args_list))

    def test_historical_seed_without_source_cannot_override_or_be_reused_as_verified(self):
        package = self.package(1, [("first-id", "C-001", "F01", 1, "高璐工厂", "水晶标", "", False)])
        print_path = self.root / "approved.png"
        fulfillment.print_art(self.art / "C-001.png", print_path)
        library = self.root / "印花库"
        saved = fulfillment.seed_art(library, "水晶标", "C-001", print_path)
        self.assertTrue(saved.is_file())
        run = self.root / "historical"
        self.stage(package, run, artwork=[])
        state = fulfillment.read_json(run / "_local" / "run.json")
        self.assertEqual("auto", state["units"][0]["art"]["origin"])
        fulfillment.finalize(run, approve_art=True)
        canonical = library / "水晶标" / "C-001.png"
        verified = canonical.read_bytes()
        fulfillment.seed_art(library, "水晶标", "C-001", print_path)
        self.assertEqual(verified, canonical.read_bytes())

    def test_parallel_seeds_keep_both_verified_source_versions(self):
        library = self.root / "印花库"
        variants = []
        for number, color in enumerate(("orange", "purple"), 1):
            raw = self.root / f"source{number}.png"
            png = self.root / f"print{number}.png"
            image = Image.new("RGBA", (1000, 1000))
            image.paste(color, (10, 10, 990, 990))
            image.save(raw)
            fulfillment.print_art(raw, png)
            variants.append((raw, png))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(fulfillment.seed_art, library, "UV", "C-001", png, raw)
                       for raw, png in variants]
            for result in results:
                self.assertTrue(result.result().is_file())
        cache = print_library.PrintLibrary(library)
        for raw, expected in variants:
            output = expected.with_suffix(".cache.png")
            self.assertTrue(cache.locate("UV", "C-001", print_library.file_hash(raw), output))
            with Image.open(expected) as source, Image.open(output) as restored:
                self.assertEqual(source.tobytes(), restored.tobytes())
        self.assertFalse(list(library.rglob("*.tmp")))

    def test_confirmed_factory_uses_exact_official_label_pages(self):
        one = self.package(1, [
            ("123:456:000001", "C-001", "X01", 1, "高璐工厂", "水晶标", "跨工厂", False),
            ("123:456:000002", "C-002", "X01", 1, "高璐工厂", "水晶标", "", False),
        ])
        label = one / "高璐工厂" / "标签" / "X01.pdf"
        with fitz.open() as pdf:
            pdf.new_page().insert_text((30, 40), "KEEP")
            pdf.new_page().insert_text((30, 40), "MOVE")
            label.write_bytes(pdf.tobytes())
        manifest_path = one / "批次说明.json"
        manifest = fulfillment.read_json(manifest_path)
        for index, row in enumerate(manifest["batches"][0]["rows"]):
            row["labelPath"] = "高璐工厂/标签/X01.pdf"
            row["labelPages"] = [1 - index]
        fulfillment.write_json(manifest_path, manifest)
        wang = one / "王总工厂"
        wang.mkdir()
        (wang / "备货单.xlsx").write_bytes((one / "高璐工厂" / "备货单.xlsx").read_bytes())
        override = self.root / "confirmed.json"
        fulfillment.write_json(override, [{
            "transferId": "123:456:000001", "sku": "C-001", "fnsku": "X01", "factory": "王总工厂",
        }])
        run = self.root / "corrected"
        self.stage(one, run, factory_overrides=override)
        for factory, expected, pack, sku in (
            ("高璐工厂", "KEEP", "123:456:000002\n", "C-002"), ("王总工厂", "MOVE", "", "C-001")
        ):
            final = run / "交付" / factory / "当日汇总"
            with fitz.open(next(final.glob("*.pdf"))) as document:
                self.assertEqual([expected], [page.get_text().strip() for page in document])
            self.assertEqual(pack, next(final.glob("*.txt")).read_text(encoding="utf-8"))
            book = load_workbook(next(final.glob("*.xlsx")))
            self.assertEqual(sku, book.active["G5"].value)
            self.assertTrue(book.active["F5"].value.startswith("=_xlfn.DISPIMG"))

    def test_shishi_keeps_native_image_and_mixed_price_formulas(self):
        template = self.root / "shishi.xlsx"
        book = Workbook()
        sheet = book.active
        sheet.title = "画芯订单"
        sheet["A1"] = "旧数据"
        sheet["B3"] = "合计总价"
        sheet["J4"] = 7.2
        sheet["B5"] = "总价"
        sheet["B6"] = "总张数"
        sheet["J7"] = 1
        sheet["J8"] = "内绷框1624cm"
        sheet["J9"] = "=SUM(J10:J130)"
        sheet.merge_cells("A1:F1")
        book.create_sheet("操作说明")["A1"] = "模板说明"
        book.save(template)
        deliverable = self.root / "shishi-output.xlsx"
        lines = [
            SimpleNamespace(sku="C-001", fnsku="X01", units=2, price=7.2,
                            quantity_column="", work_image=self.art / "C-001.png", product_image=None),
            SimpleNamespace(sku="C-002", fnsku="X02", units=1, price=None,
                            quantity_column="", work_image=self.art / "C-002.png", product_image=None),
        ]
        workbooks.factory_order(template, deliverable, "石狮工厂", "2026-11-27", lines)
        result = load_workbook(deliverable)
        self.assertEqual(["画芯订单", "操作说明"], result.sheetnames)
        self.assertEqual(["A1:F1"], [str(ref) for ref in result.active.merged_cells.ranges])
        self.assertEqual(("C-001", 2, "C-002", 1), tuple(result.active[cell].value
                         for cell in ("C10", "J10", "C11", "J11")))
        self.assertEqual(7.2, result.active["J4"].value)
        self.assertEqual('=SUM(J10)*7.2+IF(J4="",0,(J9-SUM(J10))*J4)', result.active["J5"].value)
        self.assertEqual("=SUM(E5:J5)", result.active["C3"].value)
        self.assertTrue(result.active["B10"].value.startswith("=_xlfn.DISPIMG"))

    def test_shishi_holds_missing_price_or_uses_operator_config(self):
        template = self.root / "shishi-blank.xlsx"
        book = Workbook()
        book.active.title = "画芯订单"
        for row in (1, 3, 4, 5, 6, 9):
            book.active[f"A{row}"] = "模板"
        book.active["J7"] = 1
        book.save(template)
        book.close()
        rate_file = self.root / "operator-prices.json"
        rate_file.write_text('{"J": 7.2}', encoding="utf-8")
        lines = [SimpleNamespace(sku="C-001", fnsku="X01", units=2, price=None,
                                 quantity_column="J", work_image=self.art / "C-001.png", product_image=None)]
        for config, expected in (("", None), (str(rate_file), 7.2)):
            output = self.root / "revised.xlsx"
            with patch.dict("os.environ", {"SELLER_FLEX_SHISHI_PRICES": config}):
                workbooks.factory_order(template, output, "石狮工厂", "2026-11-27", lines)
            with output.open("rb") as handle:
                result = load_workbook(handle)
                self.assertEqual(expected, result.active["J4"].value)
                self.assertEqual(expected is None, "待补单价" in result.active["C3"].value)
                result.close()

    def test_library_has_no_bundled_location(self):
        with patch.dict("os.environ", {"SELLER_FLEX_LIBRARY_ROOT": ""}):
            library = print_library.PrintLibrary()
            self.assertIsNone(library.root)
            self.assertFalse(library.locate("UV", "C-001", "0" * 64, self.root / "out.png"))
        with patch.dict("os.environ", {"SELLER_FLEX_LIBRARY_ROOT": str(self.root)}):
            self.assertEqual(self.root, print_library.PrintLibrary().root)

    def test_triptych_3040_produces_three_orders_and_three_art_files(self):
        package = self.package(1, [("one-set", "C-001", "X01", 2, "高璐工厂", "帆布画", "", True)])
        picklist = package / "拣货明细.xlsx"
        with picklist.open("rb") as source:
            book = load_workbook(source)
        book.active["I2"] = "三联帆布画3040"
        book.save(picklist)
        book.close()
        for number in (1, 2, 3):
            (self.art / f"C-001-{number}.png").write_bytes((self.art / "C-001.png").read_bytes())
        run = self.root / "production"
        self.stage(package, run)
        eight = run / "交付" / "8点半" / "当日汇总"
        expected = [f"C-001-{number}" for number in (1, 2, 3)]
        self.assertEqual([SKU + ".png" for SKU in expected], sorted(p.name for p in (eight / "八点半印花").glob("*.png")))
        with next(eight.glob("*.xlsx")).open("rb") as source:
            book = load_workbook(source)
            data = list(book["订单"].iter_rows(min_row=2, max_col=4, values_only=True))
            self.assertEqual(expected, [r[2] for r in data])
            self.assertEqual([2, 2, 2], [r[3] for r in data])
            self.assertEqual(3, len({r[0] for r in data}))
            book.close()
        high = run / "交付" / "高璐工厂" / "当日汇总"
        with next(high.glob("*.xlsx")).open("rb") as source:
            book = load_workbook(source)
            self.assertEqual(expected, [book["订单明细"][f"G{i}"].value for i in (5, 6, 7)])
            self.assertEqual("C-001", book["原始订单"]["B2"].value)
            book.close()
        self.assertEqual(["one-set"], next(high.glob("*.txt")).read_text(encoding="utf-8").splitlines())

    def test_frame_workflow_ignores_old_library_art_without_frame_rule(self):
        package = self.package(1, [("framed", "C-001", "X01", 1, "高璐工厂", "UV", "", True)])
        picklist = package / "拣货明细.xlsx"
        with picklist.open("rb") as source:
            book = load_workbook(source)
        book.active["I2"] = "多框画"
        book.save(picklist)
        book.close()
        source = package / "高璐工厂" / "产品主图" / "C-001.png"
        art = self.root / "validated.png"
        fulfillment.print_art(source, art)
        library = self.root / "印花库"
        print_library.PrintLibrary(library).store("UV", "C-001", art, print_library.file_hash(source))
        first = self.root / "held"
        self.stage(package, first, artwork=[])
        self.assertTrue((first / "交付" / "待核对" / "当日汇总" / "待核对.csv").is_file())
        second = self.root / "approved-frame"
        self.stage(package, second)
        fulfillment.finalize(second)
        third = self.root / "reused-frame"
        self.stage(package, third, artwork=[])
        self.assertTrue((third / "交付" / "8点半" / "当日汇总" / "八点半印花" / "C-001.png").is_file())


if __name__ == "__main__":
    unittest.main()
