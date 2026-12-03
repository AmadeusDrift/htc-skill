"""Reconcile an older batch against its original, read-only native queue and plan."""
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid5

from artifacts import artifact, digest, read, reference, require
from production import save
import workbench
from workbench_recovery import Diary, HANDOFF, SHA, _indexed


def _one(label, values):
    distinct = {value for value in values if isinstance(value, str) and value.strip()}
    require(len(distinct) <= 1, f'历史{label}记录相互冲突，须核对原批次')
    return next(iter(distinct), None)


def _inside(path, directory):
    if not isinstance(path, str) or not Path(path).is_absolute():
        return False
    absolute = Path(path).resolve()
    return directory in absolute.parents


def _identities(directory, state):
    review = state.get('legacy_review', {})
    old = {}
    if ref := state.get('legacy_source'):
        file = artifact(directory, ref['path'], {'.json'})
        require(digest(file) == ref['sha256'], '原历史批次记录已变化，请核对其原件')
        old = read(file)
    info = [review.get('workbench'), old, old.get('taotu'), old.get('workbench'), old.get('workbenchJob')]
    info = [doc for doc in info if isinstance(doc, dict)]
    ledger_file = directory / '套图交付' / HANDOFF
    ledger = read(ledger_file) if ledger_file.is_file() else {}
    if ledger:
        require(_inside(ledger.get('output_root'), directory), '旧云图交接清单来自其他批次目录')
    native = [doc for doc in info if doc is not old]
    request = _one('原套图请求号', [state.get('workbench_request_id'), ledger.get('source_request_id'),
                   old.get('source_request_id'), *[doc.get(k) for doc in native
                   for k in ('request_id', 'requestId', 'source_request_id')]])
    if not request:
        request = _one('原套图请求号', [review.get('original_request_id'), old.get('request_id'), old.get('requestId'),
                       state.get('request_id') if not state.get('legacy_source') else None])
    job = _one('原工作台批次号', [state.get('workbench_batch_id'), ledger.get('batch_id'),
               *[doc.get(k) for doc in native for k in ('batch_id', 'batchId','job_id','jobId')],
               old.get('workbench_batch_id'), old.get('workbenchBatchId')])
    plan = _one('原预检计划', [state.get('workbench_plan', {}).get('plan_id'), ledger.get('plan_id'),
                *[doc.get(k) for doc in info for k in ('plan_id','planId')]])
    roots = [doc.get(k) for doc in info for k in ('data_root', 'dataRoot', 'source_data_root')]
    roots += [ledger.get('source_data_root'), Diary(directory, state).data.get('data_root')]
    roots = {Path(p).resolve() for p in roots if isinstance(p, str) and Path(p).is_absolute()}
    require(len(roots) <= 1, '历史记录指向多个原工作台数据目录')
    require(not plan or SHA.fullmatch(plan), '原工作台预检号格式无效')
    return request, job, plan, next(iter(roots), None)


def _read_pages(ident, plan, total):
    expected = _indexed(plan['explicit']['rows'])
    require(len(expected) == total, '持久计划与原工作台的图数不符')
    seen = set()
    while len(seen) < total:
        page = workbench.call('get_batch', {'batch_id': ident, 'offset': len(seen), 'limit': 200})
        require(page.get('batch_id') == ident and page.get('offset') == len(seen)
                and page.get('total') == page.get('image_count') == total, '历史工作台分页与原批次不符')
        rows = _indexed(page.get('results'))
        require(not rows.keys() & seen and rows.keys() <= expected.keys(), '历史工作台逐图明细的 SKU 图位冲突')
        for key, row in rows.items():
            source = expected[key]
            require(all(source.get(k) == row.get(k) for k in ('template_id', 'scene_id'))
                    and row.get('source_path') and Path(row['source_path']) == Path(source['source'])
                    and Path(row['relative_path']) == Path(source['file']), '原工作台逐图明细与原计划的图位、印花或成品不符')
        seen.update(rows)


