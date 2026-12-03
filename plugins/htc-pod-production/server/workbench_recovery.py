"""Verify native publication and transfer ownership to the bundled Yuntu workflow."""
import hashlib
import importlib.util
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid5

from artifacts import artifact, digest, read, reference, require
from production import record, save


JOURNAL = '.htc-workbench-recovery.json'
HANDOFF = '云图接管清单.json'
SHA = re.compile(r'[a-f0-9]{64}')


def request_for(state):
    return state.get('workbench_request_id') or state['request_id']


def frozen_mapping(state):
    return state.get('legacy_native_mapping') or state['mapping']


class Diary:
    def __init__(self, directory, state):
        self.file = directory / JOURNAL
        self.data = read(self.file) if self.file.exists() else {'request_id': state['request_id']}
        require(self.data.get('request_id') == state['request_id'], '工作台恢复记录来自另一个批次请求')

    def update(self, **changes):
        if any(self.data.get(key) != value for key, value in changes.items()):
            self.data.update(changes)
            save(self.file, self.data)

    def remove(self, key):
        self.data.pop(key, None)
        save(self.file, self.data)


def check_submission(directory, state, batch_id):
    receipt = Diary(directory, state).data.get('submitted', {})
    require(receipt.get('batch_id') == batch_id and receipt.get('request_id') == request_for(state)
            and receipt.get('plan_id') == state.get('workbench_plan', {}).get('plan_id'),
            '提交必须有原生工作台返回的同批次、同请求及同计划回执')


def already_accepted(directory, state, params):
    receipt = Diary(directory, state).data.get('submitted', {})
    return (bool(receipt.get('batch_id')) and receipt.get('request_id') == request_for(state) == params.get('request_id')
            and receipt.get('plan_id') == state.get('workbench_plan', {}).get('plan_id') == params.get('plan_id'))


def check_plan_refresh(directory, state, data):
    proof = Diary(directory, state).data.get('refresh', {})
    file = artifact(directory, data['manifest'], {'.json'})
    value = reference(file) | {'plan_id': data['plan_id']}
    require('workbench_batch_id' not in state and proof.get('previous') == state.get('workbench_plan')
            and data.get('previous_plan_id') == state['workbench_plan']['plan_id']
            and request_for(state) == data.get('request_id') == proof.get('request_id')
            and proof.get('absent_batch_id') and proof.get('reason') and proof.get('plan') == value,
            '变更计划须有原工作台未受理同一请求的查询及重新预检回执')
    return value


def check_cloud_receipt(directory, state, file):
    actual = artifact(directory, file, {'.json'})
    proof = Diary(directory, state).data.get('receipt', {})
    mapping = frozen_mapping(state)
    require(proof.get('path') and Path(proof['path']) == actual and proof.get('sha256') == digest(actual)
            and proof.get('provider') in ('taotu', 'yuntu') and proof.get('batch_id') == state.get('workbench_batch_id')
            and proof.get('images') == mapping['images'] and proof.get('mapping_sha256') == mapping['sha256']
            and digest(Path(mapping['path'])) == proof['mapping_sha256'],
            '缺少来自原工作台或备用云图的同批实际查询回执，或回执文件已变化')
    return {k: v for k, v in proof.items() if k in {'path', 'sha256', 'provider', 'images', 'upload_id', 'workbook'}}


def output_root(state):
    plan = state.get('workbench_plan', {})
    directory = Path(state['batch_dir'])
    journal = Diary(directory, state).data
    saved = journal.get('input_plan', {})
    if (saved.get('plan_id'), saved.get('sha256')) == (plan['plan_id'], plan['sha256']):
        root = Path(saved['output']).resolve()
    else:
        manifest = Path(plan['path'])
        if manifest.is_file() and manifest.resolve().is_relative_to(directory) and digest(manifest) == plan['sha256']:
            root = (manifest.parent / read(manifest)['export']['output']).resolve()
        else:
            require(journal.get('data_root') and SHA.fullmatch(str(plan['plan_id'])),
                    '须恢复已受理任务的原清单或原工作台预检计划')
            native = read(Path(journal['data_root']) / 'automation-plans' / (plan['plan_id'] + '.json'))
            require(native['explicit']['mode'] == 'cloud' and native['cloud']['localOutput'] == native['output'],
                    '原工作台计划缺本地边套边传输出')
            root = Path(native['output']).resolve()
    require(root != directory and root.is_relative_to(directory), '原工作台成品目录越过本批')
    return root


