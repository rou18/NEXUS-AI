"""Bounded orchestrator. Model results are proposals, never authority."""
import difflib

from .broker import run_checks, validate_plan
from .state import Blocked, digest
from .project import (context, snapshot, hashes, check_plan, verify_context, checkpoint,
                       scope_paths, workspace_hashes)
from .repair import Repair, classify
from .team_dev import report_validation

# Bounded auto-revision is reserved for content defects the Worker can repair while keeping the
# approved paths and checks. Policy, transport, STOP, credential and infrastructure failures are
# deliberately absent: they surface as BLOCKED for a human instead of consuming revision attempts.
_FIXABLE_VALIDATION_PREFIXES = (
    'Container development check failed:',
    'Missing required check files:',
    'Python test must',
    'Python test did not',
    'Python test reported failures',
    'Python test file has a syntax error',
    'Python 검증 실패',
    # Deterministic content defects the Worker can repair (C-1): a CDN link or
    # an absolute path in the static build is fixed locally, not a policy stop.
    'Static build references must be local relative files',
    'Static reference traversal is forbidden',
    'Missing static reference:',
)


def _fixable_validation(reason) -> bool:
    return str(reason).startswith(_FIXABLE_VALIDATION_PREFIXES)


def worker_goal(task):
    """The step goal plus the original request and its criteria.

    A step goal is the planner's paraphrase. Passing the pinned request and
    the criteria this step owns keeps the worker from drifting away from what
    the user asked for, and survives every repair attempt.
    """
    goal = str(task.get('goal') or '')
    context = task.get('request_context') or {}
    if context.get('request'):
        goal += ('\n\n[원본 요청 — 이 내용을 보존하세요]\n'
                 + str(context['request'])[:2000])
    requirements = [str(row)[:300] for row in context.get('requirements') or []
                    if str(row).strip()][:8]
    if requirements:
        goal += ('\n\n[이 단계가 충족해야 하는 완료 기준]\n'
                 + '\n'.join('- ' + row for row in requirements))
    return goal


def _workspace_files(broker, task):
    """Names of the files this task can actually see, for repair feedback."""
    try:
        files = snapshot(broker)
    except Blocked:
        files = snapshot(broker, paths=scope_paths(task))
    return list(files)


def merge_draft(previous, revised):
    """Retain earlier, unapplied file proposals when a repair supplies only a delta."""
    changed = {a['path'] for a in revised['actions'] if a['kind'] == 'write'}
    actions = [a for a in previous['actions'] if a['kind'] == 'write' and a['path'] not in changed] + revised['actions']
    revised_paths = {c['path'] for c in revised['checks']}
    checks = [c for c in previous['checks'] if c['path'] not in revised_paths] + revised['checks']
    return {'summary': revised['summary'], 'actions': actions, 'checks': checks}


def apply_contract(task, plan):
    contract = task.get('contract')
    if contract is None: return plan
    if digest(contract) != task.get('contract_hash'):
        raise Blocked('확인된 하위 작업 기준이 변경됐습니다')
    allowed = set(contract['paths'])
    if any(a['kind'] not in ('read', 'write') or a.get('path') not in allowed for a in plan['actions']):
        raise Blocked('확인된 프로젝트 단계 밖의 파일이나 명령을 제안했습니다')
    if any(c['path'] not in allowed for c in plan['checks']):
        raise Blocked('현재 단계와 관계없는 검사입니다')
    # Human-reviewed expectations are added unchanged, even if Worker weakens its own tests.
    checks = list(plan['checks'])
    for check in contract['checks']:
        if check not in checks: checks.append(check)
    return dict(plan, checks=checks)


