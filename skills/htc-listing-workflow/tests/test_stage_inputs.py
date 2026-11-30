from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from input_gate import validate_request


class StageInputsTests(unittest.TestCase):
    def test_sku_stage_can_start_before_title_and_sample_are_ready(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            root = Path(directory)
            request = dict(schema_version='htc-listing-v1', mode='single', start_sku='SKU001',
                           source_dir=str(root), listing_workbook=str(root / 'missing.xlsx'))
            self.assertTrue(validate_request(request, True, stage='sku')['valid'])
            self.assertFalse(validate_request(request, True)['valid'])

    def test_sku_stage_rejects_unknown_first_sku_and_missing_grouping(self):
        request = dict(schema_version='htc-listing-v1', mode='parent-child', start_sku='SKU', source_dir='印花')
        result = validate_request(request, stage='sku')
        self.assertFalse(result['valid'])
        self.assertIn('grouping', result['missing'])
        self.assertTrue(any('digits' in item for item in result['errors']))

    def test_sku_stage_checks_real_group_files(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as directory:
            root = Path(directory)
            group = root / '001'
            group.mkdir()
            (group / 'parent.png').touch()
            request = dict(schema_version='htc-listing-v1', mode='parent-child', start_sku='SKU001', source_dir=str(root),
                           grouping={'unit': '每个编号文件夹一组', 'sale_mode': '子体单幅售卖',
                                     'parent_file': 'parent.png', 'children': [{'file': 'left.png', 'suffix':'-A'}]})
            self.assertFalse(validate_request(request, True, stage='sku')['valid'])
            (group / 'left.png').touch()
            self.assertTrue(validate_request(request, True, stage='sku')['valid'])
