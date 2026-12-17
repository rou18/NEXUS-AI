"""Connect an approved board project to the existing isolated delivery path."""
import hashlib
import json
import re
import zipfile
from pathlib import Path

from . import delivery, workforce
from .state import Blocked, digest


def supported_kind(request):
    # These are the existing product contracts, not a universal app generator.
    text = str(request).casefold()
    if (('지출' in text or 'expense' in text)
            and re.search(r'웹|web', text) and 'sqlite' in text):
        return 'expense-app'
    if ('sqlite' in text and re.search(r'업무\s*관리|task\s*(?:board|manage)', text)
            and re.search(r'웹|web', text)):
        return 'web-app'
    return None


def contract_for(task):
    kind = task.get('delivery_kind')
    if kind not in delivery.CONTRACTS:
        raise Blocked('지원하지 않는 보드 납품 계약')
    contract = delivery.CONTRACTS[kind]
    if task.get('delivery_contract_hash') != digest(contract):
        raise Blocked('납품 계약이 변경되었습니다. 계획을 다시 확인해야 합니다')
    return contract


def requirements(kind):
    features = delivery.CONTRACTS[kind]['features']
    if kind == 'expense-app':
        # The ten approved requirements stay one-to-one in the contract and in
        # the delivered requirement mapping (R1..R10). For the plan they are
        # grouped into the eight criteria the planner maps reliably: the UI
        # convention is part of the register/list surface, so it travels with
        # D1 instead of staying a separate unmapped criterion.
        groups = ((0, 3, 9), (1,), (2,), (4,), (5,), (6,), (7,), (8,))
        return [{'id': 'D' + str(index + 1),
                 'text': '; '.join(features[item] for item in group)
                 + ('; 모든 기준은 기존 웹 앱 UI 규약(HTML 폼, data-field, '
                    'data-expense-id)을 재사용한다' if index == 0 else '')}
                for index, group in enumerate(groups)]
    # UI/API and their delivered test/run documentation form one deliverable.
    # All nine contract features remain present in eight explicit criteria.
    texts = features[:5] + [features[5] + '; ' + features[6]] + features[7:]
    return [{'id': 'D' + str(i + 1), 'text': text} for i, text in enumerate(texts)]


def blueprint(task):
    """The plan for a registered delivery contract: one step, fixed files.

    A delivery contract already names every file and every acceptance
    criterion, so asking the model to re-derive them produced unmapped
    criteria and repeated paths in two steps. This is the same registered
    workflow the CH02 blueprint uses: the model writes the code, a human still
    reviews and approves this exact plan before anything is generated.
    """
    kind = task.get('delivery_kind')
    contract = delivery.CONTRACTS.get(kind)
    if not contract:
        raise Blocked('지원하지 않는 보드 납품 계약')
    criteria = requirements(kind)
    paths = list(contract['required'])
    checks = []
    for path in paths:
        if path.startswith('tests/') and path.endswith('.py'):
            checks.append({'kind': 'python_test', 'path': path})
        elif path.endswith('.py'):
            checks.append({'kind': 'python_syntax', 'path': path})
        else:
            checks.append({'kind': 'text_nonempty', 'path': path})
    goal = ('승인된 납품 계약을 표준 라이브러리만으로 구현하고 기능 시험을 함께 작성한다. '
            + '; '.join(contract['features']))
    # The step goal has a byte limit, and Korean is multibyte.
    while len(goal.encode('utf-8')) > 1700:
        goal = goal[:-100]
    summary = ('%s 계약 구현: %s. %d개 파일을 한 단계에서 작성하고 컨테이너 인수 검사·실제 '
               '브라우저·독립 QA·ZIP은 납품 엔진이 수행한다.'
               % (kind, ', '.join(contract['features'][:2]), len(paths)))
    return {'summary': summary[:400], 'requirements': criteria,
            'steps': [{'id': 'implement', 'title': '계약 구현과 전달 시험',
                       'goal': goal, 'paths': paths, 'checks': checks,
                       'requirement_ids': [row['id'] for row in criteria]}]}