class Engine:
    def __init__(self, store, broker, model, max_revisions=1):
        if not 0 <= max_revisions <= 2:
            raise ValueError('max_revisions must be 0..2')
        self.store, self.broker, self.model = store, broker, model
        self.max_revisions = max_revisions
        if hasattr(model, 'context_reader'):
            model.context_reader = lambda goal: context(broker, goal)
        if hasattr(model, 'file_reader'):
            model.file_reader = lambda paths: {p:broker.read(p) for p in paths if broker.path(p).exists()}

    def run(self, goal, broker=None):
        return self.resume(self.store.create(goal), broker=broker)

    def resume(self, ident, broker=None):
        # The coordinator passes the project's own workspace broker; a single
        # shared sandbox stays the default for library and CLI callers.
        broker = broker or self.broker
        with self.store.lock():
            task = self.store.task(ident)
            if task['status'] in ('COMPLETED', 'ROLLED_BACK', 'FAILED'):
                return task
            try:
                provider = getattr(self.model, 'config', {'mode': 'mock'}).get('mode', 'mock')
                if task.get('provider') and task['provider'] != provider:
                    raise Blocked('작업 재개 중 공급자 변경 금지: 새 작업을 생성하세요')
                task['provider'] = provider
                if hasattr(self.model, 'context_reader'):
                    # A step reads only its own contract paths, not every file
                    # left in the shared workspace by earlier tasks.
                    self.model.context_reader = lambda goal, t=task: context(
                        broker, goal, paths=scope_paths(t))
                # SPRINT 18-C2: finite repair budget (content/strategy) instead
                # of one shared revision slit for every kind of defect.
                repair = Repair(task, enabled=bool(self.max_revisions))
                self.store.check_stop()
                if task.get('contract') is not None and digest(task['contract']) != task.get('contract_hash'):
                    raise Blocked('확인된 하위 작업 기준이 변경됐습니다')
                if task.get('workspace') and task['workspace'] != str(broker.root):
                    raise Blocked('작업 폴더 변경으로 재개 차단')
                task['workspace'] = str(broker.root)
                if task.get('pending_candidate') and not task.get('approved_plan'):
                    task['plan']=None
                while task['plan'] is None:
                    if task.get('pending_candidate'):
                        task['plan']=task.pop('pending_candidate')
                        verify_context(broker,task)
                    else:
                        if task['attempts'] >= repair.attempts_limit:
                            raise Blocked('작업 수정 횟수 소진: ' + repair.summary())
                        task['attempts'] += 1
                        task['next_action'] = 'worker'
                        self.store.save(task)
                        try:
                            task['plan'] = self.model.worker(
                                worker_goal(task), ident)
                        except Blocked:
                            # API outage is not a revision; request budget remains consumed.
                            task['attempts'] -= 1
                            raise
                    try:
                        validate_plan(task['plan'], broker)
                    except Blocked as exc:
                        if str(exc) == 'Invalid development check schema' and repair.allow_repair(exc):
                            self.store.event(ident, 'revision_requested', {'reason':str(exc)})
                            self.store.event(ident, 'repair_attempt', {
                                'kind': classify(exc), 'reason': str(exc)[:500],
                                'budget': repair.summary()})
                            task['goal'] += '\n검사 형식 오류를 수정하세요. node_syntax/node_test/web_build는 kind,path만, browser_text는 kind,path,expected만 사용합니다. 승인된 검사와 파일 목표를 유지하세요.'
                            task['plan'] = None
                            self.store.save(task)
                            continue
                        raise
                    if task.get('draft_plan'):
                        task['plan'] = merge_draft(task['draft_plan'], task['plan'])
                        validate_plan(task['plan'], broker)
                    task['plan'] = apply_contract(task, task['plan'])
                    validate_plan(task['plan'], broker)
                    self.store.event(ident, 'candidate', {'attempt': task['attempts'], 'plan': task['plan']})
                    task['context_hashes'], task['context_scope'] = workspace_hashes(
                        broker, task)
                    staged = {a['path']: a['text'] for a in task['plan']['actions'] if a['kind'] == 'write'}
                    task['next_action'] = 'validator'
                    self.store.save(task)
                    try:
                        missing = sorted({c['path'] for c in task['plan']['checks']} -
                                         (set(staged) | set(task['context_hashes'])))
                        if missing:
                            raise Blocked('Missing required check files: ' + ', '.join(missing))
                        checks = check_plan(broker, task['plan'], ident, preflight=True)
                    except Blocked as exc:
                        # Repair omitted test files or failed tests; never retry STOP/policy/infrastructure errors.
                        report_validation(self.store, task, 'blocked', str(exc))
                        if _fixable_validation(exc) and repair.allow_repair(exc):
                            self.store.event(ident, 'revision_requested', {'reason': str(exc)[:1800]})
                            self.store.event(ident, 'repair_attempt', {
                                'kind': classify(exc), 'reason': str(exc)[:500],
                                'budget': repair.summary()})
                            feedback = repair.feedback(exc, _workspace_files(broker, task))
                            if repair.last_strategy_change:
                                self.store.event(ident, 'repair_strategy_changed', {
                                    'reason': str(exc)[:500], 'decision': 'same_owner_other_approach',
                                    'budget': repair.summary()})
                            if str(exc).startswith(('Static build references', 'Static reference traversal',
                                                     'Missing static reference')):
                                feedback += ('\nHTML/CSS/JS는 외부 URL·CDN·절대 경로 없이 같은 작업 폴더의 '
                                             '상대 파일만 참조하고, 참조한 파일도 같은 계획에서 작성하세요.')
                            contract = task.get('contract')
                            if contract:
                                feedback += '\n승인된 계약 — 경로: ' + ', '.join(contract.get('paths', []))
                                feedback += '; 검사: ' + ', '.join(
                                    '%s:%s' % (c.get('kind'), c.get('path'))
                                    for c in contract.get('checks', []) if isinstance(c, dict))
                            task['goal'] += feedback[:2000]
                            task['draft_plan'] = task['plan']
                            task['plan'] = None
                            self.store.save(task)
                            continue
                        raise
                    diffs = []
                    baseline = {}
                    for path, text in staged.items():
                        target = broker.path(path)
                        before = broker.read(path) if target.exists() else ''
                        baseline[path] = digest(before) if target.exists() else None
                        diffs.extend(difflib.unified_diff(before.splitlines(), text.splitlines(),
                                     fromfile=path, tofile=path, lineterm=''))
                    task['baseline'] = baseline
                    compact = [{k: v for k, v in row.items() if k in ('kind', 'path', 'passed', 'sha256', 'tests', 'failed', 'exit_code', 'acceptance_scope')}
                               for row in checks]
                    packet = {'goal': task.get('original_goal', task['goal']), 'plan': task['plan'], 'diff': '\n'.join(diffs)[:2000],
                              'diff_truncated': len('\n'.join(diffs)) > 2000,
                              'deterministic_evidence': compact}
                    if task.get('contract'):
                        packet['accepted_requirements'] = task['contract']['requirements']
                    task['next_action'] = 'critic'
                    task['pending_candidate']=task['plan']
                    self.store.save(task)
                    verdict = self.model.critic(packet, ident)
                    if (not isinstance(verdict, dict) or set(verdict) != {'status', 'reason'}
                        or verdict['status'] not in ('PASS', 'REVISE', 'BLOCK', 'NEEDS_EVIDENCE')
                        or not isinstance(verdict['reason'], str)):
                        raise Blocked('Critic 스키마 오류')
                    task.pop('pending_candidate',None)
                    task['evidence'] = {'preflight': checks, 'critic': verdict, 'diff': '\n'.join(diffs)}
                    self.store.event(ident, 'critic', verdict)
                    report_validation(self.store, task, 'merging' if verdict['status']=='PASS' else 'blocked',
                                      '독립 검수 ' + verdict['status'] + ': ' + verdict['reason'])
                    if verdict['status'] == 'REVISE':
                        # An independent QA rejection is a content defect: it uses
                        # the same bounded repair budget as a failed check.
                        if not repair.allow_repair('Critic: REVISE ' + verdict['reason']):
                            task['plan'] = None
                            raise Blocked('독립 검수 반려 횟수 소진: ' + repair.summary())
                        self.store.event(ident, 'repair_attempt', {
                            'kind': 'content', 'reason': 'Critic: REVISE ' + verdict['reason'][:400],
                            'budget': repair.summary()})
                        task['draft_plan'] = task['plan']
                        task['plan'] = None
                        task['goal'] = task['goal'] + '\n검수 수정 요청: ' + verdict['reason'][:1000]
                        self.store.save(task)
                        continue
                    if verdict['status'] != 'PASS':
                        task['plan'] = None
                        raise Blocked('Critic: ' + verdict['status'])
                    task.update(status='APPROVED', next_action='broker', approved_plan=digest(task['plan']))
                    self.store.save(task)
                validate_plan(task['plan'], broker)
                if apply_contract(task, task['plan']) != task['plan']:
                    raise Blocked('확인된 검사 기준이 현재 계획에서 누락됐습니다')
                if task.get('approved_plan') != digest(task['plan']):
                    task['plan'] = None
                    raise Blocked('검수 완료되지 않은 계획: 재개 시 재검수')
                verify_context(broker, task)
                if 'git_before' not in task:
                    task['git_before'] = checkpoint(broker, ident, 'before')
                task.update(status='RUNNING', next_action='broker')
                self.store.save(task)
                for index in range(task['cursor'], len(task['plan']['actions'])):
                    action = task['plan']['actions'][index]
                    if action['kind'] == 'write':
                        path = action['path']
                        target = broker.path(path)
                        current = digest(broker.read(path)) if target.exists() else None
                        if current not in (task['baseline'][path], digest(action['text'])):
                            raise Blocked('검수 이후 사용자 변경 감지')
                    broker.execute(ident, action)
                    task['cursor'] = index + 1
                    self.store.save(task)
                task.update(status='TESTING', next_action='validator')
                self.store.save(task)
                self.store.check_stop()
                task['evidence']['checks'] = check_plan(broker, task['plan'], ident)
                task['git_after'] = checkpoint(broker, ident, 'after')
                self.store.remember('project', ident, {'goal': task['goal'][:400], 'result': 'COMPLETED',
                    'files': [a['path'] for a in task['plan']['actions'] if a['kind'] == 'write']},
                    source='validated task:' + ident, confidence=1, ttl=31536000)
                task.update(status='COMPLETED', next_action='이 파일 작업의 검사가 완료됐습니다. 상위 프로젝트 완료와는 별개입니다.')
                report_validation(self.store, task, 'completed', '승인된 파일 적용 및 실제 검사 통과')
            except Blocked as exc:
                if not task.get('approved_plan'):
                    task['plan'] = None
                task.update(status='BLOCKED', next_action=str(exc))
                report_validation(self.store, task, 'blocked', str(exc))
            except (OSError, ValueError, TypeError, KeyError) as exc:
                task.update(status='FAILED', next_action='검증/파일 오류: ' + type(exc).__name__ + '; rollback 확인')
                report_validation(self.store, task, 'failed', task['next_action'])
            self.store.save(task)
            return task