def _artifacts(plan, directory):
    output = plan['output']
    require(_inside(output, directory) and plan.get('cloud', {}).get('localOutput') == output
            and plan['explicit'].get('mode') == 'cloud', '原工作台计划的输出目录或边套边传模式属于其他批次')
    hashes = {Path(p): sha for p, sha in plan['explicit']['digests'].items()}
    templates = {t['id']: {'template_id':t['id'], 'sha256':t['digest'], 'scenes':[]}
                 for t in plan['templates']}
    arts, slots, mapping = {}, {}, []
    for row in plan['explicit']['rows']:
        sku, slot, tid, scene, source = (row[k] for k in ('sku','slot','template_id','scene_id','source'))
        sha = hashes.get(Path(source))
        require(tid in templates and Path(source).is_absolute() and SHA.fullmatch(str(sha)),
                '原预检计划缺模板或原印花的 SHA-256')
        artwork = {'sku':sku,'template_id':tid,'path':str(Path(source)),'sha256':sha}
        require(arts.setdefault((sku,tid), artwork) == artwork, '历史 SKU 与原印花映射不唯一')
        identity = tid, scene
        if identity not in slots:
            slots[identity] = slot
            templates[tid]['scenes'].append({'scene_id':scene,'slot':slot})
        require(slots[identity] == slot, '原模板的场景与图位冲突')
        mapping.append({'sku':sku,'slot':slot,'template_id':tid,'scene_id':scene,
                        'source_path':str(Path(source)),'source_sha256':sha})
    settings = plan['settings']
    require(settings.get('format') == 'jpg' and all(SHA.fullmatch(str(row['sha256'])) for row in templates.values()),
            '原套图计划缺模板指纹或 JPG 导出依据')
    manifest = {'artworks':list(arts.values()), 'templates':list(templates.values()),
                'export':{'mode':'cloud','format':'jpg','output':output,
                          'settings':{k:settings[k] for k in ('width','height','quality','ppi')}}}
    return manifest, {'items':mapping}


@dataclass(frozen=True)
class Verified:
    context: tuple
    request: str
    root: Path
    job: str = ''
    plan_id: str = ''
    manifest: dict = None
    mapping: dict = None


def _context(directory, state):
    return (str(directory), state['request_id'], state.get('workbench_batch_id'),
            state.get('workbench_plan', {}).get('plan_id'), state.get('legacy_source', {}).get('sha256'))


def prepare(directory, state, data):
    require(state.get('legacy_reconcile'), '本批无历史工作台待接回')
    workbench._host(state)
    request, job_id, plan_id, previous_root = _identities(directory, state)
    cap = workbench.call('get_capabilities', {})
    require(cap.get('api_version') == 1 and 'get_batch' in cap.get('tools', []) and Path(cap['data_root']).is_absolute(),
            '需恢复能查询旧队列的原安装')
    root = Path(cap['data_root']).resolve(strict=True)
    require(not previous_root or previous_root == root, '当前工作台是其他数据目录，请打开原工作台配置')
    queuefile = root / 'task-queue.json'
    jobs = read(queuefile) if queuefile.is_file() else []
    require(isinstance(jobs, list), '原工作台持久队列格式无效')
    queue = [j for j in jobs if isinstance(j, dict) and isinstance(j.get('contract'), dict)]
    key = job_id or (str(uuid5(workbench.BATCH_NAMESPACE, request)) if request else None)
    options = [j for j in queue if (key and j.get('id') == key)
               or (request and j['contract'].get('request_id') == request)
               or (not key and _inside(j.get('output'), directory)
                   and (not plan_id or j['contract'].get('plan_id') == plan_id))]
    if not key and data.get('workbench_batch_id'):
        options = [j for j in options if j.get('id') == data['workbench_batch_id']]
    require(len(options) <= 1, '原队列内有多个本目录候选，请用真实工作台批次号指定原记录')
    stored = options[0] if options else None
    key = key or (stored and stored['id'])
    require(key, '缺原工作台请求号或原任务号，且原数据目录中未找到唯一对应本批的任务。请恢复原批次记录或原工作台备份')
    try:
        progress = workbench.call('get_batch', {'batch_id':key,'summary_only':True})
    except workbench.RemoteError as exc:
        if not workbench._not_found(exc, key):
            raise
        require(not job_id and not stored and not any(_inside(row.get('output'), directory) for row in queue),
                '原工作台队列或历史已登记本批任务，不能以一次找不到批次代替未受理证明')
        require(request and key == str(uuid5(workbench.BATCH_NAMESPACE, request)), '缺可信的原工作台请求号')
        owned_plan = root / 'automation-plans' / ((plan_id or '') + '.json')
        tied_plan = plan_id and owned_plan.is_file() and _inside(read(owned_plan).get('output'), directory)
        require(previous_root == root or tied_plan, '须有当时的原工作台数据目录或该目录内同批预检计划，才能确认原请求未受理')
        review = state.get('legacy_review', {})
        require(not (review.get('closed') or review.get('final') or state.get('previous_evidence', {}).get('listing_final')),
                '历史已有正式表记录，原任务仍缺可核对回执，请恢复原工作台数据或原交付凭据')
        return Verified(_context(directory, state), request, root)
    require(progress.get('batch_id') == key and stored, '原工作台查询与持久队列记录不一致')
    contract = stored['contract']
    original = contract.get('request_id')
    original_plan = contract.get('plan_id')
    require(isinstance(original, str) and original and (not request or request == original)
            and SHA.fullmatch(str(original_plan)) and (not plan_id or plan_id == original_plan)
            and key == stored.get('id') == str(uuid5(workbench.BATCH_NAMESPACE, original)),
            '原工作台的请求、预检及受理编号不一致')
    plan = stored.get('plan') or read(root / 'automation-plans' / (original_plan + '.json'))
    manifest, mapping = _artifacts(plan, directory)
    _read_pages(key, plan, progress['image_count'])
    return Verified(_context(directory, state), original, root, key, original_plan, manifest, mapping)


