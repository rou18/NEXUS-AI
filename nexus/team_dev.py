"""Staff each approved project step using its actual deliverables."""
from concurrent.futures import ThreadPoolExecutor, wait
import posixpath
import re
from uuid import uuid4

from .state import Blocked, Store, digest


ROLES = ('developer', 'tester', 'api_engineer', 'ui_designer', 'integration', 'analyst',
         'documentation', 'data_engineer', 'security_reviewer', 'accessibility', 'operations')
ASSIGN_SYSTEM = """Staff the current work package according to its goal, chapter, required capabilities and outputs.
Choose as many individual specialists as the work actually requires. Separate distinct concerns,
e.g. data logic, API integration, UI/presentation, accessibility, and independent testing.
Group tightly coupled files when the same specialist should own them. A role may have multiple people.
Exactly partition the supplied paths: each path has exactly one owner. Each node_test file belongs
to a tester. A tester writes only test files. Use one person for a single deliverable.
Specify one shared interface (module names, exact exports, signatures, return values, error behavior).
Respect existing interfaces. Use concise Korean instructions. Never grant permissions."""
def assignment_schema(contract):
    """Shape the model's choices to the approved step; roster() checks the resulting partition."""
    paths = contract['paths']
    tests = {check['path'] for check in contract['checks'] if check['kind'] == 'node_test'}
    roles = list(ROLES)
    if not tests:
        roles.remove('tester')
    elif tests == set(paths):
        roles = ['tester']
    owned = {'type':'array', 'minItems':1, 'maxItems':len(paths), 'items':{'enum':paths}}
    member = {'type':'object', 'additionalProperties':False, 'required':['role','paths','assignment'],
              'properties':{'role':{'enum':roles}, 'paths':owned, 'assignment':{'type':'string'}}}
    staff = {'type':'array', 'minItems':1, 'maxItems':len(paths), 'items':member}
    return {'type':'object', 'additionalProperties':False, 'required':['assignments','interface'],
            'properties':{'interface':{'type':'string'}, 'assignments':staff}}


def _named_path(text, path):
    """Match a whole file path, so app.py does not match tests/test_app.py."""
    return re.search(r'(?<![\w.-])' + re.escape(path) + r'(?![\w.-])',
                     text) is not None


def repair_targets(reason, paths, tests=()):
    """Files to rewrite for one repair: the failing file(s), not the whole step.

    Rewriting every file on each repair wastes the free-model call budget and
    can break a file that already passed. The failure text names the file when
    it can; a test-shaped failure (assert/expected/actual/line) targets the test
    files; otherwise every path is rewritten because the failing file is unknown.
    """
    text = str(reason)
    named = [path for path in paths if _named_path(text, path)]
    if named:
        return named
    if tests and re.search(r'assert|expected|actual|line \d+|test', text, re.I):
        return [path for path in paths if path in tests]
    return list(paths)


def compatible(contract):
    paths = contract['paths']
    return (1 <= len(paths) <= 8 and all(path.endswith(('.mjs','.js','.html','.css','.md')) for path in paths))


def activity(store, task, run, role, model, status, assignment, detail='', member=None):
    store.event(task, 'team_activity', {
        'run_id': run, 'agent_id': run + ':' + (member or role), 'role': role, 'model': model,
        'status': status, 'assignment': assignment, 'detail': detail,
    })


def roster(proposal, paths, tests):
    if (not isinstance(proposal, dict) or set(proposal) != {'interface', 'assignments'}
            or not isinstance(proposal['interface'], str) or not 1 <= len(proposal['interface'].strip()) <= 2400):
        raise Blocked('팀장의 작업 인터페이스 누락')
    members = proposal['assignments']
    if not isinstance(members, list) or not 1 <= len(members) <= len(paths):
        raise Blocked('팀장의 배정 인원이 작업 범위와 일치하지 않습니다')
    owned = []
    for member in members:
        if (not isinstance(member, dict) or set(member) != {'role','assignment','paths'}
                or member['role'] not in ROLES or not isinstance(member['assignment'], str)
                or not 1 <= len(member['assignment'].strip()) <= 1400
                or not isinstance(member['paths'], list) or not member['paths']
                or any(not isinstance(path, str) or path not in paths for path in member['paths'])):
            raise Blocked('허용 범위 밖의 팀 배정입니다')
        if any((path in tests) != (member['role'] == 'tester') for path in member['paths']):
            raise Blocked('테스트 파일에는 독립 테스트 담당자가 필요합니다')
        owned.extend(member['paths'])
    if sorted(owned) != sorted(paths):
        raise Blocked('각 승인 파일에는 한 명의 담당자가 필요합니다')
    return members