def _indexed(rows):
    require(isinstance(rows, list) and bool(rows), 'SKU 图位清单为空')
    table = {}
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get('sku'), str) and row['sku'].strip() == row['sku']
                and row['sku'] and type(row.get('slot')) is int and 1 <= row['slot'] <= 9,
                '云图回执的 SKU 或图位无效')
        key = row['sku'], row['slot']
        require(key not in table, f'重复 SKU 图位 {key}')
        table[key] = row
    return table


def _mapping(state):
    mapping = frozen_mapping(state)
    file = Path(mapping['path'])
    require(digest(file) == mapping['sha256'], '原 SKU 映射已变化')
    if not state.get('legacy_native_mapping') and state.get('psd', {}).get('templates'):
        from production_inputs import bound_items
        return _indexed(bound_items(state))
    # A 0.1.2 batch can already be rendering on upgrade. Keep its fixed SKU/slot
    # mapping and verify the available artwork/template identities from its original manifest.
    return _indexed(read(file).get('items'))


def _check_position(row, expected):
    for field in ('template_id', 'scene_id'):
        if field in expected:
            require(row.get(field) == expected[field], f'SKU {row["sku"]} 图位 {row["slot"]} 的 {field} 串位')
    if 'source_path' in expected:
        require(row.get('source_path') and Path(row['source_path']).resolve() == Path(expected['source_path']).resolve(),
                f'SKU {row["sku"]} 的原印花路径不符')


def _full(state, data):
    count = frozen_mapping(state)['images']
    require(data.get('batch_id') == state['workbench_batch_id'] and data.get('ready_to_fill') is True
            and all(type(data.get(k)) is int and data[k] == count for k in ('image_count', 'confirmed_count')),
            '云图回执的批次或实际确认数与本批不符')


def _local(row, root):
    filename = row.get('local_path')
    path = Path(filename or '')
    require(path.is_absolute() and path.resolve() == path and root in path.parents
            and path.is_file() and path.suffix.lower() in {'.jpg', '.jpeg'} and SHA.fullmatch(str(row.get('sha256')))
            and not row.get('error'), '成品路径、JPG 或渲染回执无效')
    with path.open('rb') as stream:
        require(stream.read(3) == b'\xff\xd8\xff', f'成品不是 JPG：{path.name}')
        stream.seek(0)
        require(hashlib.file_digest(stream, 'sha256').hexdigest() == row['sha256'], f'成品 SHA-256 发生变化：{path.name}')
    return path


def _url(value, origin=None):
    require(isinstance(value, str), '图位缺已确认的云图链接')
    parsed = urlsplit(value)
    require(parsed.scheme == 'https' and parsed.hostname and parsed.username is None and parsed.password is None
            and not parsed.query and not parsed.fragment and re.fullmatch(r'/img/[A-Za-z0-9_-]{1,128}', parsed.path)
            and (origin is None or f'{parsed.scheme}://{parsed.netloc}' == origin), '云图公开链接与来源不符')


