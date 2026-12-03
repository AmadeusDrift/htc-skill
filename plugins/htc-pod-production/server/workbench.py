"""Use the registered workstations and persist ownership before an ambiguous write."""
import json
import math
import os
import queue
import re
import socket
import sqlite3
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
from pathlib import Path
from uuid import UUID, uuid5

from artifacts import digest, read, reference, require
from production import exclusive, record, save, status, validate_manifest
from workbench_recovery import (Diary, already_accepted, check_cloud_receipt, check_plan_refresh, check_submission,
                                copy_receipt, output_root, released_handoff, release_to_yuntu, request_for, validate_yuntu)


# Native 1.1.0 can take 45 s to locate/start its worker plus 120 s for one HTTP operation.
RPC_TIMEOUT = 180
BATCH_NAMESPACE = UUID('fecae800-9310-49de-b887-d897dcdb01e4')
RETRY_DELAYS = (8, 30, 120)
RETRY_WINDOW = 900
TOOLS = {'taotu': {'plan_batch', 'submit_batch', 'get_batch', 'control_batch'},
         'yuntu': {'submit_upload', 'get_upload', 'control_upload'}}


class RemoteError(ValueError):
    """A response from the registered server, distinct from a dropped connection."""


class MissingDependency(ValueError):
    pass


def registration(server):
    try:
        config = subprocess.run(['codex', 'mcp', 'get', server, '--json'], cwd=Path.home(),
                                capture_output=True, encoding='utf-8', timeout=20)
    except FileNotFoundError as exc:
        raise MissingDependency('本机未找到 Codex CLI，无法读取工作台注册') from exc
    if config.returncode:
        reason = config.stderr.strip()
        missing = rf"""(?:no MCP server named\s+['"]?{re.escape(server)}['"]?\s+found|(?:找不到|未注册)\s*(?:名为\s*)?['"]?{re.escape(server)}['"]?\s*(?:的\s*)?MCP)"""
        if re.search(missing, reason, re.I):
            raise MissingDependency(f'本机尚未注册 {server} MCP')
        raise ConnectionError(f'无法读取本机 {server} MCP 配置：{reason[:300]}')
    value = json.loads(config.stdout)
    transport = value.get('transport', {})
    if not value.get('enabled') or transport.get('type') != 'stdio':
        raise MissingDependency(f'本机须启用原已注册的 {server} stdio MCP')
    return transport