def develop(router, task, content):
    from .local import MODEL, call_limit
    from .models import Router

    from .staffing import require_execution
    require_execution(router.store, 'T2', task.get('id'), task.get('workspace'))
    contract = content['accepted_contract']
    child, parent = task['id'], task.get('parent_id')
    if not parent or digest(contract) != task.get('contract_hash'):
        raise Blocked('협업에는 승인된 프로젝트 단계가 필요합니다')
    project = router.store.task(parent)
    if not project.get('accepted_plan') or project['accepted_plan'] != digest(project['project_plan']):
        raise Blocked('팀 개발 계획의 승인을 확인할 수 없습니다')
    steps = project['project_plan']['steps']
    index = project.get('step_cursor')
    children = project.get('children', [])
    if (type(index) is not int or not 0 <= index < min(len(steps), len(children)) or children[index] != child):
        raise Blocked('팀 개발 작업과 승인된 상위 단계가 일치하지 않습니다')
    step = steps[index]
    requirements = [item for item in project['project_plan']['requirements'] if item['id'] in step['requirement_ids']]
    if (task.get('step_id') != step['id'] or contract != {'paths': step['paths'], 'checks': step['checks'],
                                                          'requirements': requirements}):
        raise Blocked('팀 개발 파일과 검사 범위가 승인된 상위 계획과 다릅니다')
    router.store.event(child, 'team_dev_enabled', {'paths': contract['paths']})
    # A repair rewrites only the failing file(s); already passing files are
    # reused from the draft instead of spending a model call on them.
    tests_all = {c['path'] for c in contract['checks'] if c['kind'] == 'node_test'}
    targets = (repair_targets(content.get('goal'), contract['paths'], tests_all)
               if task.get('draft_plan') else list(contract['paths']))
    used = router.store.db.execute("SELECT count(*) FROM events WHERE task=? AND kind='local_start'", (child,)).fetchone()[0]
    if used + 2 + len(targets) > call_limit(router.store, child):
        raise Blocked('팀 작성·검수 호출 한도 소진: 이번 시도에 필요한 호출 '
                      f'{used + 2 + len(targets)}회가 남은 예산을 넘습니다')
    run = uuid4().hex
    lead = router.config.get('local_model', MODEL)
    coder = router.config.get('local_worker_model', lead)
    lead_assignment = '파트별 인력 배정 및 제출물 통합'
    activity(router.store, parent, run, 'lead', lead, 'running', lead_assignment, task['original_goal'][:400])
    tests = {c['path'] for c in contract['checks'] if c['kind'] == 'node_test'}
    files = dict(content.get('project', {}).get('files', {}))
    before = router.file_reader(contract['paths']) if router.file_reader else None
    if task.get('draft_plan'):
        content = dict(content, draft_files={a['path']:a['text'] for a in task['draft_plan']['actions'] if a['kind']=='write'})
        files.update(content['draft_files'])
    try:
        assignment = router.call('team_assign', {
            'goal': content['goal'], 'chapter': project.get('chapter'), 'step':step.get('title'), 'contract': contract,
            'existing_exports': {p:[line[:240] for line in files.get(p,'').splitlines()
                                    if line.lstrip().startswith('export ')][:12] for p in contract['paths']},
        }, child)
        members = roster(assignment, contract['paths'], tests)
        for index, member in enumerate(members):
            activity(router.store,parent,run,member['role'],coder,'queued',
                     ', '.join(member['paths']) + ' — ' + member['assignment'], member='member-'+str(index+1))

        def author(index, member):
            role, paths = member['role'], [p for p in member['paths'] if p in targets]
            member_id = 'member-' + str(index+1)
            if not paths:
                return []  # this member's files already passed; reuse them
            store = Store(router.store.root, stop_source=router.store.stop_source)
            try:
                local = Router(store, router.config, allow_cloud=False)
                assignment_text = ', '.join(paths) + ' — ' + member['assignment']
                store.check_stop()
                activity(store, parent, run, role, coder, 'running', assignment_text, member=member_id)
                proposals = []
                dependencies = dict(files)
                for path in sorted(paths, key=lambda p:p.endswith('.html')):
                    store.check_stop()
                    packet = router.file_packet(content, dependencies, tests, path)
                    packet['shared_interface'] = assignment['interface']
                    packet['assigned_work'] = member['assignment']
                    if role == 'tester':
                        modules = [p for p in contract['paths'] if p not in tests and p.endswith(('.js', '.mjs'))]
                        packet['test_instruction'] = ('Import the real developer module and call its exported API in assertions. '
                                                      'Never define the implementation in the test. Module paths relative to this test: ' +
                                                      ', '.join('./' + posixpath.relpath(p, posixpath.dirname(path) or '.') for p in modules))
                    result = local.call('worker', packet, child)
                    actions = result.get('actions') if isinstance(result, dict) else None
                    if (not isinstance(actions, list) or len(actions) != 1 or not isinstance(actions[0], dict)
                            or set(actions[0]) != {'kind','path','text'} or actions[0].get('path') != path or actions[0].get('kind') != 'write'
                            or not isinstance(actions[0].get('text'), str) or not actions[0]['text'].strip()):
                        raise Blocked('팀 제출 파일이 승인된 담당 파일과 일치하지 않습니다')
                    proposals.extend(actions)
                    dependencies[path] = actions[0]['text']
                activity(store, parent, run, role, coder, 'completed', assignment_text, '작성한 파일 제출: ' + ', '.join(paths), member_id)
                return proposals
            except BaseException as exc:
                activity(store, parent, run, role, coder, 'blocked', ', '.join(paths), str(exc)[:500], member_id)
                raise
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=2, thread_name_prefix='nexus-develop') as pool:
            futures = [pool.submit(author, index, member) for index, member in enumerate(members)]
            try:
                wait(futures)
            except KeyboardInterrupt:
                router.store.stop()
                raise
            actions = [a for future in futures for a in future.result()]
        router.store.check_stop()
        if before is not None and router.file_reader(contract['paths']) != before:
            raise Blocked('팀 작성 중 승인된 파일이 바뀌었습니다. 새 내용을 확인한 뒤 재개하세요.')
        activity(router.store, parent, run, 'lead', lead, 'merging', lead_assignment,
                 f'{len(members)}명 제출물을 결합해 실행 검사와 독립 검수에 전달')
        router.store.event(child, 'team_candidate', {'run_id':run, 'parent_id':parent,
                                                     'files': [a['path'] for a in actions]})
        return {'summary':f'{len(members)}명 담당자의 통합 제안', 'actions':actions, 'checks':contract['checks']}
    except BaseException as exc:
        activity(router.store, parent, run, 'lead', lead, 'blocked', lead_assignment, str(exc)[:500])
        raise


def report_validation(store, task, state, message):
    """Attach actual broker/validator outcomes to the corresponding office run."""
    if not task.get('parent_id'):
        return
    row = store.db.execute(
        "SELECT json_extract(data,'$.run_id') FROM events WHERE task=? AND kind='team_candidate' ORDER BY seq DESC LIMIT 1",
        (task['id'],)).fetchone()
    if row:
        info = store.db.execute(
            "SELECT json_extract(data,'$.model') FROM events WHERE task=? AND kind='team_activity' "
            "AND json_extract(data,'$.agent_id')=? LIMIT 1", (task['parent_id'], row[0] + ':lead')).fetchone()
        if info:
            activity(store, task['parent_id'], row[0], 'lead', info[0], state, '개발·테스트 통합 검증', message[:500])
