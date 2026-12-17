"""Build review evidence from the approved project and use only the local model route."""
import hashlib

from .local import MODEL
from .models import Router
from .state import Blocked, Store, canonical, redact
from .team import SPECIALTIES, SYSTEMS, run_review as run_team


def _excerpt(text, byte_limit):
    return text.encode('utf-8')[:byte_limit].decode('utf-8', errors='ignore')


def _append_within_budget(context, key, item):
    context[key].append(item)
    if len(canonical(context).encode('utf-8')) <= 6100:
        return True
    context[key].pop()
    return False


def _evidence(broker, task, request):
    plan = task['project_plan']
    paths = list(dict.fromkeys(name for step in plan['steps'] for name in step['paths']))
    history = task.get('evidence', {}).get('project_checks', [])
    context = {
        'task_id': task['id'], 'chapter':task.get('chapter'), 'request_excerpt': _excerpt(redact(request), 600),
        'goal': _excerpt(task['original_goal'], 400), 'status': task['status'],
        'plan_summary': _excerpt(plan['summary'], 480), 'approved_steps': len(plan['steps']),
        'finished_steps': task.get('step_cursor', 0),
        'criteria': [_excerpt(item['text'], 135) for item in plan['requirements']],
        'approved_path_count': len(paths), 'files': [], 'historical_check_count': len(history),
        'historical_checks': [], 'scope': 'Approved paths only. Checks are saved results from a previous run. '
        'File excerpts may omit implementation. A missing result_match is unverified.',
    }
    # Reserve space for actual source alongside the previous check results.
    for check in history[:12]:
        summary = {key: check[key] for key in ('kind', 'path', 'passed', 'tests') if key in check}
        if check.get('acceptance_scope'):
            summary['scope'] = _excerpt(check['acceptance_scope'], 100)
        if len(canonical(context).encode()) + len(canonical(summary).encode()) > 3500:
            break
        context['historical_checks'].append(summary)
    expected = task.get('result_files', {})
    for name in paths:
        broker.store.check_stop()
        try:
            content = broker.read(name)
        except FileNotFoundError:
            observation = {'path': name, 'present': False, 'result_match': False if name in expected else None}
        except (UnicodeError, OSError) as exc:
            raise Blocked('승인된 결과 파일을 읽을 수 없습니다: ' + name) from exc
        else:
            data = content.encode('utf-8')
            checksum = hashlib.sha256(data).hexdigest()
            observation = {'path': name, 'present': True, 'sha256': checksum, 'bytes': len(data),
                           'result_match': checksum == expected[name] if name in expected else None,
                           'excerpt': _excerpt(redact(content), 650)}
        if not _append_within_budget(context, 'files', observation):
            break
    return context


def run_review(coordinator, current, request, progress=None):
    config = dict(coordinator.router.config)
    if coordinator.provider != 'local' or config.get('mode') != 'local':
        raise Blocked('팀 검토는 로컬 모델을 선택한 상태에서 실행할 수 있습니다.')
    if not current or not current.get('id'):
        raise Blocked('팀이 검토할 승인된 프로젝트가 필요합니다.')
    store = coordinator.store
    with store.lock('project-runner.lock'):
        with store.lock():
            store.check_stop()
            task = store.task(current['id'])
            if (task.get('kind') != 'project' or not task.get('project_plan') or
                    not task.get('accepted_plan') or task['accepted_plan'] != task.get('plan_hash')):
                raise Blocked('표시된 프로젝트 계획을 승인한 후 팀 검토를 요청하세요.')
            coordinator._binding(task)
            context = _evidence(coordinator.broker, task, request)

        def invoke(role, packet, run_id):
            connection = Store(store.root, stop_source=store)
            try:
                return Router(connection, config).call(role, packet, run_id)
            finally:
                connection.close()

        def emit(kind, data):
            store.event(task['id'], kind, data)
            if progress and kind == 'team_activity' and data['status'] == 'running':
                label = SPECIALTIES.get(data['role'], '팀장')
                progress(f"{label} ({data['model']}) — {data['assignment']}")

        models = {role: config.get('local_model', MODEL) for role in SYSTEMS}
        models['team_code'] = config.get('local_worker_model', MODEL)
        return run_team(context, invoke=invoke, check_stop=store.check_stop, request_stop=store.stop,
                        models=models, emit=emit)