def _native(state, query, data, native):
    _full(state, query)
    _full(state, data)
    require(data.get('schema_version') == 1 and data.get('status') == 'done' and data.get('render') == 'done'
            and data.get('upload') == 'ready' and data.get('complete_count') == data['image_count']
            and data.get('failed_count') == 0, '原工作台的边套边传仍未完整交付')
    mapping, actual = _mapping(state), _indexed(data.get('results'))
    require(mapping.keys() == actual.keys() and len(actual) == data['image_count'], '云图明细的 SKU 与图位不全')
    root = output_root(state)
    paths, links = set(), {}
    for key, row in actual.items():
        _check_position(row, mapping[key])
        path = _local(row, root)
        _url(row.get('url'))
        require(path not in paths and links.setdefault(row['url'], row['sha256']) == row['sha256'],
                '多图位的成品路径或链接串位')
        paths.add(path)
    # Native 1.1.0 publishes results.json only once. Its detail endpoint instead
    # rebuilds each SKU/slot from the render ledger and verified upload checkpoints.
    seen = set()
    page = query if query.get('results') and not query.get('summary_only') else None
    fields = ('source_path', 'template_id', 'scene_id', 'local_path', 'relative_path', 'sha256', 'url', 'error')
    while len(seen) < len(actual):
        if page is None:
            page = native('get_batch', {'batch_id': state['workbench_batch_id'], 'offset': len(seen), 'limit': 200})
        _full(state, page)
        require(page.get('offset') == len(seen) and page.get('total') == len(actual) and page.get('status') == 'done',
                '原工作台逐图查询分页与本批不符')
        rows = _indexed(page.get('results'))
        require(rows.keys() <= actual.keys() and not seen & rows.keys()
                and all(all(row.get(k) == actual[key].get(k) for k in fields) for key, row in rows.items()),
                '工作台回执的成品、图位或云图链接与实际原任务查询不一致')
        seen.update(rows)
        page = None


def validate_yuntu(state, query, data, handoff):
    _full(state, query)
    _full(state, data)
    require(query.get('status') == 'completed' and data.get('schema_version') == 1
            and query.get('upload_id') and data.get('upload_id') == query['upload_id']
            and handoff.get('handoff_state') == 'released' and handoff.get('batch_id') == data['batch_id'],
            '备用云图清单与实际 get_upload 查询的批次或上传号不符')
    expected, actual, mapping = _indexed(handoff.get('results')), _indexed(data.get('results')), _mapping(state)
    require(actual.keys() == expected.keys() == mapping.keys() and len(actual) == data['image_count'],
            '备用云图明细的 SKU 与图位和原批映射不符')
    origin = handoff['source_api_base']
    links = {}
    for key, row in actual.items():
        original = expected[key]
        # Released 0.1.2 ledgers omit the artwork path. Adoption verifies that field
        # against the persisted native plan before any backup work can run.
        identity = mapping[key] if original.get('source_path') else {k: v for k, v in mapping[key].items() if k != 'source_path'}
        _check_position(original, identity)
        url, checksum = row.get('url'), row.get('sha256')
        _url(url, origin)
        require(SHA.fullmatch(str(checksum)) and checksum == original['sha256'] and not row.get('error')
                and row.get('relative_path') == original.get('relative_path')
                and row.get('local_path') == original.get('local_path')
                and row.get('source') in ('taotu', 'yuntu')
                and (row['source'] != 'taotu' or original.get('url') == url)
                and links.setdefault(url, checksum) == checksum, '备用云图成品指纹或沿用的原链接不符')


def _workbook_links(path, rows):
    from listing_delivery import Book
    expected = {key: value['url'] for key, value in _indexed(rows).items()}
    actual = {}
    with Book(path) as book:
        require(list(book.sheets) == ['产品图片链接'], '备用云图链接工作簿缺产品图片链接工作表')
        sheet = book.sheet('产品图片链接')
        require(sheet.val(1, 'A') == 'SKU', '备用链接工作表缺 SKU 列')
        seen = set()
        for n in sheet.rows:
            if n == 1:
                continue
            sku = sheet.val(n, 'A')
            require(sku and sku not in seen, '备用链接工作表含空或重复 SKU')
            seen.add(sku)
            for col, value in sheet.labels(n).items():
                if col != 'A':
                    header = re.fullmatch('图片([1-9])', sheet.val(1, col))
                    require(header is not None and (sku, int(header[1])) not in actual, '备用链接工作表图位无效')
                    actual[(sku, int(header[1]))] = value
    require(actual == expected, '备用链接工作表与实际上传回执有串位或遗漏')