def _keep(directory, filename, contents):
    file = directory / filename
    require(file.resolve() == file, '历史工作台证据路径经重定向')
    if file.exists():
        require(read(file) == contents, '已冻结的原工作台明细与原任务发生冲突')
    else:
        save(file, contents)
    return reference(file)


def match_mapping(directory, state, rows):
    if not state.get('legacy_native_mapping'):
        return
    old = state['legacy_native_mapping']
    file = artifact(directory, old['path'], {'.json'})
    require(digest(file) == old['sha256'], '已冻结的历史工作台图位映射已变化')
    base = directory
    if isinstance(rows, dict):
        if rows.get('path'):
            file = artifact(directory, rows['path'], {'.json'})
            base, rows = file.parent, read(file)['items']
        else:
            rows = rows['items']
    actual, expected = _indexed(rows), _indexed(read(file)['items'])
    require(actual.keys() == expected.keys(), '补全上架映射须沿用历史原 SKU 和图位，不能重新编号')
    templates = state.get('psd', {}).get('templates', {})
    for key, row in actual.items():
        item = expected[key]
        template = templates.get(row.get('template_key'), {})
        scene = template.get('slots', {}).get(str(row['slot']), {})
        require((row.get('template_id') or template.get('template_id') or row.get('template_key')) == item['template_id']
                and (row.get('scene_id') or scene.get('scene_id') or row.get('scene_key')) == item['scene_id']
                and row.get('source_sha256') == item['source_sha256']
                and row.get('source_path') and (base / row['source_path']).resolve() == Path(item['source_path']).resolve(),
                f'补全映射必须沿用原 SKU {key[0]} 图位 {key[1]} 的印花、场景与模板')


def recover(directory, state, data):
    require(state.get('legacy_reconcile'), '本批无历史工作台待接回')
    result = data.get('_verified_legacy')
    if not isinstance(result, Verified):
        result = prepare(directory, state, data)
    require(result.context == _context(directory, state), '核验期间原工作台绑定已更改，请按原批次重查')
    diary = Diary(directory, state)
    if result.job:
        area = directory / '套图交付'
        require(area.resolve() == area, '套图交付目录越过当前批次')
        area.mkdir(exist_ok=True)
        source = _keep(area, result.job + '-原预检清单.json', result.manifest)
        mapping = _keep(area, result.job + '-原SKU图位.json', result.mapping)
        frozen = mapping | {'images':len(result.mapping['items'])}
        if current := state.get('mapping'):
            match_mapping(directory, state | {'legacy_native_mapping':frozen}, current)
        intent = {'plan_id':result.plan_id,'request_id':result.request}
        diary.update(data_root=str(result.root), submitted=intent | {'batch_id':result.job},
                     input_plan={'plan_id':result.plan_id,'sha256':source['sha256'],'output':result.manifest['export']['output']})
        state.update(workbench_batch_id=result.job, workbench_submit_intent=intent,
                     workbench_plan=source | {'plan_id':result.plan_id}, legacy_native_mapping=frozen)
    else:
        state.pop('workbench_plan', None)
        state.pop('workbench_submit_intent', None)
        diary.update(data_root=str(result.root), legacy_not_submitted={'request_id':result.request,'data_root':str(result.root)})
    state['workbench_request_id'] = result.request
    state.pop('legacy_reconcile', None)
