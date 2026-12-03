import socket
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4, uuid5, UUID
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'htc-pod-production' / 'server'))

import production
import workbench as wb
import workbench_recovery as recovery


NAMESPACE = UUID('fecae800-9310-49de-b887-d897dcdb01e4')


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.batch = self.root / '批次结果' / 'B1'
        self.batch.mkdir(parents=True)
        self.request = str(uuid4())
        self.native_id = str(uuid5(NAMESPACE, self.request))
        self.art = self.batch / 'art.png'
        self.art.write_bytes(b'original artwork')
        self.output = self.batch / '套图交付' / '成品图'
        self.output.mkdir(parents=True)
        self.photo = self.output / 'sku1.jpg'
        self.photo.write_bytes(b'\xff\xd8\xffisolated test output')
        self.row = {'sku': 'SKU1', 'slot': 1, 'template_id': 't1', 'scene_id': 's1',
                    'source_path': str(self.art), 'relative_path': 'sku1.jpg', 'local_path': str(self.photo),
                    'sha256': production.digest(self.photo), 'url': 'https://images.example/img/abc', 'error': None}
        self.mapping = self.save('sku.json', {'items': [{'sku': 'SKU1', 'slot': 1, 'template_id': 't1',
            'scene_id': 's1', 'source_path': str(self.art), 'source_sha256': production.digest(self.art)}]})
        self.manifest = self.save('workbench.json', {'export': {'output': str(self.output)},
            'artworks': [{'sku': 'SKU1', 'path': str(self.art), 'sha256': production.digest(self.art)}]})
        self.plan = 'a' * 64
        self.state = {'schema_version': 3, 'product': self.root.name, 'workstation': socket.gethostname(),
                      'titles': {'image': 'image', 'listing': 'listing'}, 'pairing': {'phase': 'bound'},
                      'batch_id': 'B1', 'batch_dir': str(self.batch), 'product_dir': str(self.root), 'revision': 0,
                      'request_id': self.request, 'image_thread': 'image', 'workbench_batch_id': self.native_id,
                      'workbench_plan': production.reference(self.manifest) | {'plan_id': self.plan},
                      'mapping': production.reference(self.mapping) | {'images': 1}}
        self.save(production.STATE, self.state)

    def save(self, name, value):
        path = self.batch / name
        production.save(path, value)
        return path

    def ready(self):
        return {'schema_version': 1, 'batch_id': self.native_id, 'status': 'done', 'render': 'done',
                'upload': 'ready', 'image_count': 1, 'confirmed_count': 1, 'complete_count': 1,
                'failed_count': 0, 'ready_to_fill': True, 'results': [self.row.copy()]}

    def test_retry_uses_original_job_and_honors_deadline_after_reopening(self):
        progress = {'batch_id': self.native_id, 'status': 'interrupted', 'render': 'interrupted',
                    'upload': 'waiting', 'ready_to_fill': False}
        def native(name, args):
            if name == 'get_batch':
                return progress
            self.assertEqual((name, args), ('control_batch', {'batch_id': self.native_id, 'action': 'retry'}))
            return {'batch_id': self.native_id, 'ok': True}

        with patch.object(wb, 'call', side_effect=native) as service:
            first = wb.sync_cloud(str(self.batch))
            second = wb.sync_cloud(str(self.batch))
        self.assertEqual(first['workbench_progress']['status'], 'recovery_wait')
        self.assertGreater(second['workbench_progress']['retry_after_seconds'], 0)
        self.assertEqual([args.args[0] for args in service.call_args_list].count('control_batch'), 1)

    def test_queue_pause_and_active_upload_never_submit_or_retry(self):
        for status, render, upload in [('pending', 'pending', 'waiting'), ('delivery_stopped', 'done', 'paused'),
                                       ('uploading', 'done', 'retrying')]:
            with self.subTest(status=status), patch.object(wb, 'call', return_value={
                    'batch_id': self.native_id, 'status': status, 'render': render, 'upload': upload}) as service:
                wb.sync_cloud(str(self.batch))
                self.assertEqual([call.args[0] for call in service.call_args_list], ['get_batch'])

    def test_remote_poll_or_manifest_for_another_job_is_rejected(self):
        progress = self.ready() | {'batch_id': str(uuid4()), 'manifest_path': str(self.save('ok.json', self.ready()))}
        with patch.object(wb, 'call', return_value=progress):
            with self.assertRaisesRegex(ValueError, '批次'):
                wb.sync_cloud(str(self.batch))

    def test_native_rejects_swapped_scene_and_rendered_file_hash(self):
        for field, wrong in [('scene_id', 'another'), ('sha256', 'a' * 64)]:
            with self.subTest(field=field):
                manifest = self.ready()
                manifest['results'][0][field] = wrong
                path = self.save('result.json', manifest)
                with patch.object(wb, 'call', return_value=manifest | {'manifest_path': str(path)}):
                    with self.assertRaises(ValueError):
                        wb.sync_cloud(str(self.batch))

    def test_provenance_rejects_locally_written_complete_manifest(self):
        file = self.save('untested.json', self.ready())
        with self.assertRaisesRegex(ValueError, '回执|查询|证据'):
            wb.check_cloud_receipt(self.batch, self.state, file)

    def test_yuntu_checks_native_slots_and_digests_without_inventing_status(self):
        upload = str(uuid4())
        handoff = {'handoff_state': 'released', 'batch_id': self.native_id, 'image_count': 1,
                   'source_api_base': 'https://images.example', 'results': [self.row | {'url': None}]}
        manifest = {'schema_version': 1, 'batch_id': self.native_id, 'upload_id': upload, 'image_count': 1,
                    'confirmed_count': 1, 'ready_to_fill': True,
                    'results': [{**self.row, 'source': 'yuntu'}]}
        query = {'status': 'completed', 'batch_id': self.native_id, 'upload_id': upload, 'image_count': 1,
                 'confirmed_count': 1, 'ready_to_fill': True}
        wb.validate_yuntu(self.state, query, manifest, handoff)
        for row in [self.row | {'sha256': 'a' * 64, 'source': 'yuntu'},
                    self.row | {'source': 'taotu'}, self.row | {'source': 'yuntu', 'url': 'https://evil.test/img/a'}]:
            with self.assertRaises(ValueError):
                wb.validate_yuntu(self.state, query, manifest | {'results': [row]}, handoff)
        for bad_query in [query | {'confirmed_count': 0}, query | {'upload_id': str(uuid4())}]:
            with self.assertRaises(ValueError):
                wb.validate_yuntu(self.state, bad_query, manifest, handoff)

    def test_yuntu_rejects_swapped_url_even_with_matching_local_manifest_and_workbook(self):
        upload = str(uuid4())
        prepared = self.row | {'id':'1','url':None}
        with closing(sqlite3.connect(self.root / 'uploads.sqlite3')) as conn, conn:
            conn.executescript('CREATE TABLE jobs(id TEXT,batch_id TEXT,status TEXT,prepared TEXT);'
                               'CREATE TABLE requests(request_id TEXT,job_id TEXT);'
                               'CREATE TABLE receipts(job_id TEXT,row_id TEXT,url TEXT);')
            conn.execute('INSERT INTO jobs VALUES(?,?,?,?)',(upload,self.native_id,'completed',json.dumps([prepared])))
            conn.execute('INSERT INTO requests VALUES(?,?)',(self.request,upload))
            conn.execute('INSERT INTO receipts VALUES(?,?,?)',(upload,'1',self.row['url']))
        backup = {'request_id':self.request,'data_root':str(self.root)}
        manifest = {'upload_id':upload,'results':[self.row | {'source':'yuntu'}]}
        recovery._backup_links(backup,self.state,manifest)
        manifest['results'][0]['url']='https://images.example/img/wrong'
        with self.assertRaisesRegex(ValueError,'逐行回执'):
            recovery._backup_links(backup,self.state,manifest)

    def test_capability_failures_are_independent(self):
        native = {'workbench_version': '1.1.0', 'api_version': 1, 'data_root': str(self.root),
                  'tools': ['plan_batch', 'submit_batch', 'get_batch', 'control_batch']}
        with patch.object(wb, 'call', return_value=native), patch.object(wb, 'call_yuntu', side_effect=OSError('offline')):
            response = wb.check_capabilities()
        self.assertTrue(response['taotu']['available'])
        self.assertFalse(response['yuntu']['available'])

    def pending(self):
        self.state.pop('workbench_batch_id')
        self.state.pop('workbench_plan')
        self.save(production.STATE, self.state)
        origin = patch.object(wb, '_source_origin', return_value='https://images.example')
        origin.start()
        self.addCleanup(origin.stop)
        def manifest(directory, state, path):
            return production.artifact(directory, path, {'.json'})
        for module in [wb, production]:
            selected = patch.object(module, 'validate_manifest', side_effect=manifest)
            selected.start()
            self.addCleanup(selected.stop)

    def admission(self, api):
        with patch.object(wb, 'call', side_effect=api):
            return wb.submit_workbench(str(self.batch), str(self.manifest))

    def test_lost_accepted_submit_after_crash_only_replays_the_same_contract(self):
        self.pending()
        events = []
        requests = {}
        def api(name, args):
            events.append(name)
            if name == 'get_capabilities':
                return {'api_version': 1, 'data_root': str(self.root), 'tools': sorted(wb.TOOLS['taotu'])}
            if name == 'plan_batch':
                return {'image_count': 1, 'plan_id': self.plan}
            if name == 'get_batch':
                return {'batch_id': self.native_id, 'status': 'pending'}
            self.assertEqual((name, args), ('submit_batch', {'request_id': self.request, 'plan_id': self.plan}))
            if not requests:
                requests[self.request] = self.plan
                raise TimeoutError('lost after durable add')
            return {'batch_id': self.native_id, 'status': 'pending'}
        now = [1000.]
        with patch.object(wb.time, 'time', side_effect=lambda: now[0]):
            first = self.admission(api)
            self.assertEqual(first['workbench_progress']['status'], 'recovery_wait')
            self.assertEqual(self.admission(api)['workbench_progress']['status'], 'recovery_wait')
            self.manifest.unlink()
            now[0] += 12
            second = self.admission(api)
            self.assertEqual(self.admission(api)['workbench_batch_id'], self.native_id)
        self.assertEqual(second['workbench_batch_id'], self.native_id)
        self.assertEqual(events.count('plan_batch'), 1)
        self.assertEqual(events.count('submit_batch'), 2)
        self.assertEqual(len(requests), 1)

    def test_stale_plan_can_refresh_only_after_an_explicit_absent_batch_response(self):
        self.pending()
        new_plan = 'b' * 64
        submissions, plans = [], []
        absent = [False]
        def api(name, args):
            if name == 'get_capabilities':
                return {'api_version': 1, 'data_root': str(self.root), 'tools': sorted(wb.TOOLS['taotu'])}
            if name == 'plan_batch':
                plans.append(args)
                return {'image_count': 1, 'plan_id': new_plan if len(plans) > 1 else self.plan}
            if name == 'get_batch':
                if not absent[0]:
                    raise TimeoutError('reconciliation unknown')
                raise wb.RemoteError('找不到批次：' + self.native_id)
            self.assertEqual(name, 'submit_batch')
            submissions.append(args.copy())
            if args['plan_id'] == self.plan:
                raise wb.RemoteError('模板场景或文件已变化，请重新预检：x.psd')
            return {'batch_id': self.native_id}
        with patch.object(wb.time, 'time', return_value=1000):
            self.assertEqual(self.admission(api)['workbench_progress']['status'], 'recovery_wait')
        self.assertEqual(len(plans), 1)
        self.assertEqual(production.read(self.batch / production.STATE)['workbench_plan']['plan_id'], self.plan)
        absent[0] = True
        with patch.object(wb.time, 'time', return_value=1100):
            self.assertEqual(self.admission(api)['workbench_plan']['plan_id'], new_plan)
            self.assertEqual(self.admission(api)['workbench_batch_id'], self.native_id)
        self.assertEqual({r['request_id'] for r in submissions}, {self.request})

    def test_changed_link_in_existing_native_file_is_rejected_against_live_per_slot_query(self):
        real = self.ready()
        false = self.ready()
        false['results'][0]['url'] = 'https://images.example/img/other'
        filename = self.save('result.json', false)
        reply = {'batch_id': self.native_id, 'summary_only': True, 'ready_to_fill': True, 'image_count': 1,
                 'confirmed_count': 1, 'manifest_path': str(filename)}
        with patch.object(wb, 'call', side_effect=[reply, real | {'offset': 0, 'total': 1}]):
            with self.assertRaisesRegex(ValueError, '链接|图位'):
                wb.sync_cloud(str(self.batch))
        self.assertNotIn('cloud', production.status(str(self.batch)))
        self.save('result.json', real)
        with patch.object(wb, 'call', side_effect=[reply, real | {'offset': 0, 'total': 1}]):
            completed = wb.sync_cloud(str(self.batch))
        self.assertEqual(completed['cloud']['provider'], 'taotu')
        self.assertEqual(completed['cloud']['sha256'], production.digest(filename))

    def workbook(self, path, url):
        ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
        rel = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
        with ZipFile(path, 'w') as archive:
            archive.writestr('[Content_Types].xml', '<Types/>')
            archive.writestr('xl/workbook.xml', f'<workbook xmlns="{ns}" xmlns:r="{rel}"><sheets><sheet name="产品图片链接" r:id="r1"/></sheets></workbook>')
            archive.writestr('xl/_rels/workbook.xml.rels', f'<Relationships><Relationship Id="r1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/></Relationships>')
            def row(n, values):
                cells = ''.join(f'<c r="{c}{n}" t="inlineStr"><is><t>{v}</t></is></c>' for c, v in zip('AB', values))
                return f'<row r="{n}">{cells}</row>'
            archive.writestr('xl/worksheets/sheet1.xml', f'<worksheet xmlns="{ns}"><sheetData>'
                             + row(1, ['SKU', '图片1']) + row(2, ['SKU1', url]) + '</sheetData></worksheet>')

    def test_exclusive_takeover_recovers_lost_yuntu_submit_and_delivers_its_unmodified_json(self):
        scope = {'owner_id': 'mockup-psd', 'operator_id': 'mockup-psd', 'group_id': 'mockup-carousel'}
        source = SimpleNamespace(PSD_SCOPE=scope)
        job = {'cloudId': 'c' * 32, 'plan': {'explicit': {'rows': [
            {'sku': 'SKU1', 'slot': 1, 'template_id': 't1', 'scene_id': 's1', 'file': 'sku1.jpg', 'source': str(self.art)}]}}}
        source.queue_job = Mock(return_value=job)
        source.check_quiescent = Mock(return_value=('failed', 0))
        source.durable_results = Mock(return_value=[self.row | {'url': None}])
        self.state['workbench_plan'] = production.reference(self.manifest) | {'plan_id': self.plan}
        diary = recovery.Diary(self.batch, self.state)
        diary.update(data_root=str(self.root), last_recovery={'action': 'retry', 'detail': 'failed', 'batch_id': self.native_id},
                     native_upload={'reached': 0, 'count': 3, 'next': 5, 'restart_at': 2000})
        cap = {'schema_version': 1, 'workbench_version': '1.5.2', 'data_root': str(self.root), 'tools': sorted(wb.TOOLS['yuntu']),
               'service': {'api_base': 'https://images.example', 'reachable': True, 'upload_available': True},
               'account_scope': {'account': 'mockup-psd', 'group': 'mockup-carousel'}}
        upload = str(uuid4())
        accepted = {}
        calls = []
        def yuntu(name, args):
            calls.append((name, args))
            if name == 'get_capabilities':
                return cap
            if name == 'submit_upload':
                self.assertNotIn('upload', accepted)
                accepted.update(upload=upload, request=args['request_id'])
                raise ConnectionError('lost after commit')
            self.assertEqual(name, 'get_upload')
            if not accepted:
                raise wb.RemoteError('找不到此请求登记的本机云图任务')
            self.assertIn(args, [{'upload_id': upload}, {'request_id': accepted['request']}])
            return query
        manifest = {'schema_version': 1, 'batch_id': self.native_id, 'ready_to_fill': True, 'image_count': 1,
                    'upload_id': upload, 'confirmed_count': 1, 'results': [self.row | {'source': 'yuntu'}]}
        stem = self.output.parent / f'云图链接清单-{upload}'
        raw = stem.with_suffix('.json')
        production.save(raw, manifest)
        book = stem.with_suffix('.xlsx')
        self.workbook(book, self.row['url'])
        query = {k: v for k, v in manifest.items() if k not in ('schema_version', 'results')}
        query.update(status='completed', manifest_path=str(raw), workbook_path=str(book))
        def native(name, args):
            self.assertEqual(name, 'get_batch')
            if args.get('summary_only'):
                return {'batch_id': self.native_id, 'status': 'delivery_stopped', 'render': 'done', 'upload': 'failed', 'confirmed_count': 0}
            return {'batch_id': self.native_id, 'offset': 0, 'image_count': 1, 'results': [self.row | {'url': None}]}
        with patch.object(wb.time, 'time', return_value=1000), patch.object(recovery, '_source_helper', return_value=source), \
                patch.object(wb, '_source_origin', return_value='https://images.example'), patch.object(wb, 'call_yuntu', side_effect=yuntu):
            with patch.object(wb, 'call', side_effect=native):
                first = wb.sync_cloud(str(self.batch))
                self.assertEqual(first['workbench_progress']['status'], 'recovery_wait')
            with patch.object(wb, 'call', side_effect=AssertionError('original upload no longer owns this batch')):
                final = wb.sync_cloud(str(self.batch))
        self.assertEqual(final['cloud']['provider'], 'yuntu')
        self.assertEqual(final['cloud']['upload_id'], upload)
        self.assertTrue(Path(final['cloud']['workbook']['path']).is_file())
        self.assertEqual(Path(final['cloud']['path']).read_bytes(), raw.read_bytes())
        self.assertEqual(sum(name == 'submit_upload' for name, args in calls), 1)
        self.assertEqual(source.check_quiescent.call_count, 2)


if __name__ == '__main__':
    unittest.main()