def _backup_links(backup, state, data):
    # get_upload publishes a JSON path and counters. Verify its individual URL→file
    # bindings against the uploader's local committed receipts when available.
    if not backup.get('data_root'):
        return
    db = Path(backup['data_root']) / 'uploads.sqlite3'
    if not db.is_file():
        return
    with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)) as conn:
        conn.execute('BEGIN')
        job = conn.execute('SELECT j.batch_id,j.status,j.prepared FROM jobs j JOIN requests r ON r.job_id=j.id '
                           'WHERE j.id=? AND r.request_id=?', (data['upload_id'], backup['request_id'])).fetchone()
        require(job and job[0] == state['workbench_batch_id'] and job[1] == 'completed' and job[2],
                '备用任务库的原请求、上传号或完成状态不符')
        rows = _indexed(json.loads(job[2]))
        confirmed = dict(conn.execute('SELECT row_id,url FROM receipts WHERE job_id=?', (data['upload_id'],)))
    actual = _indexed(data['results'])
    require(actual.keys() == rows.keys(), '备用任务数据库中的 SKU 图位与交付清单不符')
    for key, row in actual.items():
        original = rows[key]
        require(row['sha256'] == original['sha256'] and row['url'] == (original.get('url') or confirmed.get(original['id']))
                and row['source'] == ('taotu' if original.get('url') else 'yuntu'), '备用链接与上传任务库逐行回执不一致')


def _store_file(directory, source, raw, provider):
    checksum = hashlib.sha256(raw).hexdigest()
    delivery = directory / '套图交付'
    require(delivery.resolve() == delivery, '套图交付目录经重定向')
    delivery.mkdir(exist_ok=True)
    label = '工作台' if provider == 'taotu' else '备用'
    target = delivery / f'{label}云图回执-{checksum}{source.suffix.lower()}'
    if target.exists():
        require(target.resolve() == target and digest(target) == checksum, '已有云图交付物与本批原回执不一致')
    else:
        descriptor, name = tempfile.mkstemp(dir=delivery, prefix='.htc-receipt-')
        tmp = Path(name)
        try:
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    return {'path': str(target.resolve()), 'sha256': checksum}


def copy_receipt(state, diary, provider, query, handoff=None, native=None):
    directory = Path(state['batch_dir'])
    source = Path(query['manifest_path'])
    require(source.is_absolute() and source.resolve(strict=True) == source, '原云图回执路径无效或经重定向')
    if provider == 'taotu' and diary.data.get('data_root'):
        canonical = Path(diary.data['data_root']) / 'automation-batches' / state['workbench_batch_id'] / 'results.json'
        require(canonical == source, '原工作台结果归属其他配置目录或批次')
    raw = source.read_bytes()
    data = json.loads(raw.decode('utf-8-sig'))
    extras = {}
    if provider == 'taotu':
        _native(state, query, data, native)
    else:
        validate_yuntu(state, query, data, handoff)
        _backup_links(diary.data['backup'], state, data)
        stem = Path(diary.data['backup']['path']).parent / ('云图链接清单-' + query['upload_id'])
        book = Path(query['workbook_path'])
        require(source == stem.with_suffix('.json') and book == stem.with_suffix('.xlsx')
                and book.resolve(strict=True) == book, '备用工作台返回了其他上传任务的文件')
        orig = book.read_bytes()
        _workbook_links(book, data['results'])
        require(hashlib.sha256(orig).hexdigest() == digest(book), '备用链接工作簿校验时发生变化')
        extras = {'upload_id': query['upload_id'], 'workbook': _store_file(directory, book, orig, provider)}
    proof = _store_file(directory, source, raw, provider) | extras
    proof.update(provider=provider, batch_id=state['workbench_batch_id'], images=data['image_count'],
                 mapping_sha256=frozen_mapping(state)['sha256'])
    diary.update(receipt=proof)
    return record(str(directory), 'cloud_ready', {'manifest': proof['path']})