def validate_plan(task, plan):
    contract = contract_for(task)
    if plan.get('requirements') != requirements(task['delivery_kind']):
        raise Blocked('납품 계획의 필수 완료 기준이 변경되거나 누락됐습니다')
    paths = [p for step in plan['steps'] for p in step['paths']]
    if set(paths) != set(contract['required']) or len(paths) != len(set(paths)):
        raise Blocked('납품 계획은 계약의 파일을 각각 한 번 포함해야 합니다: ' + ', '.join(contract['required']))


def result_files(task, broker):
    names = set((task.get('delivery') or {}).get('files', {})) | {'delivery.zip'}
    if not names or not task.get('delivery'):
        raise Blocked('납품 결과 기록이 없습니다')
    result = {}
    for name in sorted(names):
        path = broker.path(name)
        if not path.is_file():
            raise Blocked('납품 파일이 없습니다: ' + name)
        result[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _verify_report(report, task, broker, archive):
    if (report.get('status') != 'DELIVERED' or report.get('kind') != task['delivery_kind']
            or not report.get('qa', {}).get('approved') or not report.get('files')):
        raise Blocked('독립 QA를 통과한 납품 기록이 없습니다')
    checks = (report.get('qa_acceptance') or {}).get('checks') or []
    if not checks or any(row.get('ok') is not True for row in checks):
        raise Blocked('독립 인수 검사 결과가 불완전합니다')
    expected = {name: row['sha256'] for name, row in report['files'].items()}
    if report['qa_acceptance'].get('sha256') != digest(expected):
        raise Blocked('독립 QA의 소스 해시와 납품 파일이 다릅니다')
    for name, sha in expected.items():
        path = broker.path(name)
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != sha:
            raise Blocked('검증 후 생성 파일이 변경됐습니다: ' + name)
    if not archive.is_file() or hashlib.sha256(archive.read_bytes()).hexdigest() != report['artifact']['sha256']:
        raise Blocked('ZIP 해시가 일치하지 않습니다')
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.namelist()
        audit = {name: sha for name, sha in (report.get('report_files') or {}).items()}
        wanted = ({'manifest.json'} | {'payload/' + n for n in expected}
                  | {'report/' + n for n in audit})
        if len(entries) != len(set(entries)) or set(entries) != wanted:
            raise Blocked('ZIP 파일 목록이 일치하지 않습니다')
        manifest = json.loads(bundle.read('manifest.json'))
        if manifest.get('files') != report['files'] or any(
                hashlib.sha256(bundle.read('payload/' + name)).hexdigest() != sha for name, sha in expected.items()):
            raise Blocked('ZIP 내용이 검증된 소스와 다릅니다')
        # The audit bundle is engine-authored evidence, so it must still be
        # bound to the recorded hashes; a swapped report is refused.
        for name, sha in audit.items():
            if hashlib.sha256(bundle.read('report/' + name)).hexdigest() != sha:
                raise Blocked('ZIP 검증 보고서 해시가 다릅니다: ' + name)
        if audit:
            requirements = json.loads(bundle.read('report/requirements.json'))
            if requirements.get('all_ok') is not True:
                raise Blocked('ZIP 요구사항 중 통과하지 않은 항목이 있습니다')


def run(coordinator, task):
    """Called under Coordinator's project runner lock after the plan gate."""
    store = coordinator.store
    broker = coordinator.broker_for(task)
    validate_plan(task, task['project_plan'])
    if task.get('accepted_plan') != task['plan_hash']:
        raise Blocked('납품 전에 현재 계획 승인이 필요합니다')
    slug = broker.root.name
    assignment = workforce._assignment('project', store, task_id=task['id'])
    owners = {row['step']: row['agent_id'] for row in assignment}
    task['workforce'] = {'kind': 'project', 'status': 'RUNNING', 'assignment': assignment,
        'steps': [dict(id=step, owner=owners.get(step, owner), purpose=purpose,
                       depends_on=deps, status='COMPLETED' if step in ('decompose', 'plan') else 'PENDING')
                  for step, owner, purpose, deps in workforce._steps('project', '')]}
    task.update(status='RUNNING', delivery_task_id='deliver:' + slug,
                next_action='승인된 계획으로 T2 개발·Docker 빌드·T5 기능 시험·T4 독립 QA·ZIP 납품을 실행합니다.')
    store.save(task)
    store.event(task['id'], 'board_delivery_started', {'delivery_task_id': task['delivery_task_id'], 'plan_hash': task['plan_hash']})
    workforce._activity(store, task['id'], assignment, 'assigned', task['next_action'])
    workforce._activity(store, task['id'], [row for row in assignment if row['step'] == 'implement'], 'running', '로컬 모델 코드 생성')
    try:
        report_path = store.root / 'artifacts' / (slug + '-report.json')
        archive = store.root / 'artifacts' / (slug + '.zip')
        report = json.loads(report_path.read_text(encoding='utf-8')) if report_path.is_file() else {}
        if report.get('status') != 'DELIVERED':
            request = task['original_goal'] + '\n승인된 완료 기준:\n' + '\n'.join(r['text'] for r in task['project_plan']['requirements'])
            report = delivery.develop(store, slug=slug, kind=task['delivery_kind'], request=request,
                workspace=str(coordinator.broker.root), worker=owners['implement'], reviewer=owners['qa'],
                # A 14B coder sometimes returns a byte-identical file on a repair;
                # develop varies the sampler per attempt, so the bounded budget is
                # one more sample, never an unlimited loop. Still 1..4.
                max_attempts=4, resume=broker.root.is_dir() and any(broker.root.iterdir()))
        _verify_report(report, task, broker, archive)
        # The user receives the exact audited ZIP alongside the source.
        output = broker.path('delivery.zip')
        temp = broker.path('delivery.zip.tmp')
        temp.write_bytes(archive.read_bytes())
        temp.replace(output)
        task['delivery'] = report
        task['result_files'] = result_files(task, broker)
        task['result_hash'] = digest({'plan': task['plan_hash'], 'files': task['result_files']})
        task.setdefault('evidence', {})['project_checks'] = [
            {'kind': 'delivery_acceptance', 'path': ('tests/test_app.py' if row['name'] == 'unittest_suite' else 'README.md' if row['name'].startswith('readme_') else 'app.py'), 'passed': row['ok'], 'name': row['name'], 'detail': row.get('detail')}
            for row in report['qa_acceptance']['checks']]
        task['evidence']['project_checks'].append({'kind': 'zip_manifest_sha256', 'path': 'delivery.zip', 'passed': True, 'sha256': report['artifact']['sha256']})
        task['workforce']['status'] = 'COMPLETED'
        for step in task['workforce']['steps']:
            step['status'] = 'COMPLETED'
        task.update(status='REVIEW_REQUIRED', step_cursor=len(task['project_plan']['steps']),
                    next_action='T5·T4 검수와 ZIP 해시 검증을 통과했습니다. delivery.zip을 검토해 주세요. 사용자 완료 승인은 아직 없습니다.')
        store.event(task['id'], 'board_delivery_review_required', {'zip': str(output), 'sha256': report['artifact']['sha256'], 'result_hash': task['result_hash']})
        workforce._activity(store, task['id'], assignment, 'completed', task['next_action'])
    except (Blocked, OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        # A failed primary check is evidence too; do not hide it merely
        # because independent QA/ZIP creation was never reached.
        try:
            failed_report = json.loads(report_path.read_text(encoding='utf-8')) if report_path.is_file() else {}
        except (OSError, ValueError):
            failed_report = {}
        if failed_report.get('status') != 'FAILED':
            failed_report = {'slug': slug, 'kind': task['delivery_kind'], 'status': 'FAILED',
                             'reason': str(exc), 'attempts': []}
        delivery.annotate_report(failed_report)
        for failure in failed_report['failures']:
            failure['engine_task_id'] = task['id']
        task['delivery'] = failed_report
        task['result_hash'] = None
        task['result_files'] = {}
        task.setdefault('evidence', {})['project_checks'] = [
            {'kind': 'delivery_acceptance', 'name': row['name'], 'passed': row.get('ok') is True,
             'path': delivery._check_file(delivery.CONTRACTS[task['delivery_kind']], row['name']),
             'detail': row.get('detail')}
            for row in failed_report['validation']['checks']]
        task['evidence']['delivery_failures'] = failed_report['failures']
        task.update(status='BLOCKED', next_action='자율 납품 차단: ' + str(exc)[:1500])
        task['workforce']['status'] = 'BLOCKED'
        store.event(task['id'], 'board_delivery_blocked', {'reason': str(exc)[:1500]})
    store.save(task)
    return task
