import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4, uuid5

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'htc-pod-production' / 'server'))
import production
import workbench


class LegacyRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.batch = self.root / 'product' / '批次结果' / 'prior'
        self.batch.mkdir(parents=True)
        self.db = self.root / 'workbench-data'
        (self.db / 'automation-plans').mkdir(parents=True)
        self.request, self.plan = str(uuid4()), 'a' * 64
        self.job_id = str(uuid5(workbench.BATCH_NAMESPACE, self.request))
        self.art = str(self.root / 'product' / 'first.png')
        self.out = self.batch / '套图交付' / '成品图'
        self.images = [{'template_id':'T', 'scene_id':'main', 'sku':'SKU01', 'slot':1,
                        'source':self.art, 'file':'SKU01/SKU01_01.jpg'}]
        self.native = {'output':str(self.out), 'settings':{'format':'jpg', 'quality':80,'ppi':72,'width':1000,'height':1000},
                       'templates':[{'id':'T','digest':'c' * 64}],
                       'cloud': {'localOutput':str(self.out)},
                       'explicit':{'mode':'cloud', 'rows':self.images, 'digests':{self.art:'e' * 64}}}
        self.queue = [{'id':self.job_id, 'status':'pending', 'images':1, 'output':str(self.out),
                       'contract':{'request_id':self.request,'plan_id':self.plan},'plan':self.native}]
        self.write(self.db / 'task-queue.json', self.queue)
        self.write(self.db / 'automation-plans' / (self.plan + '.json'),self.native)
        self.state = {'batch_dir':str(self.batch),'batch_id':'prior','request_id':self.request,'workstation':socket.gethostname(),
                      'legacy_reconcile':True,'legacy_review':{'original_request_id':self.request,
                      'workbench':{'data_root':str(self.db),'plan_id':self.plan}}}
        self.present = True

    def write(self, path, data):
        path.write_text(json.dumps(data),encoding='utf8')

    def rpc(self,name,args):
        if name == 'get_capabilities':
            return {'api_version':1,'data_root':str(self.db),'tools':sorted(workbench.TOOLS['taotu'])}
        self.assertEqual(name,'get_batch')
        self.assertEqual(args['batch_id'],self.job_id)
        if not self.present:
            raise workbench.RemoteError('找不到批次：' + self.job_id)
        base = {'batch_id':self.job_id,'image_count':1,'total':1,'status':'pending'}
        if args.get('summary_only'):
            return base
        if 'get-rows' in self.queue[0]:
            return self.queue[0]['get-rows']
        return base | {'offset':0,'results':[{'sku':'SKU01','slot':1,'template_id':'T','scene_id':'main',
                                              'source_path':self.art,'relative_path':'SKU01/SKU01_01.jpg'}]}

    def recover(self, **data):
        import legacy_recovery
        with patch.object(workbench,'call',side_effect=self.rpc):
            legacy_recovery.recover(self.batch,self.state,data)

    def test_reconnects_existing_job_from_old_request_without_creating_or_claiming_approval(self):
        self.recover()
        self.assertEqual(self.state['workbench_batch_id'],self.job_id)
        self.assertEqual(self.state['workbench_plan']['plan_id'],self.plan)
        self.assertNotIn('legacy_reconcile',self.state)
        self.assertNotIn('approval',self.state)
        self.assertNotIn('mapping',self.state)
        mapping=production.read(Path(self.state['legacy_native_mapping']['path']))['items']
        self.assertEqual((mapping[0]['source_sha256'],mapping[0]['sku']),('e'*64,'SKU01'))

    def test_job_id_without_original_request_recovers_contract_without_changing_chat_identity(self):
        self.state['request_id']=str(uuid4())
        self.state['legacy_source']={'path':str(self.batch/'批次记录.json')}
        self.write(self.batch/'批次记录.json',{'workbenchJob':{'batch_id':self.job_id}})
        self.state['legacy_source']['sha256']=production.digest(self.batch/'批次记录.json')
        self.state['legacy_review'].pop('original_request_id')
        self.state['workbench_batch_id']=self.job_id
        session_id=self.state['request_id']
        self.recover()
        self.assertEqual(self.state['request_id'],session_id)
        self.assertEqual(self.state['workbench_request_id'],self.request)

    def test_confirmed_absent_can_continue_original_request_but_conflicts_or_outages_do_not_clear_gate(self):
        self.present=False
        with self.assertRaisesRegex(ValueError,'队列|冲突|不一致'):
            self.recover()
        self.assertTrue(self.state['legacy_reconcile'])
        self.write(self.db/'task-queue.json',[])
        self.recover()
        self.assertNotIn('legacy_reconcile',self.state)
        self.assertNotIn('workbench_batch_id',self.state)
        self.assertEqual(workbench.request_for(self.state),self.request)

    def test_foreign_output_and_foreign_page_cannot_rebind(self):
        self.queue[0]['plan']['output']=str(self.root/'another'/'output')
        self.queue[0]['plan']['cloud']['localOutput']=self.queue[0]['plan']['output']
        self.write(self.db/'task-queue.json',self.queue)
        with self.assertRaisesRegex(ValueError,'目录|其他批次'):
            self.recover()
        self.assertTrue(self.state['legacy_reconcile'])
        self.queue[0]['plan']['output']=self.queue[0]['plan']['cloud']['localOutput']=str(self.out)
        self.write(self.db/'task-queue.json',self.queue)
        self.queue[0]['get-rows']={'batch_id':self.job_id,'image_count':1,'total':1,'offset':0,'results':[
            {'sku':'OTHER','slot':1,'template_id':'T','scene_id':'main','relative_path':'SKU01/SKU01_01.jpg','source_path':self.art}]}
        with self.assertRaisesRegex(ValueError,'SKU|图位|明细'):
            self.recover()
        self.assertNotIn('workbench_batch_id',self.state)

    def test_fill_workbook_positions_keeps_original_request_skus_scenes_and_input_bytes(self):
        from legacy_recovery import match_mapping
        self.recover()
        rows = production.read(Path(self.state['legacy_native_mapping']['path']))['items']
        rows[0].update(sheet='Template', cell='K7', variant='one')
        match_mapping(self.batch,self.state,rows)
        for name, other in [('sku','NEW'),('scene_id','another'),('source_sha256','0'*64)]:
            with self.subTest(name=name), self.assertRaisesRegex(ValueError,'原|印花|场景'):
                match_mapping(self.batch,self.state,[rows[0] | {name:other}])

    def test_outage_or_changed_database_never_grants_permission_to_submit(self):
        import legacy_recovery
        self.state['legacy_review']['workbench']['data_root']=str(self.root/'another-store')
        with self.assertRaisesRegex(ValueError,'其他数据目录'):
            self.recover()
        self.state['legacy_review']['workbench']['data_root']=str(self.db)
        with patch.object(workbench,'call',side_effect=TimeoutError('offline')), self.assertRaises(TimeoutError):
            legacy_recovery.recover(self.batch,self.state,{})
        self.assertTrue(self.state['legacy_reconcile'])
        self.assertNotIn('workbench_batch_id', self.state)

    def test_public_event_rejoins_and_polls_the_admitted_job_while_listing_mapping_is_prepared(self):
        self.state.update(schema_version=3, product='product', product_dir=str(self.batch.parent.parent),
                          revision=0, image_thread='image', listing_thread='listing', listing_started=True,
                          listing_reservation='legacy-pair',
                          titles={'image':'image','listing':'listing'}, pairing={'phase':'bound'})
        self.write(self.batch / production.STATE,self.state)
        with patch.object(workbench,'call',side_effect=self.rpc):
            updated = production.record(str(self.batch),'legacy_recovered',{'image_thread':'image'})
        self.assertIn('poll_workbench', updated['next_by_role']['image'])
        self.assertNotIn('submit_workbench', updated['next_by_role']['image'])
        self.assertIn('prepare_listing', updated['next_by_role']['listing'])
        self.assertEqual(updated['workbench_submit_intent']['request_id'],self.request)