@lru_cache(maxsize=1)
def _source_helper():
    script = Path(__file__).resolve().parents[1] / 'skills' / 'htc-pod-production' / 'scripts' / 'taotu_source.py'
    if not script.is_file():
        raise FileNotFoundError('插件缺少随包的原工作台停传核验组件 taotu_source.py')
    spec = importlib.util.spec_from_file_location('htc_bundled_taotu_source', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _historical_yuntu_root(directory, origin):
    # Older bundled skills saved the actual capabilities response next to their ledger.
    # Only the matching backend origin and dedicated account identify this upload store.
    roots = set()
    for file in directory.glob('*.json'):
        if file.stat().st_size > 128 * 1024:
            continue
        try:
            doc = read(file)
        except (ValueError, OSError):
            continue
        if (isinstance(doc, dict) and doc.get('schema_version') == 1
                and doc.get('account_scope') == {'account':'mockup-psd', 'group':'mockup-carousel'}
                and {'get_upload', 'submit_upload'} <= set(doc.get('tools', []))
                and isinstance(doc.get('service'), dict) and doc['service'].get('api_base', '').rstrip('/') == origin
                and isinstance(doc.get('data_root'), str) and Path(doc['data_root']).is_absolute()):
            roots.add(Path(doc['data_root']).resolve())
    require(len(roots) <= 1, '历史备用回执含多个任务库，请核对原备用数据目录')
    return str(next(iter(roots))) if roots else None


def released_handoff(state, diary, pin_source=None):
    if backup := diary.data.get('backup'):
        file = artifact(Path(state['batch_dir']), backup['path'], {'.json'})
        require(digest(file) == backup['sha256'], '备用接管清单冻结后已变化')
        return file
    if not state.get('workbench_plan'):
        return None
    for filename in {Path(state['batch_dir']) / '套图交付' / HANDOFF, output_root(state).parent / HANDOFF}:
        if not filename.is_file():
            continue
        doc = read(filename)
        if doc.get('handoff_state') != 'released':
            continue
        require(doc.get('source_request_id') == request_for(state)
                and doc.get('batch_id') == state['workbench_batch_id']
                and doc.get('plan_id') == state['workbench_plan']['plan_id']
                and Path(doc['output_root']).resolve(strict=True) == output_root(state),
                '已释放的备用清单与本批原请求、工作台计划或输出目录不符')
        if not diary.data.get('data_root') and pin_source:
            pin_source(diary)
        require(diary.data.get('data_root') and Path(diary.data['data_root']) == Path(doc['source_data_root']),
                '须核对原工作台配置目录后接回原备用任务')
        source = _source_helper()
        job = source.queue_job(doc, state['workbench_batch_id'])
        plans = _indexed(job['plan']['explicit']['rows'])
        recovered = _indexed(source.durable_results(doc, job))
        material = _indexed(doc['results'])
        mapping = _mapping(state)
        require(plans.keys() == mapping.keys() == material.keys() == recovered.keys(), '已释放清单未覆盖原计划')
        for key, row in material.items():
            source_row = recovered[key]
            _check_position(row | {'source_path': plans[key]['source']}, mapping[key])
            require(source_row['sha256'] == row['sha256'] and source_row['local_path'] == row['local_path']
                    and (not source_row['url'] or row['url'] == source_row['url']), '已释放清单与原成品台账冲突')
        receipt = reference(filename) | {'request_id': str(UUID(doc['request_id']))}
        if root := (doc.get('yuntu_data_root') or _historical_yuntu_root(filename.parent, doc['source_api_base'])):
            receipt['data_root'] = root
        diary.update(backup=receipt)
        return filename
    return None


def release_to_yuntu(state, diary, capability, origin, offline, get_batch=None):
    source = _source_helper()
    require(urlsplit(origin).scheme == 'https' and urlsplit(origin).hostname
            and capability['service']['api_base'].rstrip('/') == origin, '备用服务与原工作台的公开服务来源不一致')
    output = output_root(state)
    filename = output.parent / HANDOFF
    require(filename.resolve() == filename, '备用交接清单经重定向')
    old = read(filename) if filename.exists() else {}
    request = old.get('request_id', str(uuid5(NAMESPACE_URL, 'htc-yuntu:' + request_for(state))))
    doc = {'schema_version': 1, 'batch_id': state['workbench_batch_id'], 'plan_id': state['workbench_plan']['plan_id'],
           'source_request_id': request_for(state), 'request_id': str(UUID(request)), 'source_scope': source.PSD_SCOPE,
           'source_data_root': diary.data['data_root'], 'source_api_base': origin, 'output_root': str(output),
           'image_count': frozen_mapping(state)['images']}
    require(not old or (all(old.get(k) == v for k, v in doc.items() if k != 'batch_id')
                        and old.get('batch_id') in (None, doc['batch_id']) and old.get('handoff_state') == 'observing'),
            '旧接管清单归属其他任务、已经暂停或已经释放')
    job = source.queue_job(doc, doc['batch_id'])
    doc['source_export_id'] = job['cloudId']
    upload, confirmed = source.check_quiescent(doc, job, offline)
    plan_rows = job['plan']['explicit']['rows']
    plan = _indexed(plan_rows)
    mapping = _mapping(state)
    require(plan.keys() == mapping.keys(), '原工作台持久计划与 SKU 映射不符')
    doc['results'] = old.get('results') or [
        {'sku': r['sku'], 'slot': r['slot'], 'expected_relative_path': r['file'], 'sha256': None, 'local_path': None}
        for r in plan_rows]
    spool = Path(doc['source_data_root']) / 'cloud-exports' / job['cloudId'] / 'spool.sqlite3'
    if get_batch and not offline and not spool.is_file():
        saved = {}
        while len(saved) < doc['image_count']:
            page = get_batch('get_batch', {'batch_id': doc['batch_id'], 'offset': len(saved), 'limit': 200})
            require(page.get('batch_id') == doc['batch_id'] and page.get('offset') == len(saved)
                    and page.get('image_count') == doc['image_count'], '原工作台成品分页批次或偏移不符')
            rows = _indexed(page.get('results'))
            require(not saved.keys() & rows.keys() and rows.keys() <= plan.keys(), '原工作台分页重复或串位')
            saved.update(rows)
        doc['results'] = [r | {'expected_relative_path': plan[k]['file']} for k, r in saved.items()]
    actual = _indexed(source.durable_results(doc, job))
    require(actual.keys() == plan.keys(), '原工作台本地逐图台账不完整')
    paths, urls = set(), {}
    for key, row in actual.items():
        row['source_path'] = plan[key]['source']
        _check_position(row, mapping[key])
        path = _local(row, output)
        require(path not in paths and Path(plan[key]['file']).parts == path.parts[-len(Path(plan[key]['file']).parts):],
                '原成品路径与计划图位不符或重复')
        paths.add(path)
        row.update(relative_path=path.relative_to(output).as_posix(), expected_relative_path=plan[key]['file'])
        if row.get('url'):
            _url(row['url'], origin)
            require(urls.setdefault(row['url'], row['sha256']) == row['sha256'], '原上传链接与成品串位')
    upload, latest = source.check_quiescent(doc, source.queue_job(doc, doc['batch_id']), offline)
    count = sum(bool(r.get('url')) for r in actual.values())
    require(count >= max(confirmed, latest, old.get('confirmed_count', 0)), '原上传最后确认的链接尚未归集')
    doc.update(handoff_state='released', render='done', upload=upload, results=list(actual.values()),
               confirmed_count=count, yuntu_data_root=capability['data_root'], recovery=diary.data['last_recovery'])
    save(filename, doc)
    diary.update(backup=reference(filename) | {'request_id': doc['request_id'], 'data_root': capability['data_root']})
    return filename