def _call(server, name, arguments):
    transport = registration(server)
    env = os.environ.copy()
    env.update(transport.get('env') or {})
    command = [transport['command'], *transport.get('args', [])]
    with subprocess.Popen(command, cwd=transport.get('cwd'), env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                          encoding='utf-8', bufsize=1) as process:
        incoming = queue.Queue()

        def read_stdout():
            try:
                for line in process.stdout:
                    incoming.put(line)
            finally:
                incoming.put(None)

        reader = threading.Thread(target=read_stdout, daemon=True)
        reader.start()

        def send(message):
            process.stdin.write(json.dumps({'jsonrpc': '2.0', **message}) + '\n')
            process.stdin.flush()

        def request(ident, method, params, timeout):
            send({'id': ident, 'method': method, 'params': params})
            deadline = time.monotonic() + timeout
            while True:
                try:
                    line = incoming.get(timeout=max(0, deadline - time.monotonic()))
                except queue.Empty as exc:
                    raise TimeoutError(f'{server}.{name} 查询超时，保留原请求') from exc
                if line is None:
                    raise ConnectionError(f'{server} MCP 已断开，保留原请求')
                response = json.loads(line)
                if response.get('id') == ident:
                    if 'error' in response:
                        raise RemoteError(response['error'].get('message', f'{server} MCP 调用失败'))
                    return response['result']

        try:
            request(1, 'initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                      'clientInfo': {'name': 'htc-pod-production', 'version': '0.1.4'}}, 30)
            send({'method': 'notifications/initialized'})
            result = request(2, 'tools/call', {'name': name, 'arguments': arguments}, RPC_TIMEOUT)
            if result.get('isError'):
                message = next((item['text'] for item in result.get('content', []) if item.get('type') == 'text'),
                               f'{server} MCP 调用失败')
                raise RemoteError(message)
            if isinstance(result.get('structuredContent'), dict):
                return result['structuredContent']
            return json.loads(next(item['text'] for item in result['content'] if item.get('type') == 'text'))
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            reader.join(timeout=1)


def call(name, arguments):
    return _call('taotu', name, arguments)


def call_yuntu(name, arguments):
    return _call('yuntu', name, arguments)


def _capability(name, invoke):
    try:
        cap = invoke('get_capabilities', {})
        require(TOOLS[name] <= set(cap.get('tools', [])) and cap.get('workbench_version')
                and Path(cap['data_root']).is_absolute(), f'{name} 缺少兼容的工作台或批次工具')
        if name == 'taotu':
            require(cap.get('api_version') == 1, 'taotu 接口版本不兼容')
        else:
            service, scope = cap.get('service', {}), cap.get('account_scope', {})
            require(cap.get('schema_version') == 1 and scope.get('account') == 'mockup-psd'
                    and scope.get('group') == 'mockup-carousel', 'yuntu 账号、业务组或接口版本不匹配')
            if not (service.get('reachable') is True and service.get('upload_available') is True):
                return {'available': False, 'kind': 'service_unavailable', 'capabilities': cap,
                        'detail': '已连接备用工作台，云图服务尚未恢复上传'}
        return {'available': True, 'capabilities': cap}
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        return {'available': False, 'detail': str(exc), 'kind': 'external_dependency'
                if isinstance(exc, (MissingDependency, FileNotFoundError)) else 'unavailable'}


def check_capabilities():
    with ThreadPoolExecutor(max_workers=2) as pool:
        checks = {name: pool.submit(_capability, name, invoke)
                  for name, invoke in [('taotu', call), ('yuntu', call_yuntu)]}
        return {name: future.result() for name, future in checks.items()}


def _host(state):
    owner = state.get('workstation')
    if owner and owner.casefold() != socket.gethostname().casefold():
        raise MissingDependency(f'本批登记在工作站 {owner}，请由原工作站恢复原队列')


def _source_origin():
    transport = registration('taotu')
    entry = next((Path(arg) for arg in transport.get('args', []) if Path(arg).name == 'mcp_stdio.py'), None)
    if not entry or not entry.is_absolute():
        raise MissingDependency('无法从已注册的原工作台定位公开云图配置')
    return read(entry.parent / 'cloud-runtime' / 'server.json')['apiBase'].rstrip('/')


def _pin_source(diary):
    cap = call('get_capabilities', {})
    require(cap.get('api_version') == 1 and TOOLS['taotu'] <= set(cap.get('tools', []))
            and Path(cap['data_root']).is_absolute(), '原工作台批次接口信息不全')
    root = str(Path(cap['data_root']).resolve(strict=True))
    require(Path(diary.data.get('data_root', root)) == Path(root), '工作台配置目录已更换，须恢复原工作台')
    diary.update(data_root=root)
    if not diary.data.get('source_api_base'):
        try:
            diary.update(source_api_base=_source_origin())
        except (KeyError, ValueError, OSError, subprocess.SubprocessError):
            # Native admission is independent of whether the standby config is readable.
            pass


def _not_found(error, ident):
    return bool(re.search(r'找不到批次\s*[:：]\s*' + re.escape(ident) + r'(?:\s|$)', str(error)))


def _probe(state):
    ident = str(uuid5(BATCH_NAMESPACE, request_for(state)))
    try:
        reply = call('get_batch', {'batch_id': ident, 'summary_only': True})
    except RemoteError as exc:
        if _not_found(exc, ident):
            return False
        raise
    require(reply.get('batch_id') == ident, '恢复查询返回了其他批次')
    return True


def _plan(directory, state, manifest):
    file = validate_manifest(directory, state, manifest)
    original = reference(file)
    response = call('plan_batch', {'manifest_path': str(file)})
    require(digest(file) == original['sha256'] and type(response.get('image_count')) is int
            and response['image_count'] == state['mapping']['images']
            and re.fullmatch('[a-f0-9]{64}', response.get('plan_id', '')),
            '工作台预检后清单已变化或图数、计划号不符')
    return original | {'plan_id': response['plan_id']}


def _refresh(directory, state, diary, manifest, reason):
    plan = _plan(directory, state, manifest)
    params = {'manifest': plan['path'], 'plan_id': plan['plan_id'],
              'request_id': request_for(state), 'previous_plan_id': state['workbench_plan']['plan_id']}
    diary.update(refresh={'previous': state['workbench_plan'], 'plan': plan, 'request_id': request_for(state),
                          'absent_batch_id': str(uuid5(BATCH_NAMESPACE, request_for(state))), 'reason': reason})
    return record(str(directory), 'workbench_replanned', params)


def _submit(directory, state, diary, manifest):
    _pin_source(diary)
    plan = state.get('workbench_plan')
    accepted = bool(plan and _probe(state))
    if not plan:
        planned = _plan(directory, state, manifest)
        state = record(str(directory), 'workbench_planned', {'manifest': planned['path'], 'plan_id': planned['plan_id']})
        plan = state['workbench_plan']
    file = (directory / manifest).resolve()
    changed = file != Path(plan['path']) or not file.is_file() or digest(file) != plan['sha256']
    if changed and not accepted:
        state = _refresh(directory, state, diary, manifest, '受理前的计划清单已变更')
        plan = state['workbench_plan']
    if not accepted or not diary.data.get('input_plan'):
        diary.update(input_plan={'plan_id': plan['plan_id'], 'sha256': plan['sha256'],
                                 'output': str(output_root(state))})
    params = {'plan_id': plan['plan_id'], 'request_id': request_for(state)}
    if not accepted:
        # The initial intent revalidates everything while holding the production
        # state lock. Replay of an already admitted native contract is read-only.
        state = record(str(directory), 'workbench_submit_intent', params)
    try:
        result = call('submit_batch', params)
    except RemoteError as exc:
        # Only native errors raised BEFORE admission may unlock the plan. An unknown
        # outcome, missing response, or a conflict must keep the original plan/request.
        stale = ('请重新预检' in str(exc) or 'SHA-256 已变化' in str(exc)
                 or ('automation-plans' in str(exc) and plan['plan_id'] in str(exc)))
        if not stale:
            raise
        require(not _probe(state), '原工作台已经受理，请查询原计划')
        updated = _refresh(directory, state, diary, manifest, str(exc))
        return _progress(updated, 'recovery_wait', '已核实原请求未受理，已按原请求重新预检', 1)
    ident = str(uuid5(BATCH_NAMESPACE, request_for(state)))
    require(result.get('batch_id') == ident, '工作台提交回执与本批原请求生成的批次号不符')
    diary.update(submitted={'batch_id': ident, **params})
    if not state.get('workbench_submit_intent'):
        state = record(str(directory), 'workbench_submit_intent', params)
    return record(str(directory), 'workbench_submitted', {'batch_id': ident})


def submit_workbench(batch_dir, manifest):
    directory = Path(batch_dir).resolve(strict=True)
    with exclusive(directory / '.htc-workbench.lock'):
        state = status(batch_dir)
        if state.get('production_paused') or state.get('workbench_batch_id'):
            return state
        try:
            _host(state)
        except MissingDependency as exc:
            return _interruption(state, exc)
        diary = Diary(directory, state)
        if accepted := diary.data.get('submitted'):
            check_submission(directory, state, accepted['batch_id'])
            if not state.get('workbench_submit_intent'):
                record(batch_dir, 'workbench_submit_intent', {k: accepted[k] for k in ('plan_id', 'request_id')})
            return record(batch_dir, 'workbench_submitted', {'batch_id': accepted['batch_id']})
        remaining = math.ceil(diary.data.get('submit_wait', {}).get('next', 0) - time.time())
        if remaining > 0:
            return _progress(state, 'recovery_wait', '保留原计划，等待原工作台重连', remaining)
        try:
            return _submit(directory, state, diary, manifest)
        except (OSError, subprocess.TimeoutExpired, MissingDependency, RemoteError) as exc:
            if isinstance(exc, RemoteError) and not re.search(
                    r'断开|连接|超时|正在关闭|正在更新|timed? ?out|reset|unavailable|closed|network|connection|1005[34]',
                    str(exc), re.I):
                raise
            previous = diary.data.get('submit_wait', {}).get('count', 0)
            delay = RETRY_DELAYS[min(previous, len(RETRY_DELAYS) - 1)]
            diary.update(submit_wait={'next': time.time() + delay, 'count': previous + 1, 'detail': str(exc)})
            return _interruption(state, exc)


def _progress(state, stage, detail='', delay=0, original=None):
    progress = {**(original or {}), 'status': stage, 'detail': str(detail), 'retry_after_seconds': delay}
    return state | {'workbench_progress': progress}


def _interruption(state, exc):
    kind = 'external_dependency' if isinstance(exc, (MissingDependency, FileNotFoundError)) else 'recovery_wait'
    return _progress(state, kind, str(exc), 15)


def _claim(diary, name, progress):
    # Persist the reservation before calling either remote worker. Polls after a crash
    # recheck the original job and cannot immediately issue a second retry.
    now = time.time()
    reached = max(0, progress.get('confirmed_count') or 0) if name != 'render' else max(0, progress.get('rendered_count') or 0)
    last = diary.data.get(name, {})
    if reached > last.get('reached', -1) or now >= last.get('restart_at', 0):
        last = {'count': 0, 'next': 0, 'reached': reached, 'restart_at': now + RETRY_WINDOW}
    delay = max(0, math.ceil(last['next'] - now))
    if delay or last['count'] >= len(RETRY_DELAYS):
        return False, delay, last['count']
    delay = RETRY_DELAYS[last['count']]
    last = last | {'count': last['count'] + 1, 'next': now + delay}
    diary.update(**{name: last})
    return True, delay, last['count']


def _recover_native(state, diary, progress):
    ident = state['workbench_batch_id']
    upload = progress.get('status') == 'delivery_stopped'
    stage = 'native_upload' if upload else 'render'
    attempt, delay, count = _claim(diary, stage, progress)
    if attempt:
        try:
            reply = call('control_batch', {'batch_id': ident, 'action': 'retry'})
            require(reply.get('batch_id') == ident, '工作台恢复回执来自其他批次')
            detail = '已按原批次重试，等待恢复结果'
        except (RemoteError, OSError, subprocess.TimeoutExpired) as exc:
            detail = str(exc)
        diary.update(last_recovery={'action': 'retry', 'detail': detail, 'count': count, 'batch_id': ident})
        return _progress(state, 'recovery_wait', detail, delay, progress)
    if delay:
        return _progress(state, 'recovery_wait', '等待原任务的重试结果', delay, progress)
    if upload and progress.get('render') == 'done':
        return _takeover(state, diary, offline=False)
    detail = progress.get('message') or '原任务连续重试后仍未完成出图'
    return _progress(state, 'recovery_exhausted', detail, max(1, math.ceil(diary.data[stage]['restart_at'] - time.time())), progress)


def _takeover(state, diary, offline):
    # An outage alone never transfers ownership. The packaged source verifier checks
    # the terminal durable queue and the actual running worker (or its exit).
    remaining = math.ceil(diary.data.get('backup_probe_after', 0) - time.time())
    if remaining > 0:
        return _progress(state, 'recovery_wait', '原上传仍归原工作台，等待同批恢复或备用通道可用', remaining)
    diary.update(backup_probe_after=time.time() + 45)
    capability = _capability('yuntu', call_yuntu)
    if not capability['available']:
        # A missing optional uploader must not suppress native polling/recovery.
        if (offline and diary.data.get('last_recovery', {}).get('kind') == 'external_dependency'
                and capability.get('kind') == 'external_dependency'):
            return _progress(state, 'external_dependency',
                             f"原工作台与已登记的备用工具均缺失：{diary.data['last_recovery']['detail']}；{capability['detail']}", 45)
        return _progress(state, 'recovery_exhausted', f'原工作台仍持有任务，备用通道暂不可用：{capability["detail"]}', 45)
    try:
        if 'data_root' not in diary.data:
            _pin_source(diary)
        origin = diary.data.get('source_api_base') or _source_origin()
        filename = release_to_yuntu(state, diary, capability['capabilities'], origin, offline, get_batch=call)
    except (FileNotFoundError, MissingDependency) as exc:
        return _progress(state, 'recovery_exhausted', f'原工作台仍持有任务，缺少备用接管文件：{exc}', 45)
    except (ValueError, OSError, KeyError, HTTPException, sqlite3.Error, subprocess.SubprocessError) as exc:
        return _progress(state, 'recovery_wait', f'保留原任务，等待可核实的独占交接：{exc}', 30)
    return _sync_backup(state, diary, filename)


def _confirm_backup_destination(backup, handoff):
    cap = _capability('yuntu', call_yuntu)
    if not cap['available']:
        if cap.get('kind') == 'external_dependency':
            raise MissingDependency(cap['detail'])
        raise ConnectionError(cap['detail'])
    current = cap['capabilities']
    if not backup.get('data_root') or Path(backup['data_root']) != Path(current['data_root']):
        raise MissingDependency('请恢复原备用云图数据目录，避免在不同的任务库重复上传')
    if current['service']['api_base'].rstrip('/') != handoff['source_api_base']:
        raise MissingDependency('备用云图服务来源已更换，请恢复原批工作台配置')


def _sync_backup(state, diary, filename):
    handoff = read(filename)
    backup = diary.data['backup']
    request_id = handoff['request_id']
    upload_id = backup.get('upload_id')
    try:
        args = {'upload_id': upload_id} if upload_id else {'request_id': request_id}
        try:
            query = call_yuntu('get_upload', args)
        except RemoteError as exc:
            if upload_id and '找不到本机云图补传任务' in str(exc):
                raise MissingDependency('原备用工作台没有此上传号，请恢复已登记的数据目录') from exc
            if upload_id or '找不到此请求登记的本机云图任务' not in str(exc):
                raise
            _confirm_backup_destination(backup, handoff)
            query = call_yuntu('submit_upload', {'manifest_path': str(filename), 'request_id': request_id})
        require(query.get('batch_id') == state['workbench_batch_id']
                and str(UUID(query['upload_id'])) == query['upload_id']
                and (not upload_id or query['upload_id'] == upload_id), '备用云图任务回执与原批次或上传号不符')
        if not upload_id:
            upload_id = query['upload_id']
            diary.update(backup=backup | {'upload_id': upload_id})
            # Only a get_upload result may attest completion, including when submit was a replay.
            query = call_yuntu('get_upload', {'upload_id': upload_id})
            require(query.get('upload_id') == upload_id and query.get('batch_id') == handoff['batch_id'],
                    '备用云图返回了其他任务')
        if query.get('ready_to_fill') is True:
            return copy_receipt(state, diary, 'yuntu', query, handoff)
        if query.get('status') == 'failed':
            if query.get('retryable') is not True:
                return _progress(state, 'external_dependency', query.get('error') or '备用云图任务异常，请核对原任务', 30, query)
            retry, delay, _ = _claim(diary, 'yuntu_retry', query)
            if retry:
                _confirm_backup_destination(backup, handoff)
                reply = call_yuntu('submit_upload', {'manifest_path': str(filename), 'request_id': request_id})
                require(reply.get('upload_id') == upload_id and reply.get('batch_id') == handoff['batch_id'],
                        '备用云图重试未返回原任务')
            return _progress(state, 'recovery_wait', query.get('error') or '备用云图将按原号恢复', delay or 30, query)
        if query.get('status') in {'paused', 'pausing'}:
            return _progress(state, 'external_pause', '备用云图已暂停，保留原上传号', 30, query)
        return _progress(state, 'uploading', '备用云图正在处理原请求', 8, query)
    except (OSError, RemoteError, MissingDependency, subprocess.TimeoutExpired) as exc:
        return _interruption(state, exc)
    except sqlite3.Error as exc:
        return _progress(state, 'recovery_wait', f'等待原备用数据库逐图回执可读：{exc}', 15)


def sync_cloud(batch_dir):
    directory = Path(batch_dir).resolve(strict=True)
    with exclusive(directory / '.htc-workbench.lock'):
        state = status(batch_dir)
        if state.get('production_paused') or 'cloud' in state or 'workbench_batch_id' not in state:
            return state
        try:
            _host(state)
        except MissingDependency as exc:
            return _interruption(state, exc)
        ident = state['workbench_batch_id']
        diary = Diary(directory, state)
        if proof := diary.data.get('receipt'):
            return record(batch_dir, 'cloud_ready', {'manifest': proof['path']})
        if filename := released_handoff(state, diary, pin_source=_pin_source):
            return _sync_backup(state, diary, filename)
        try:
            progress = call('get_batch', {'batch_id': ident, 'summary_only': True})
        except (OSError, subprocess.TimeoutExpired, RemoteError, MissingDependency) as exc:
            if isinstance(exc, RemoteError) and _not_found(exc, ident):
                return _progress(state, 'external_dependency', '原工作台找不到已受理的批次，请核对原机数据目录', 30)
            retry, delay, count = _claim(diary, 'disconnected', {})
            if retry:
                diary.update(last_recovery={'action': 'reconnect', 'detail': str(exc), 'count': count, 'batch_id': ident,
                             'kind':'external_dependency' if isinstance(exc, MissingDependency) else 'connection'})
            if not delay and count >= len(RETRY_DELAYS) and 'data_root' in diary.data:
                return _takeover(state, diary, offline=True)
            if isinstance(exc, MissingDependency) and 'data_root' in diary.data:
                return _progress(state, 'recovery_wait', f'保留原任务，复查原工作台与备用接管条件：{exc}', delay or 15)
            return _interruption(state, exc)
        require(progress.get('batch_id') == ident, '工作台轮询返回了其他批次')
        if 'disconnected' in diary.data:
            diary.remove('disconnected')
        if progress.get('status') == 'removed':
            return _progress(state, 'external_dependency', '原工作台队列标记此任务已移除，请恢复原任务记录', 30, progress)
        if progress.get('ready_to_fill') is True:
            if not progress.get('manifest_path'):
                progress = call('get_batch', {'batch_id': ident, 'offset': 0, 'limit': 200})
            require(progress.get('batch_id') == ident and progress.get('ready_to_fill') is True
                    and progress.get('manifest_path'), '工作台尚未返回本批完整回执')
            return copy_receipt(state, diary, 'taotu', progress, native=call)
        if progress.get('status') == 'done' and progress.get('upload') == 'ready':
            return _progress(state, 'external_dependency', '原上传已结束，但工作台确认数与计划图数不符，请核对原上传回执',
                             30, progress)
        paused = {'paused', 'pausing', 'upload_paused'}
        if progress.get('render') in paused | {'stopped'} or progress.get('upload') in paused:
            return _progress(state, 'external_pause', '原工作台记录暂停，保留任务供同批恢复', 30, progress)
        if progress.get('status') in {'partial', 'failed', 'interrupted', 'delivery_stopped'}:
            return _recover_native(state, diary, progress)
        if progress.get('status') == 'pending':
            due = diary.data.get('queue_check', 0)
            if due and time.time() >= due:
                # Native start respects both the shared FIFO and a held queue. A restart
                # leaves its pending head idle until this scoped operation is received.
                reply = call('control_batch', {'batch_id': ident, 'action': 'start'})
                require(reply.get('batch_id') == ident, '工作台排队回执来自其他批次')
                progress = progress | {'blocked_by': reply.get('blocked_by')}
            if not due or time.time() >= due:
                diary.update(queue_check=time.time() + 30)
        return state | {'workbench_progress': progress}
