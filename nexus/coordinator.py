"""Human-facing project workflow. Model proposals never authorize execution."""
import hashlib
import json
import copy
import re
import time
import uuid
from pathlib import Path

from .broker import Broker, validate_plan
from .workspaces import Workspaces, project_key
from .engine import Engine
from .project import hashes, snapshot, check_plan
from .project_spec import detect_stage, load_project, matches_archived_master, project_history
from .state import Blocked, canonical, digest, redact
from .conversation import (blog_topic, capability_answer, command_for,
                           organization_answer, review_reply, validate_intent)
from . import workforce

# ---------------------------------------------------------------------------
# P0-1: 자연어 기반 계획 — 검사 계약 자동 보완
# ---------------------------------------------------------------------------
_CHECK_KIND_FOR_EXT = {
    '.test.mjs': 'node_test', '.spec.mjs': 'node_test',
    '.test.js': 'node_test',  '.spec.js': 'node_test',
    '.mjs': 'node_syntax',    '.js': 'node_syntax',  '.cjs': 'node_syntax',
    '.html': 'web_build',
    '.py': 'python_syntax',
    '.txt': 'text_nonempty', '.md': 'text_nonempty', '.markdown': 'text_nonempty',
    '.css': 'text_nonempty', '.json': 'text_nonempty', '.svg': 'text_nonempty',
}


def _default_check_kind(path: str) -> str | None:
    """경로 확장자로 기본 검사 종류를 결정한다. 지원하지 않는 형식은 None.

    Python unittest 파일(test_*.py / *_test.py)은 실제 실행 검사인 python_test로,
    그 외 .py는 구문 검사인 python_syntax로 보낸다.
    """
    lower = path.lower()
    name = lower.rsplit('/', 1)[-1]
    if re.fullmatch(r'(?:test_[a-z0-9_]+|[a-z0-9_]+_test)\.py', name):
        return 'python_test'
    for suffix, kind in _CHECK_KIND_FOR_EXT.items():
        if lower.endswith(suffix):
            return kind
    return None


def auto_complete_checks(plan: dict) -> dict:
    """계획의 각 단계에서 경로에 대응하는 checks가 없을 때 기본 계약을 삽입한다.

    규칙:
    - 이미 해당 경로의 check가 있으면 건드리지 않는다.
    - browser_text check는 expected 필드가 필요하므로 자동 삽입 대상에서 제외한다.
    - text_equals check는 expected 없이 자동 생성할 수 없으므로 제외한다.
    - 지원 확장자는 .js/.mjs/.cjs/.html/.py/.txt/.md/.markdown/.css/.json/.svg다.
      Python은 python_syntax, 나머지 텍스트 계열은 text_nonempty를 사용한다.
    - 검사가 가리키는 파일이 단계 paths에 없으면 그 파일을 단계 산출물로 선언한다
      (검사는 절대 제거·약화하지 않는다).
    - 삽입된 check/경로는 단계 목록 뒤에 추가한다.
    - 형식이 잘못된 계획은 임의로 고치지 않고 그대로 반환해 기존 검증기가 거부하게 한다.

    반환: 보완된 plan dict (원본은 변경하지 않는다).
    """
    import copy
    if not isinstance(plan, dict):
        return plan
    plan = copy.deepcopy(plan)
    steps = plan.get('steps')
    if not isinstance(steps, list):
        return plan
    for step in steps:
        if not isinstance(step, dict):
            continue
        paths, checks = step.get('paths'), step.get('checks')
        if not isinstance(paths, list) or not isinstance(checks, list):
            continue
        covered = {c['path'] for c in checks
                   if isinstance(c, dict) and isinstance(c.get('path'), str)}
        # 검사가 가리키는 파일이 단계 paths에 없으면 산출물로 선언한다 (검사는 유지).
        extra, seen = [], {p.casefold() for p in paths if isinstance(p, str)}
        for target in sorted(covered):
            if target.casefold() in seen:
                continue
            seen.add(target.casefold())
            extra.append(target)
        if extra:
            step['paths'] = paths + extra
        additions = []
        for path in paths:
            if not isinstance(path, str) or not path or path in covered:
                continue
            kind = _default_check_kind(path)
            if kind is None:
                continue
            additions.append({'kind': kind, 'path': path})
        if additions:
            step['checks'] = checks + additions
    return plan


# Only a request that points at earlier work should read earlier tasks; a
# shared workspace used to feed the previous report plan into a new request.
_REFERENCE = re.compile(r'이전|지난|아까|위에서|앞서|이어서|그\s*(?:작업|결과|때)')

# SPRINT 18-B2: the coordinator and team lead decide and start ordinary work.
# Publishing, payments, permissions, production changes and edits to existing
# user files remain separate human approvals; this never bypasses them.
_HIGH_RISK = re.compile(
    r'게시(?![판글])|업로드|배포|운영본|운영\s*배포|결제|송금|이체|실거래|권한|관리자|'
    r'외부\s*전송|프로덕션|\bproduction\b|\bdeploy\b|\bpublish\b|\bpayment\b|\badmin\b',
    re.I)
# '계획만 보여줘' is not an ordinary start: the user wants to review the plan.
PLAN_ONLY = re.compile(r'계획만|계획\s*검토|검토\s*후|승인\s*후\s*실행|먼저\s*계획|계획\s*먼저')

# Auth/permission work is a human policy gate. A plan that adds it without being
# asked must not silently turn an ordinary request into a blocked high-risk one.
_AUTH_SCOPE = re.compile(r'인증|로그인|권한|관리자|\bauth\w*|\badmin\b|\bpermission\b', re.I)


def unrequested_auth_steps(plan, goal=''):
    """Steps that add sign-in/permission/admin work the user never asked for."""
    if _AUTH_SCOPE.search(str(goal)) or not isinstance(plan, dict):
        return []
    steps = plan.get('steps')
    if not isinstance(steps, list):
        return []
    return [step.get('id') for step in steps
            if isinstance(step, dict)
            and _AUTH_SCOPE.search(str(step.get('title', '')) + ' ' + str(step.get('goal', '')))]


def auto_run_reason(plan, broker, goal=''):
    """Return why the coordinator may start this plan without a new approval.

    Only independent new-file work inside the project workspace qualifies.
    Rewriting an existing user file, leaving the workspace, or a high-risk
    request (publish/upload/payment/permission) keeps the human plan gate.
    """
    if not isinstance(plan, dict) or not isinstance(plan.get('steps'), list) or not plan['steps']:
        return ''
    summaries = [str(plan.get('summary') or '')] + [
        str(step.get('goal') or '') for step in plan['steps'] if isinstance(step, dict)]
    if _HIGH_RISK.search(' '.join(summaries + [str(goal)])):
        return ''
    created = set()
    for step in plan['steps']:
        paths = step.get('paths') if isinstance(step, dict) else None
        if not isinstance(paths, list) or not paths:
            return ''
        for path in paths:
            target = broker.path(path)  # a path outside the workspace is refused
            if target.exists():
                return ''
            created.add(path.casefold())
    if not created:
        return ''
    return f'새 파일 {len(created)}개만 만드는 독립 작업이며 기존 파일·고위험 작업이 없습니다'


def request_title(goal):
    """Short project title from the user's request, not the product plan."""
    text = re.sub(r'^(?:프로젝트|project)\s*:\s*', '', str(goal).strip(), flags=re.I)
    text = re.sub(r'^(?:[A-Z]\d+-?\d*\s*)?(?:개발|블로그|유튜브|투자|QA|총괄)\s*팀?[이가은를]*\s*',
                  '', text)
    text = re.sub(r'\s*(?:를|을)?\s*(?:제작|작성|개발|구현|만들어|만들)\s*'
                  r'(?:해\s*줘|해줘|해)?\s*[.!?]*\s*$', '', text)
    text = re.sub(r'\s+', ' ', text).strip()
    if len(text) > 60:
        text = text[:60].rsplit(' ', 1)[0].rstrip(' ,·') + '…'
    return text if len(text) >= 2 else '요청한 작업'


def request_contract(goal, plan):
    """Pin the original request and its criteria so every step can be traced.

    The planner rewrites the request into step goals; without this record the
    worker only sees a paraphrase and the final artifact can drift from what
    the user actually asked for.
    """
    requirements = []
    for item in (plan or {}).get('requirements') or []:
        if isinstance(item, dict) and item.get('id') and item.get('text'):
            requirements.append({'id': str(item['id']), 'text': str(item['text'])})
    return {'request': str(goal), 'requirements': requirements}


def step_request_context(task, criteria):
    """The original request plus this step's criteria, for the worker prompt."""
    source = task.get('request_contract') or {}
    return {'request': source.get('request') or task.get('original_goal') or '',
            'requirements': [str(row.get('text')) for row in criteria
                             if isinstance(row, dict) and row.get('text')]}


def requirements_trace(task):
    """Requirement -> step -> file trace for the delivered project."""
    plan = task.get('project_plan') or {}
    steps = {step.get('id'): step for step in plan.get('steps') or []
             if isinstance(step, dict)}
    rows = []
    for item in plan.get('requirements') or []:
        if not isinstance(item, dict):
            continue
        linked = [ident for ident, step in steps.items()
                  if item.get('id') in (step.get('requirement_ids') or [])]
        rows.append({'id': item.get('id'), 'text': item.get('text'),
                     'steps': linked,
                     'paths': [path for ident in linked
                               for path in (steps[ident].get('paths') or [])]})
    return {'request': (task.get('request_contract') or {}).get('request')
                      or task.get('original_goal'),
            'requirements': rows,
            'result_files': sorted(task.get('result_files') or {})}


def planner_constraints(goal):
    """Reflect explicit single-step/file limits in a proposal, leaving open goals to the planner."""
    constraints = {}
    if re.search(r'(프로그램|스크립트|앱|애플리케이션|웹\s*페이지|웹앱|\bprogram\b|\bscript\b|\bapp\b|\bapplication\b)', goal, re.I):
        constraints['require_code'] = True
    one = re.search(r'(?<![\w])(?:한|하나의|단일|1)\s*단계(?:로|만|에서|에\s*모두)|\b(?:in|as) (?:a single|one) step\b', goal, re.I)
    if not one or re.search(r'(?:다음|두|둘째|여러|[2-9]\d*)\s*단계|\bstep\s*2\b', goal, re.I):
        return constraints
    if re.search(r'(?:하지|만들지|묶지|합치지)\s*(?:마|말)', goal[one.end():one.end()+25]):
        return constraints
    constraints['requested_step_count'] = 1
    if 'node:test' not in goal:
        return constraints
    filename = r'[a-zA-Z0-9_./-]+\.[a-zA-Z][a-zA-Z0-9]{0,8}'
    count = re.search(r'(\d+)\s*개\s*(?:의\s*)?파일만', goal)
    if count:
        names = list(dict.fromkeys(re.findall(r'(?<![\w./-])(' + filename + r')(?![a-zA-Z0-9_./-])', goal)))
        if len(names) != int(count[1]):
            return constraints
    else:
        # Only the contiguous list before the 'only' particle denotes outputs; earlier references may be read-only.
        outputs = re.search(r'((?:' + filename + r'(?:와|과|,|\s+및)\s*)+' + filename + r')만', goal)
        names = re.findall(filename, outputs[1]) if outputs else []
    if not 2 <= len(names) <= 8 or not all(p.endswith(('.js','.mjs')) for p in names):
        return constraints
    checks = {p:'node_test' if re.search(r'\.(?:test|spec)\.m?js$', p) else 'node_syntax' for p in names}
    if {'node_test','node_syntax'} == set(checks.values()):
        constraints['requested_js_checks'] = checks
    return constraints


class MissingCriteria(Blocked):
    def __init__(self, ids):
        self.ids = sorted(ids)
        super().__init__('작업 단계가 모든 완료 기준을 다루지 않습니다: ' + ', '.join(self.ids))


def validate_project(plan, broker, required=None, require_code=False):
    if not isinstance(plan, dict) or set(plan) != {'summary', 'requirements', 'steps'}:
        raise Blocked('프로젝트 계획 형식이 올바르지 않습니다')
    if not isinstance(plan['summary'], str) or not 1 <= len(plan['summary']) <= 400:
        raise Blocked('계획 요약 길이 제한')
    criteria, steps = plan['requirements'], plan['steps']
    if not isinstance(criteria, list) or not 1 <= len(criteria) <= 8 or not isinstance(steps, list) or not 1 <= len(steps) <= 6:
        raise Blocked('프로젝트는 완료 기준 1~8개와 단계 1~6개로 나누세요')
    ids = set()
    for item in criteria:
        if (not isinstance(item, dict) or set(item) != {'id', 'text'} or
                not isinstance(item['id'], str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,40}', item['id']) or
                item['id'] in ids or not isinstance(item['text'], str) or not 1 <= len(item['text']) <= 500):
            raise Blocked('완료 기준 ID/내용 오류')
        if item['text'].strip().casefold() in {'specific user acceptance criterion', 'user acceptance criterion', 'acceptance criterion', '완료 기준', '구체적인 사용자 수락 기준'}:
            raise Blocked('완료 기준에는 템플릿 예시 대신 사용자가 요청한 동작과 검사할 결과를 적으세요')
        ids.add(item['id'])
    if required is not None and criteria != required:
        raise Blocked('계획서의 완료 기준을 모델이 변경하거나 누락했습니다')
    covered, step_ids, exact = set(), set(), {}
    for step in steps:
        if not isinstance(step, dict) or set(step) != {'id', 'title', 'goal', 'paths', 'checks', 'requirement_ids'}:
            raise Blocked('단계 계획 형식 오류')
        if (not isinstance(step['id'], str) or not re.fullmatch(r'[a-z0-9_-]{1,30}', step['id']) or step['id'] in step_ids or
                not isinstance(step['title'], str) or not 1 <= len(step['title']) <= 100 or
                not isinstance(step['goal'], str) or not 1 <= len(step['goal'].encode()) <= 1800):
            raise Blocked('단계 ID/제목/요청 길이 오류')
        step_ids.add(step['id'])
        paths, checks, refs = step['paths'], step['checks'], step['requirement_ids']
        if (not isinstance(paths, list) or not 1 <= len(paths) <= 8 or any(not isinstance(p, str) for p in paths) or
                len(set(p.casefold() for p in paths)) != len(paths) or not isinstance(checks, list) or not 1 <= len(checks) <= 10 or
                not isinstance(refs, list) or not refs or any(not isinstance(r, str) or r not in ids for r in refs)
                or len(refs) != len(set(refs))):
            raise Blocked('단계 파일/검사/완료 기준 연결 오류')
        validate_plan({'summary': step['title'], 'actions': [{'kind': 'read', 'path': p} for p in paths], 'checks': checks}, broker)
        if {c['path'] for c in checks} != set(paths):
            raise Blocked('모든 단계 파일에 사전에 확인할 검사 기준이 필요합니다')
        covered.update(refs)
        for check in checks:
            if check['kind'] == 'text_equals':
                key=check['path'].casefold()
                if key in exact and exact[key] != check['expected']:
                    raise Blocked('같은 파일에 서로 모순되는 최종 내용 검사를 지정했습니다')
                exact[key]=check['expected']
    if covered != ids:
        raise MissingCriteria(ids - covered)
    if require_code:
        # A program request must name real files, not conceptual folders, before code generation.
        all_paths = [p for step in steps for p in step['paths']]
        if any(not re.search(r'\.[A-Za-z0-9]{1,8}$', p.rsplit('/', 1)[-1]) for p in all_paths):
            raise Blocked('코드 요청의 모든 경로는 .py/.mjs/.js/.html처럼 확장자가 있는 실제 파일이어야 합니다')
        if len(all_paths) != len(set(all_paths)):
            raise Blocked('코드 요청의 각 파일은 한 단계에서만 작성되어야 합니다')
    if required and any(r['id'].startswith('CH02-') for r in required):
        kinds={c['kind'] for step in steps for c in step['checks']}
        if not {'web_build','browser_text','node_test'}.issubset(kinds):
            raise Blocked('사무실 구현에는 실제 HTML/JS 파일의 web_build, browser_text, node_test가 필요합니다. 요구사항 문구를 문서에 복사하는 것은 개발이 아닙니다')
    if len(canonical(plan).encode()) > 18000:
        raise Blocked('계획이 너무 큽니다. 프로젝트를 나누세요')
    return plan


def chapter_blueprint(spec):
    """Registered CH02 workflow from the user's specification, not invented model output."""
    if spec.get('chapter') != 'CH02': return None
    ids=[r['id'] for r in spec['requirements']]
    if ids != [f'CH02-{i:02d}' for i in range(1,9)]:
        raise Blocked('등록된 CH02 작업 순서와 원본 완료 기준이 다릅니다')
    def step(ident,title,goal,paths,refs,html=False):
        checks=[{'kind':'node_test' if p.endswith('.test.mjs') else 'node_syntax','path':p} for p in paths if p.endswith('.mjs')]
        if html:checks += [{'kind':'web_build','path':'office/index.html'},
                          {'kind':'browser_text','path':'office/index.html','expected':'NEXUS AI'}]
        return {'id':ident,'title':title,'goal':goal,'paths':paths,'checks':checks,'requirement_ids':[ids[i-1] for i in refs]}
    steps=[
        step('office_layout','화면 구조와 실제 상태 모델',
             'office/index.html, office/state.mjs, office/state.test.mjs를 작성. NEXUS AI 제목, KPI·팀·업무·상세·타임라인 영역을 갖춘 반응형 화면과 상태 모델을 만든다. 초기값은 연결 안됨/확인 불가이고 가짜 업무나 숫자를 넣지 않는다. 상태 함수는 순수 ESM으로 내보내고 실제 상태 전환과 미확인 값을 node:test로 검사한다. 문서 복사나 계산 예제 금지.',
             ['office/index.html','office/state.mjs','office/state.test.mjs'],[1,2,4],True),
        step('office_api','실제 API와 재연결 처리',
             'office/api.mjs, office/api.test.mjs를 작성. 상대 경로 /v1/status, /v1/agents, /v1/events를 사용하는 주입 가능한 fetch 기반 클라이언트, seq cursor 재연결·누락 검출·오류 시 확인 불가 처리를 구현. node:test에서 가짜 전송 fixture와 실제 운영 연결을 명확히 구분. 키·제어 토큰을 파일에 넣지 않고 CORS 보안을 해제하지 않는다. 실제 연결에 필요한 신뢰된 동일 출처 중계가 없으면 그 제약을 보고하고 연결 성공을 주장하지 않는다.',
             ['office/api.mjs','office/api.test.mjs'],[1,5,7]),
        step('office_scene','픽셀 사무실과 사용자 작업 제어',
             'office/index.html, office/scene.mjs, office/scene.test.mjs를 작성/수정. PixiJS/Phaser와 현재 도구 제약을 비교하고 현재 가능한 2D Canvas 또는 브라우저 ESM으로 픽셀 책상·부서·실제 에이전트 ID 캐릭터를 구성한다. 클릭/키보드 상세 및 작업 생성·중단·재개·승인을 실제 API 기능에 연결한다. 미지원 우선순위/재할당 기능은 비활성화하고 누락으로 보고하며 구현 성공을 주장하지 않는다. 순수 상태/선택/제어 함수 node:test를 작성한다.',
             ['office/index.html','office/scene.mjs','office/scene.test.mjs'],[2,3,4,6,7],True),
        step('office_verification','운영 표시와 인수 검증 준비',
             'office/index.html, office/metrics.mjs, office/metrics.test.mjs를 작성/수정. 기존 화면을 유지하고 실제 사용량/오류/승인 이력과 로컬 렌더링 성능 측정 결과를 표시한다. 값이 없으면 확인 불가. 테스트가 요구사항을 실제로 검증하는지 점검하고, 실제 서버 연결/권한/성능의 미검증 항목과 누락 기능을 화면에 명시한다. 모의 데이터나 파일 생성으로 사무실 전체 완료를 선언하지 않는다.',
             ['office/index.html','office/metrics.mjs','office/metrics.test.mjs'],[5,6,7,8],True),
    ]
    return {'summary':'원본 CH02에 등록된 4단계 개발 순서. 실제 연결 및 미지원 기능은 별도 검증 필요.',
            'requirements':spec['requirements'],'steps':steps}


class Coordinator:
    def __init__(self, store, broker, router, auto_plan=False):
        self.store, self.broker, self.router = store, broker, router
        # SPRINT 18-C2: one folder per project under the sandbox, so one
        # project's files and context never mix with the next project's.
        self.workspaces = Workspaces(broker)
        self._brokers = {}
        self.provider = getattr(router, 'config', {'mode': 'mock'}).get('mode', 'mock')
        # Defaults to the explicit human plan gate; the desktop office turns
        # this on for ordinary new-file work (SPRINT 18-B2).
        self.auto_plan = bool(auto_plan)
        self.engine = Engine(store, broker, router)
        with store.db:
            store.db.execute('CREATE TABLE IF NOT EXISTS conversations(id TEXT PRIMARY KEY,workspace TEXT,provider TEXT,updated REAL,data TEXT)')

    def _workspace_broker(self, path):
        """Broker for one workspace path; a project folder is not created here."""
        root = Path(path).resolve()
        if root == self.broker.root:
            return self.broker
        key = str(root)
        if key not in self._brokers:
            if not self.workspaces.name(root):
                raise Blocked('프로젝트 작업 폴더 밖 접근 차단')
            self._brokers[key] = Broker(root, self.store, create=False)
        return self._brokers[key]

    def broker_for(self, task):
        """The workspace broker a task reads and writes in."""
        workspace = task.get('workspace')
        if not workspace:
            return self.broker
        return self._workspace_broker(workspace)

    def _binding(self, task):
        if task.get('workspace') != str(self.broker_for(task).root) or task.get('provider') != self.provider:
            raise Blocked('프로젝트의 작업 폴더 또는 모델 경로가 달라 재개할 수 없습니다')
        if task.get('kind') == 'project':
            project = load_project(task.get('chapter'))
            bound = task['project_spec']['source_fingerprint']
            if project['source_fingerprint'] != bound:
                approved = task.get('accepted_plan')
                if not approved or approved != task.get('plan_hash') or not matches_archived_master(bound, project):
                    raise Blocked('연결된 계획서가 변경됐습니다. 새 요청으로 계획을 다시 확인하세요')
            if task.get('delivery_kind'):
                from .board_delivery import contract_for
                contract_for(task)
            if task.get('project_plan') and digest(task['project_plan']) != task['plan_hash']:
                raise Blocked('확인받은 프로젝트 계획이 변경됐습니다')

    def run(self, goal, conversation=None, *, ident=None, force_project=False, auto_plan=None):
        self.store.check_stop()
        if not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 8000:
            raise Blocked('요청 내용을 1~8000자로 입력하세요')
        stage = detect_stage(goal)
        explicit = bool(re.search(r'[^\s]+\.(?:txt|md|py|mjs|cjs|js|html|css|json)\b', goal, re.I))
        project_request = force_project or stage is not None or any(w in goal.casefold() for w in ('프로젝트', '웹사이트', 'project:', '사무실')) or (
            not explicit and any(w in goal for w in ('앱', '프로그램', '사이트', '개발', '구현', '제작')))
        if not project_request:
            if explicit or self.provider == 'mock':
                if ident is None: return self.engine.run(goal)
                with self.store.lock():
                    pending=self.store.task(ident); pending['intent_pending']=False; self.store.save(pending)
                return self.engine.resume(ident)
            ident = ident or self.store.create(goal)
            task = self.store.task(ident)
            task.update(status='NEEDS_INPUT', intent_pending=False, workspace=str(self.broker.root), provider=self.provider,
                        next_action='어떤 결과를 만들까요? 프로젝트 목표 또는 파일 이름과 원하는 내용을 알려주세요.')
            self.store.save(task)
            return task
        if self.provider not in ('local', 'mock'):
            raise Blocked('프로젝트 계획·연속 실행은 로컬 모델에서만 사용합니다. 클라우드로 자동 전환하지 않습니다')
        from .staffing import require_execution
        require_execution(self.store, 'T2', ident, self.broker.root)
        auto_plan = self.auto_plan if auto_plan is None else bool(auto_plan)
        if PLAN_ONLY.search(goal):
            auto_plan = False  # the user asked to review the plan first
        auto_run = False
        with self.store.lock():
            spec = load_project(stage)
            ident = ident or self.store.create(goal)
            task = self.store.task(ident)
            if task.get('delivery_kind'):
                from .delivery import CONTRACTS
                task['delivery_contract_hash'] = digest(CONTRACTS[task['delivery_kind']])
                auto_plan = False
            constraints = planner_constraints(goal) if not stage else {}
            code_goal = bool(constraints.get('require_code'))
            # A new project gets its own folder; resuming keeps the folder it
            # already wrote in. Plan review itself creates nothing on disk.
            workspace = (task['workspace'] if task.get('workspace')
                         and Path(task['workspace']).resolve() != self.broker.root
                         else str(self.workspaces.folder(project_key(goal))))
            if task.get('delivery_kind'):
                workspace = str(self.workspaces.folder('board-' + ident[:20]))
            target = self._workspace_broker(workspace)
            task.update(kind='project', intent_pending=False, chapter=stage, project_spec=spec, project_plan=None, step_cursor=0,
                        children=[], workspace=workspace, provider=self.provider, next_action='planner',
                        require_code=code_goal, auto_plan=auto_plan,
                        request_title=None if stage else request_title(goal))
            self.store.save(task)
            try:
                prior = (project_history(self.store, self.broker.root, limit=2)
                         if _REFERENCE.search(goal) else [])
                history = {'tasks': prior,
                           'conversation': [{'role':m['role'], 'text':m['text'][:250]} for m in (conversation or [])[-4:]]}
                if not stage:
                    history.update(constraints)
                if task.get('delivery_kind'):
                    from .delivery import CONTRACTS
                    history['delivery_paths'] = list(CONTRACTS[task['delivery_kind']]['required'])
                    history['delivery_features'] = CONTRACTS[task['delivery_kind']]['features']
                pinned_requirements = spec['requirements'] if stage else None
                if task.get('delivery_kind'):
                    from .board_delivery import requirements as delivery_requirements
                    pinned_requirements = delivery_requirements(task['delivery_kind'])
                    history['required_criteria'] = pinned_requirements
                for attempt in range(2):
                    # Retry only a rejected proposal; transport/STOP errors are never retried here.
                    plan = chapter_blueprint(spec) if stage == 'CH02' else None
                    if plan is not None:task['plan_origin']='registered_chapter_workflow'
                    if plan is None and task.get('delivery_kind'):
                        # The contract already names every file and criterion;
                        # a free-form model plan kept leaving criteria unmapped.
                        from .board_delivery import blueprint as delivery_blueprint
                        plan = delivery_blueprint(task)
                        task['plan_origin'] = 'registered_delivery_contract'
                    if plan is None:
                        # General project policy is not this user's acceptance criteria.
                        planning_spec = spec if stage else {'chapter': None, 'requirements': [], 'sources': []}
                        plan = self.router.planner(goal, planning_spec, history, ident)
                    self.store.event(ident, 'project_plan_candidate', {'attempt':attempt+1,'plan': plan})
                    if stage and isinstance(plan, dict) and plan.get('requirements') == [r['id'] for r in spec['requirements']]:
                        plan['requirements'] = spec['requirements']
                    # P0-1: 경로에 누락된 검사 계약을 자동 보완한 뒤 검증한다.
                    if isinstance(plan, dict) and 'steps' in plan:
                        completed = auto_complete_checks(plan)
                        if completed != plan:
                            def _check_paths(step):
                                rows = step.get('checks') if isinstance(step, dict) else None
                                return {c.get('path') for c in rows if isinstance(c, dict)} if isinstance(rows, list) else set()
                            orig_steps = plan.get('steps') if isinstance(plan.get('steps'), list) else []
                            comp_steps = completed.get('steps') if isinstance(completed.get('steps'), list) else []
                            patched = [s.get('id') for i, s in enumerate(orig_steps)
                                       if isinstance(s, dict) and i < len(comp_steps) and
                                       _check_paths(s) != _check_paths(comp_steps[i])]
                            self.store.event(ident, 'contract_auto_completed', {'steps_patched': patched})
                            plan = completed
                    try:
                        criteria = plan.get('requirements') if isinstance(plan, dict) else None
                        if (pinned_requirements is None and isinstance(criteria, list) and criteria
                                and all(isinstance(r, dict) and set(r) == {'id', 'text'}
                                        and isinstance(r['id'], str) and isinstance(r['text'], str)
                                        for r in criteria)):
                            pinned_requirements = copy.deepcopy(criteria)
                        validate_project(plan, target, pinned_requirements,
                                         require_code=code_goal)
                        if task.get('delivery_kind'):
                            from .board_delivery import validate_plan as validate_delivery_plan
                            validate_delivery_plan(task, plan)
                        if history.get('requested_step_count') == 1 and len(plan['steps']) != 1:
                            raise Blocked('사용자가 한 단계를 지정했습니다. 구현과 테스트를 한 단계에 합쳐 전체 계획을 다시 작성하세요')
                        if history.get('requested_js_checks'):
                            checks = {(c['path'], c['kind']) for c in plan['steps'][0]['checks']}
                            if checks != set(history['requested_js_checks'].items()):
                                raise Blocked('요청한 JS 파일은 node_syntax, .test 파일은 node_test로 검사하세요. 파일 내용 비교는 동작 검사가 아닙니다')
                        invented = unrequested_auth_steps(plan, goal) if not stage else []
                        if invented:
                            raise Blocked('사용자가 요청하지 않은 인증·권한·관리자 기능을 단계에 추가했습니다: '
                                          + ', '.join(map(str, invented))
                                          + '. 요청한 기능만으로 계획을 다시 작성하세요')
                        reserved={s['path'] for s in spec['sources']}
                        if any(p in reserved for step in plan['steps'] for p in step['paths']):
                            raise Blocked('원본 계획서를 결과 파일로 복사하거나 덮어쓰는 계획은 허용하지 않습니다')
                        break
                    except Blocked as exc:
                        if attempt:raise
                        feedback = str(exc)[:600]
                        if isinstance(exc, MissingCriteria):
                            history['mapping_repair'] = {'plan': copy.deepcopy(plan), 'missing': exc.ids}
                        history['required_criteria'] = pinned_requirements
                        if isinstance(plan, dict):
                            covered = {rid for step in plan.get('steps') or []
                                       if isinstance(step, dict)
                                       for rid in step.get('requirement_ids') or []
                                       if isinstance(rid, str)}
                            missing = [r.get('id') for r in plan.get('requirements') or []
                                       if isinstance(r, dict) and r.get('id') not in covered]
                            if missing:
                                # A plan with more criteria than steps can only be
                                # repaired by linking the left-over IDs; deleting
                                # criteria is not a repair.
                                feedback += ('; 누락된 완료 기준 ' + ', '.join(map(str, missing)) +
                                             '을(를) 기존 단계의 requirement_ids에 연결하거나 6단계 이내로 다시 나누세요. 기준 자체를 삭제하지 마세요')
                        history['plan_feedback']=feedback+'; Return the full corrected plan. Summary <=400 characters. Cover all criteria and every path with a valid check, including read-only dependencies. Do not change the requested outputs.'
                task.update(project_plan=plan, plan_hash=digest(plan), status='PLAN_REVIEW',
                            request_contract=request_contract(goal, plan),
                            next_action='계획과 완료 기준을 읽고 계획 승인이라고 입력하세요. 아직 파일을 변경하지 않았습니다.')
                reason = auto_run_reason(plan, target, goal) if auto_plan and not stage else ''
                if reason:
                    # The coordinator decides the internal plan for ordinary
                    # new-file work; the human still confirms the result.
                    task.update(status='READY', accepted_plan=task['plan_hash'],
                                next_action='총괄이 독립 작업 계획을 확인했습니다. 자동 실행합니다: ' + reason)
                    self.store.event(ident, 'project_plan_auto_accepted',
                                     {'hash': task['plan_hash'], 'reason': reason,
                                      'source': 'coordinator'})
                    auto_run = True
            except (Blocked, ValueError, TypeError, KeyError) as exc:
                task.update(status='BLOCKED', next_action='계획을 확정하지 못했습니다: ' + str(exc)[:500])
            self.store.save(task)
        if auto_run:
            # Start in the same user request. Release the lock first: Store.lock
            # is an OS file lock and is not re-entrant in this process.
            return self.resume(ident)
        return task

    def accept_plan(self, ident, expected_hash):
        with self.store.lock():
            self.store.check_stop()
            task = self.store.task(ident); self._binding(task)
            if task.get('kind') != 'project' or task['status'] != 'PLAN_REVIEW' or task.get('plan_hash') != expected_hash:
                raise Blocked('화면에서 확인한 현재 계획의 해시가 필요합니다')
            pinned = task['project_spec']['requirements'] if task.get('chapter') else None
            if task.get('delivery_kind'):
                from .board_delivery import requirements as delivery_requirements
                pinned = delivery_requirements(task['delivery_kind'])
            validate_project(task['project_plan'], self.broker_for(task), pinned,
                             require_code=bool(task.get('require_code')))
            task.update(status='READY', accepted_plan=expected_hash, next_action='계속이라고 입력하면 확인한 계획을 실행합니다.')
            self.store.event(ident, 'project_plan_accepted', {'hash': expected_hash, 'source': 'human control'})
            self.store.save(task)
            return task

    def _verify_children(self, parent, *, final=False):
        plan = parent['project_plan']
        children = parent.get('children')
        index = parent.get('step_cursor')
        steps = plan['steps']
        if (type(index) is not int or not 0 <= index <= len(steps)
                or not isinstance(children, list)
                or not index <= len(children) <= min(index + 1, len(steps))
                or not all(isinstance(cid, str) for cid in children)
                or len(children) != len(set(children))
                or final and index != len(steps)):
            raise Blocked('프로젝트 하위 업무 누락 또는 중복')
        for i, cid in enumerate(children):
            child, step = self.store.task(cid), steps[i]
            contract = dict(paths=step['paths'], checks=step['checks'],
                requirements=[r for r in plan['requirements'] if r['id'] in step['requirement_ids']])
            if (child.get('parent_id') != parent['id'] or child.get('step_id') != step['id']
                    or child.get('contract') != contract or child.get('contract_hash') != digest(contract)
                    or child.get('workspace') != parent['workspace']
                    or i < index and child.get('status') != 'COMPLETED'):
                raise Blocked('프로젝트 하위 업무 연결 또는 검증 실패: ' + step['id'])

    def resume(self, ident, progress=None):
        task = self.store.task(ident)
        if task.get('superseded_by'):
            # A revision replaced this run. Its work is preserved as history,
            # but resuming it would write over the newer result's files.
            raise Blocked('더 새 재작업 결과로 대체된 실행입니다: '
                          + str(task['superseded_by']))
        if (task.get('workforce') or {}).get('kind') in ('blog', 'youtube', 'collaboration'):
            self._binding(task)
            return workforce.resume(self, task, progress)
        if task.get('parent_id'):
            raise Blocked('하위 작업은 상위 프로젝트에서 계속해야 합니다: ' + task['parent_id'])
        if task.get('intent_pending'):
            if task.get('workspace') != str(self.broker_for(task).root): raise Blocked('접수된 작업 폴더가 다릅니다')
            return self.run(task['original_goal'], ident=ident,force_project=task.get('force_project',False),auto_plan=bool(task.get('auto_plan')))
        if task.get('kind') != 'project':
            if task['status'] == 'NEEDS_INPUT': return task
            return self.engine.resume(ident)
        if task.get('project_plan') is None:
            self._binding(task)
            return self.run(task['original_goal'], ident=ident,force_project=task.get('force_project',False),auto_plan=bool(task.get('auto_plan')))
        from .staffing import require_execution
        require_execution(self.store, 'T2', ident, task.get('workspace'))
        with self.store.lock('project-runner.lock'):
            task = self.store.task(ident)
            self.store.check_stop(); self._binding(task)
            broker = self.broker_for(task)
            if task['status'] in ('PLAN_REVIEW', 'REVIEW_REQUIRED', 'COMPLETED'): return task
            if task.get('accepted_plan') != task.get('plan_hash') or not task.get('project_plan'):
                raise Blocked('먼저 구체적인 프로젝트 계획을 확인해야 합니다')
            if task.get('delivery_kind'):
                from .board_delivery import run as run_delivery
                return run_delivery(self, task)
            steps = task['project_plan']['steps']
            try:
                self._verify_children(task)
                while task['step_cursor'] < len(steps):
                    self.store.check_stop(); self._binding(task)
                    index = task['step_cursor']; step = steps[index]
                    if progress: progress(f"{index+1}/{len(steps)} 단계: {step['title']} — 작성·검사 중")
                    with self.store.lock():
                        self.store.check_stop()
                        if len(task['children']) == index:
                            criteria = [c for c in task['project_plan']['requirements'] if c['id'] in step['requirement_ids']]
                            contract = {'paths': step['paths'], 'checks': step['checks'], 'requirements': criteria}
                            self.store.link_project_step(task, step, contract, step_request_context(task, criteria))
                        task.update(status='RUNNING', next_action=f"{index+1}/{len(steps)}: {step['title']}")
                        self.store.save(task)
                    child_task = self.engine.resume(task['children'][index], broker)
                    with self.store.lock():
                        if child_task['status'] != 'COMPLETED':
                            task.update(status='BLOCKED', next_action='하위 작업 중단: ' + child_task['next_action'])
                            self.store.save(task); return task
                        task['step_cursor'] += 1; self.store.save(task)
                with self.store.lock():
                    self.store.check_stop()
                    self._verify_children(task, final=True)
                    all_checks=[]
                    for step in steps:
                        for check in step['checks']:
                            if check not in all_checks:all_checks.append(check)
                    task['evidence']['project_checks']=check_plan(broker,{'checks':all_checks},ident)
                    for child in task['children']:
                        task['evidence']['project_checks'].extend(check_plan(broker,{'checks':[]},child))
                    task['result_files'] = self._result_files(task, broker)
                    task['result_hash'] = digest({'plan': task['plan_hash'], 'files': task['result_files']})
                    task['requirements_trace'] = requirements_trace(task)
                    task.update(status='REVIEW_REQUIRED', next_action='모든 단계의 파일 검사는 통과했습니다. 원래 목표의 결과를 확인한 뒤 완료 확인이라고 입력하세요.')
                    if task.get('chapter')=='CH02':
                        task['next_action']='등록된 개발 단계와 동작 검사를 통과했습니다. CH02 전체 완료는 아닙니다. 실제 UI/API 인증 연결·우선순위·재할당과 운영 인수가 다음 개발 대상입니다. 결과 파일을 검토하세요.'
                    self.store.save(task)
            except Blocked as exc:
                with self.store.lock():
                    task.update(status='BLOCKED', next_action=str(exc)); self.store.save(task)
            return task

    def retry_failed_step(self, ident):
        """Explicit human retry; preserve failed history and the approved step contract."""
        with self.store.lock('project-runner.lock'), self.store.lock():
            self.store.check_stop()
            task=self.store.task(ident); self._binding(task)
            if (task.get('kind')!='project' or task['status']!='BLOCKED'
                or not task.get('accepted_plan') or task['accepted_plan']!=task.get('plan_hash')):
                raise Blocked('승인된 프로젝트의 실패 단계만 다시 시도할 수 있습니다')
            index=task['step_cursor']
            if index>=len(task['children']):raise Blocked('다시 시도할 실패 단계가 없습니다')
            old=self.store.task(task['children'][index])
            if old['status']!='BLOCKED' or old.get('approved_plan') or old.get('cursor',0):
                raise Blocked('이미 적용했거나 검수 승인된 단계는 새 시도로 대체할 수 없습니다')
            step=task['project_plan']['steps'][index]
            criteria=[c for c in task['project_plan']['requirements'] if c['id'] in step['requirement_ids']]
            contract={'paths':step['paths'],'checks':step['checks'],'requirements':criteria}
            if old.get('contract')!=contract or old.get('contract_hash')!=digest(contract):
                raise Blocked('실패 단계의 승인 기준이 변경됐습니다')
            self._verify_children(task)
            child=self.store.link_project_step(task, step, contract, step_request_context(task, criteria),
                                               replacing=old['id'])
            task.update(status='READY',next_action='실패 이력과 승인은 보존했습니다. 계속으로 현재 단계만 다시 실행합니다.')
            self.store.event(ident,'project_step_retry',{'old_child':old['id'],'new_child':child,
                'contract_hash':digest(contract),'source':'human control'})
            self.store.save(task)
            return task

    def _workforce_checks(self, task, broker):
        """Every team step finished and the reviewed files are unchanged."""
        steps = (task.get('workforce') or {}).get('steps') or []
        if not steps:
            raise Blocked('팀 단계 기록이 없어 완료를 확인할 수 없습니다')
        unfinished = [str(step.get('id')) for step in steps
                      if step.get('status') != 'COMPLETED']
        if unfinished:
            raise Blocked('완료되지 않은 팀 단계가 있습니다: ' + ', '.join(unfinished))
        files = task.get('result_files') or {}
        if not files:
            raise Blocked('검증된 결과 산출물이 없어 완료를 확인할 수 없습니다')
        from .results import check_manifest
        if 'result_hash' in task or task.get('status') == 'REVIEW_REQUIRED':
            check_manifest(files, task.get('result_hash'), engine=task)
        # The workflow pinned raw-byte hashes. Re-hashing decoded text changed
        # every CRLF file, so an unchanged result could never be accepted.
        current = {}
        try:
            for name in sorted(files):
                path = broker.path(name)
                if path.is_file():
                    current[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        except (Blocked, OSError, KeyError, ValueError) as exc:
            raise Blocked('결과 파일을 다시 확인하지 못했습니다: ' + str(exc)[:300])
        changed = [name for name, sha in sorted(files.items())
                   if current.get(name) != sha]
        if changed:
            raise Blocked('검사 후 결과 파일이 변경됐습니다: ' + ', '.join(changed))

        if (task.get('report') or {}).get('kind') == 'cross_task_report':
            from .office_ops import recheck_references
            recheck_references(task, broker, getattr(self, 'store', None))

    def _workforce_evidence(self, task, artifact_refs):
        """The workflow's own T5/T4 steps are the acceptance evidence."""
        steps = (task.get('workforce') or {}).get('steps') or []
        review = (task.get('blog') or {}).get('review') or \
            (task.get('youtube') or {}).get('review')
        if not review and task.get('investment'):
            review = task['investment'].get('review')
        if not review:
            # A T4 review or an HQ report writes its own review record instead
            # of a blog/youtube review id. Without this a finished review task
            # could never be accepted by its user.
            for key in ('independent_review', 'report', 'local_app', 'video',
                        'shorts'):
                own = task.get(key)
                if not isinstance(own, dict):
                    continue
                record = own.get('report') if isinstance(own.get('report'), dict) else own
                if isinstance(record, dict) and (record.get('path')
                                                 or record.get('passed') is not None
                                                 or record.get('items')):
                    review = record.get('path') or own.get('kind') or key
                    break
        if not review:
            raise Blocked('독립 검수 기록이 없어 완료를 확인할 수 없습니다')
        names = ', '.join(sorted({str(step.get('id')) for step in steps}))
        test_evidence = (f'T5 내부 테스트/R&D 실행 검증: 팀 단계 {len(steps)}개 '
                         f'전부 완료 확인 ({names})')
        qa_evidence = (f'T4 독립 QA: 검수 기록 {review} 완료, '
                       f'인수 산출물 {len(artifact_refs)}건 해시 고정')
        return test_evidence, qa_evidence

    def _result_files(self, task, broker):
        if task.get('delivery_kind'):
            from .board_delivery import result_files
            return result_files(task, broker)
        names = {p for step in task['project_plan']['steps'] for p in step['paths']}
        # A human-reviewed revision is an addition to the approved plan set,
        # not a replacement: the plan files must still exist and match.
        names |= set(task.get('result_additions') or {})
        files = hashes(snapshot(broker, paths=sorted(names)))
        if not names.issubset(files): raise Blocked('프로젝트 결과 파일이 없습니다')
        return {name: files[name] for name in sorted(names)}

    def accept_result(self, ident, expected_hash):
        with self.store.lock('project-runner.lock'), self.store.lock():
            self.store.check_stop()
            task=self.store.task(ident); self._binding(task)
            if task.get('superseded_by'):
                # The old run's result is history; only the newest revision may
                # be accepted, so a stale approval cannot overwrite it.
                raise Blocked('더 새 재작업 결과로 대체된 실행은 승인할 수 없습니다')
            kind = task.get('kind')
            if (not expected_hash or kind not in ('project', 'workforce')
                    or task['status'] != 'REVIEW_REQUIRED'
                    or task.get('result_hash') != expected_hash):
                raise Blocked('검사가 끝난 현재 결과를 먼저 확인하세요')
            broker = self.broker_for(task)
            if kind == 'project':
                if not task.get('delivery_kind'):
                    self._verify_children(task, final=True)
                if self._result_files(task, broker) != task['result_files']:
                    raise Blocked('검사 후 결과 파일이 변경됐습니다. 완료 확인을 거부합니다')
            else:
                # A team workflow ran its own T5/T4 steps; acceptance pins the
                # exact files the human reviewed and refuses a changed file.
                self._workforce_checks(task, broker)
            if task.get('chapter') == 'CH02':
                raise Blocked('CH02 전체 완료 차단: 실제 UI/API 연결·우선순위·재할당 기능과 인수 검증이 아직 없습니다. 파일 검사 통과만으로 완료 처리할 수 없습니다')
            
            from .organization import team_for_goal, verification_chain, propose_growth
            from .business import inspect_quality
            goal = task.get('original_goal', '')
            raw_refs = list(task.get('result_files', {}))
            artifact_refs = []
            for p in raw_refs:
                p_str = str(p).replace('\\', '/').lstrip('/')
                if p_str and '..' not in p_str.split('/'):
                    artifact_refs.append(p_str)
            if not artifact_refs:
                raise Blocked('검증된 결과 산출물이 없어 완료를 확인할 수 없습니다')

            checks = (task.get('evidence') or {}).get('project_checks') or []
            if kind == 'project':
                if not checks:
                    raise Blocked('실제 검사 결과가 없어 완료를 확인할 수 없습니다')
                failed = [row for row in checks if not isinstance(row, dict) or row.get('passed') is not True]
                if failed:
                    raise Blocked('실패한 검사가 남아 있어 완료를 확인할 수 없습니다')
                plan = task.get('project_plan') or {}
                requirements = [item.get('text', '') for item in (plan.get('requirements') or [])
                                if isinstance(item, dict) and item.get('text')]
                criteria = ' | '.join(requirements) if requirements else goal

                qa_res = inspect_quality(
                    self.store, project_id=ident, task_id=ident,
                    artifact_paths=artifact_refs, criteria=criteria,
                    workspace_root=broker.root, evidence=checks
                )

                summary = ', '.join(f"{row.get('kind')}:{row.get('path')}" for row in checks
                                    if isinstance(row, dict))
                test_evidence = ('T5 내부 테스트/R&D 실행 검증: 실제 검사 결과 ' + summary +
                                 f' (검사 건수 {len(checks)}, 산출물 해시 검증, QA 검증 ID {qa_res["id"]})')
                qa_evidence = (f'T4 독립 QA: 산출물 {artifact_refs}에 대한 인수 기준 검수 통과 '
                               f'(검증 ID: {qa_res["id"]}, 근거 검사 {len(checks)}건)')
            else:
                test_evidence, qa_evidence = self._workforce_evidence(task, artifact_refs)

            routing = team_for_goal(goal, artifact_refs)
            owner_team = routing['owner_team']
            lead_id = routing['lead']
            
            verification_chain(
                self.store, project_id=ident, task_id=ident,
                artifact_refs=artifact_refs, test_evidence=test_evidence,
                qa_evidence=qa_evidence, owner_team=owner_team
            )
            
            growth = propose_growth(
                self.store, team_id=owner_team, agent_id=lead_id,
                kind='skill', name=f"업무 자동 학습: {goal[:40]}",
                content=f"목표: {goal}, 산출물: {artifact_refs}",
                source=f"task:{ident}"
            )

            task.update(status='COMPLETED', next_action='사용자가 프로젝트 결과를 확인했습니다.', human_accepted=True)
            self.store.event(ident, 'project_result_accepted', {'hash': expected_hash, 'source':'human control'})
            self.store.save(task); return task

    def _session(self, ident):
        if ident is None:
            row=self.store.db.execute('SELECT data FROM conversations WHERE workspace=? AND provider=? ORDER BY updated DESC LIMIT 1',
                                      (str(self.broker.root),self.provider)).fetchone()
        else:
            if not isinstance(ident,str) or not re.fullmatch('[0-9a-f]{32}',ident): raise Blocked('대화 ID 오류')
            row=self.store.db.execute('SELECT data FROM conversations WHERE id=? AND workspace=? AND provider=?',
                                      (ident,str(self.broker.root),self.provider)).fetchone()
            if row is None:raise Blocked('이 작업 폴더의 대화가 아닙니다')
        return json.loads(row[0]) if row else {'id':uuid.uuid4().hex,'active_task':None,'messages':[]}

    def _run_blog_topic(self, topic, progress=None):
        """Natural-language request -> real T3 research/write/T4 fact check -> draft."""
        from .blog_live import run_blog_topic_workflow

        self.store.check_stop()
        with self.store.lock():
            self.store.check_stop()
            ident = self.store.create(f'블로그 원고: {topic}')
            task = self.store.task(ident)
            task.update(workspace=str(self.broker.root), provider=self.provider,
                        next_action='블로그팀 실제 조사·집필·사실검수 실행')
            self.store.save(task)
        if progress:
            progress('블로그팀이 실제 공개 웹 조사와 원고 작성을 시작합니다. 로컬 모델만 사용합니다.')
        try:
            result = run_blog_topic_workflow(
                self.store, project_id=ident, task_id=ident, topic=topic,
                workspace_root=self.broker.root)
        except Blocked as exc:
            task = self.store.task(ident)
            task.update(status='BLOCKED', next_action=f'블로그 작업 중단: {str(exc)[:1200]}')
            self.store.save(task)
            raise
        review = result['qa_review']
        draft = result['publish_draft']
        task = self.store.task(ident)
        task.update(
            status='REVIEW_REQUIRED',
            next_action=('블로그팀이 실제 웹 조사→AI 원고→T4 사실검수를 마쳤습니다.\n'
                         f"제목: {result['manuscript']['title']}\n"
                         f"분량: {review['words']}단어, 출처 {review['source_count']}개, "
                         f"검증 인용 {len(review['verified_quotes'])}건\n"
                         f"원고: {result['artifact']['path']}\n"
                         f"게시 초안: {draft['json_path']} / {draft['preview_path']}\n"
                         f"상태: {result['status']} — 실제 게시는 사람 승인 전까지 하지 않았습니다.") ,
            result_files={result['artifact']['path']: result['artifact']['sha256'],
                          draft['json_path']: draft['json_sha256'],
                          draft['preview_path']: draft['preview_sha256']},
            blog={'topic': topic, 'dossier': result['dossier']['id'],
                  'manuscript': result['manuscript']['id'],
                  'review': review['id'], 'draft': draft['json_path'],
                  'status': result['status']})
        self.store.save(task)
        return task, result

    def _blog_task(self, active):
        if active:
            task = self.store.task(active)
            if task.get('blog'):
                return task
        row = self.store.db.execute(
            "SELECT data FROM tasks WHERE json_extract(data,'$.blog') IS NOT NULL "
            'ORDER BY rowid DESC LIMIT 1').fetchone()
        return json.loads(row[0]) if row else None

    def _run_editor_fill(self, task, progress=None):
        from .blog_editor import fill_editor

        draft = task['blog'].get('draft')
        if not draft:
            draft = next((path for path in task.get('result_files') or {}
                          if path.startswith('publish/') and path.endswith('.json')), None)
        if not draft:
            raise Blocked('실제 편집기에 넣을 게시 초안 JSON 경로가 없습니다')
        if progress:
            progress('실제 블로그 편집기를 열어 초안을 입력합니다. 게시 버튼은 누르지 않습니다.')
        with self.store.lock():
            evidence = fill_editor(self.store, project_id=task['id'], task_id=task['id'],
                                   workspace_root=self.broker.root, draft_path=draft)
        task['next_action'] = (
            '실제 블로그 편집기에 게시 초안을 입력했고 게시는 하지 않았습니다.\n'
            f"편집기: {evidence['editor_url']}\n"
            f"초안: {evidence['draft_path']}\n"
            f"승인 ID: {evidence['approval_id']}\n"
            '게시하려면 사람이 로컬 콘솔에서 approve <승인 ID>를 실행한 뒤 '
            'blog-editor-publish --approval <승인 ID>를 실행해야 합니다.')
        task['editor'] = {'status': evidence['status'], 'approval_id': evidence['approval_id'],
                          'editor_url': evidence['editor_url'],
                          'screenshots': [row['sha256'] for row in evidence['screenshots']]}
        self.store.save(task)
        return task, evidence

    def message(self, text, session_id=None, progress=None):
        if not isinstance(text,str) or not 1 <= len(text.strip()) <= 8000: raise Blocked('요청 내용을 입력하세요')
        known=command_for(text)
        # Emergency cancellation must not wait for the conversation that is running inference.
        if known == '중단':
            self.store.stop()
            return {'status':'STOPPED','message':'긴급 중단했습니다. 실행이 멈춘 뒤 중단 해제할 수 있습니다.'}
        # Serialize conversational commands, including their displayed approval hashes.
        with self.store.lock('conversation.lock'):
            session=self._session(session_id); command=known or text.strip(); task=None; dialogue=None
            active=session.get('active_task')
            status = 'NEEDS_INPUT'
            try:
                if (known is None and self.provider=='local' and hasattr(self.router,'conversation')
                        and not workforce.wants(text)):
                    current=self.store.task(active) if active else {}
                    brief={k:current.get(k) for k in ('id','status','step_cursor','chapter')}
                    brief['goal']=current.get('original_goal','')[:400]
                    brief['next_action']=current.get('next_action','')[:600]
                    brief['step_total']=len((current.get('project_plan') or {}).get('steps',[]))
                    if progress:progress('말씀하신 내용과 현재 작업을 확인하고 있습니다.')
                    dialogue=validate_intent(self.router.conversation(text,session.get('messages',[]),brief,'dialogue-'+uuid.uuid4().hex))
                    command={'status':'상태','resume':'계속','capability':'시스템 기능',
                             'team_review':'팀 검토','review_current':'현재 결과 검토',
                             'blog':'블로그 작성', 'editor':'블로그 편집기'}.get(dialogue['intent'], command)
                if dialogue and dialogue['intent']=='chat':
                    message=dialogue['reply'];status='CHAT'
                elif command == '시스템 기능':
                    current = self.store.task(active) if active else {}
                    latest = self.store.db.execute('''SELECT count(*) OVER (), count(DISTINCT json_extract(data, '$.agent_id'))
                        FROM events WHERE task=? AND kind='team_activity' GROUP BY json_extract(data, '$.run_id')
                        ORDER BY max(seq) DESC LIMIT 1''', (active,)).fetchone()
                    team_runs, team_size = latest or (0, 0)
                    team_development = self.provider == 'local' and self.router.config.get('team_development') is True
                    from .organization import org_summary
                    message = capability_answer(current, team_development=team_development,
                                                team_runs=team_runs, team_size=team_size,
                                                teams=org_summary()['teams'])
                    status = 'CHAT'
                elif command == '조직 구성':
                    from .organization import org_summary
                    message = organization_answer(org_summary()['teams'])
                    status = 'CHAT'
                elif command == '전체 업무 보고':
                    # Read-only: this must not create a new project task.
                    message = workforce.status_report(self.store)
                    status = 'CHAT'
                elif command == '투자 보고 확인':
                    message, status = self._investment_report_reply()
                elif command in ('팀 검토', '현재 결과 검토'):
                    from .team_entry import run_review
                    current = self.store.task(active) if active else {}
                    if command == '현재 결과 검토' and not current:
                        message = '이 대화에 검토할 작업이 없습니다. 검토할 결과나 프로젝트를 알려주세요.'
                    else:
                        receipt = run_review(self, current, text, progress)
                        status, message = review_reply(receipt)
                        if status == 'CHAT' and command == '현재 결과 검토':
                            message += '\n이번에는 현재 작업을 검토했습니다. 구현과 완료 처리는 별도 단계입니다.'
                elif command == '블로그 편집기':
                    blog_task = self._blog_task(active)
                    if not blog_task:
                        message = ('먼저 블로그 원고와 게시 초안을 만들어 주세요. '
                                   '예: "블로그팀이 재택근무 생산성 주제로 글 써줘"')
                        status = 'NEEDS_INPUT'
                    else:
                        task, _evidence = self._run_editor_fill(blog_task, progress)
                        message = self.describe(task)
                        status = task['status']
                elif command == '블로그 작성':
                    outcome = workforce.run(self, text, progress)
                    task = outcome['task']
                    message = outcome['message']
                    status = outcome['status']
                elif known is None and workforce.wants(text):
                    outcome = workforce.run(self, text, progress)
                    task = outcome['task']
                    message = outcome['message']
                    status = outcome['status']
                elif command in ('상태','진행 상황','진행상황'):
                    task=self.store.task(active) if active else None
                    message='아직 진행 중인 요청이 없습니다. 프로젝트 목표를 알려주세요.'
                elif command in ('계속','이어서','이어서 해','재개'):
                    if active: task=self.resume(active,progress)
                    message='이어갈 작업이 없습니다. 어떤 프로젝트를 진행할지 알려주세요.'
                elif command == '계획 승인':
                    if not active: raise Blocked('먼저 확인할 계획을 요청하세요')
                    task=self.accept_plan(active,session.get('offered_plan_hash'))
                elif command == '실패 단계 다시 시도':
                    if not active:raise Blocked('다시 시도할 프로젝트가 없습니다')
                    task=self.retry_failed_step(active)
                elif command == '완료 확인':
                    if not active: raise Blocked('확인할 프로젝트 결과가 없습니다')
                    task=self.accept_result(active,session.get('offered_result_hash'))
                elif command == '중단 해제':
                    self.store.clear_stop(); message='중단을 해제했습니다. 계속을 입력해야 작업을 재개합니다.'
                elif command in ('안녕','안녕하세요','도움말','뭘 할 수 있어','무엇을 할 수 있어?'):
                    message='NEXUS AI입니다. 프로젝트 계획과 이전 작업을 확인하고 작은 작업을 순서대로 실행합니다. 예: 파트2 시작해 / 프로젝트: 두 파일을 순서대로 만들어 / 상태 / 계속. 큰 요청은 계획 확인 후 실행합니다.'
                else:
                    if progress:progress('요청과 프로젝트 계획을 확인하고 있습니다.')
                    current=self.store.task(active) if active else {}
                    stage=detect_stage(command)
                    if (stage and current.get('chapter')==stage and current.get('kind')=='project'
                        and not any(w in command for w in ('새로','처음부터','다시 만들'))):
                        task=self.resume(active,progress)
                    else:
                        with self.store.lock():
                            self.store.check_stop()
                            active=self.store.create(command)
                            pending=self.store.task(active)
                            force=bool(dialogue and dialogue['intent']=='task' and not re.search(r'[^\s]+\.(?:txt|md|py|mjs|cjs|js|html|css|json)\b',command,re.I))
                            pending.update(intent_pending=True,force_project=force,workspace=str(self.broker.root),provider=self.provider)
                            self.store.save(pending)
                            session['active_task']=active
                            session['offered_plan_hash']=session['offered_result_hash']=None
                            self._save_session(session)
                        task=self.run(command, session.get('messages'),ident=active,force_project=force)
                if task:
                    active=task['id']; session['active_task']=active
                    session['offered_plan_hash']=task.get('plan_hash') if task['status']=='PLAN_REVIEW' else None
                    session['offered_result_hash']=task.get('result_hash') if task['status']=='REVIEW_REQUIRED' else None
                    message=self.describe(task)
                    status=task['status']
            except Blocked as exc:
                status='BLOCKED'; message=str(exc)
            session['messages']=(session['messages']+[{'role':'user','text':redact(text)[:1200]},
                                  {'role':'assistant','text':redact(message)[:1200]}])[-12:]
            self._save_session(session)
            response={'session_id':session['id'],'status':status,'message':message}
            if active:response['task_id']=active
            if task and task['status'] in ('COMPLETED','REVIEW_REQUIRED'):
                response['files']=list(task.get('result_files',{})) if task.get('kind')=='project' else [a['path'] for a in (task.get('plan') or {}).get('actions',[]) if a['kind']=='write']
            return response

    def _investment_report_reply(self):
        """Show the latest stored investment report; never start new analysis."""
        row = self.store.db.execute(
            "SELECT data FROM tasks WHERE json_extract(data,'$.investment') IS NOT NULL "
            'ORDER BY rowid DESC LIMIT 1').fetchone()
        if not row:
            return ('아직 투자 분석 보고서가 없습니다. 예: "투자팀에게 비트코인 90일 '
                    '가격 분석 보고서를 만들어"', 'NEEDS_INPUT')
        task = json.loads(row[0])
        inv = task.get('investment') or {}
        lines = ['투자 분석 보고서 확인 (읽기 전용 · 실거래 없음)',
                 f"상태: {task['status']} — 결과 확인과 완료 처리는 별개입니다.",
                 f"자산: {inv.get('symbol')} ({inv.get('asset_type')}), "
                 f"출처: {inv.get('provider')}, 외부 공개 데이터: {inv.get('external_data')}",
                 f"검증 구간 전략 수익률 {inv.get('test_return_pct')}% / "
                 f"단순 보유 {inv.get('benchmark_return_pct')}%",
                 f"최대 낙폭 {inv.get('mdd_pct')}%, 거래 {inv.get('trades')}회",
                 f"보고서: {inv.get('report')}", f"요약: {inv.get('markdown')}"]
        rows = self.store.db.execute(
            "SELECT kind, data FROM events WHERE task=? AND kind IN "
            "('t5_investment_verified','t4_investment_reviewed') ORDER BY seq",
            (task['id'],)).fetchall()
        for kind, data in rows:
            data = json.loads(data)
            label = 'T5 독립 재계산' if kind.startswith('t5') else 'T4 위험 검수'
            passed = '통과' if data.get('passed') is True else '미통과'
            lines.append(f"{label}: {passed} (기록 {task['id'][:8]})")
            if kind.startswith('t4') and data.get('risk_notes'):
                lines.append('  위험 요인: ' + '; '.join(map(str, data['risk_notes']))[:400])
        return '\n'.join(lines), 'CHAT'

    def _save_session(self, session):
        with self.store.db:
            self.store.db.execute('INSERT OR REPLACE INTO conversations VALUES(?,?,?,?,?)',
                (session['id'],str(self.broker.root),self.provider,time.time(),canonical(session)))

    @staticmethod
    def describe(task):
        if task.get('kind') != 'project':
            if task['status']=='COMPLETED': return '요청한 파일 작업과 등록된 검사를 마쳤습니다. 프로젝트 전체 완료를 뜻하지 않습니다.'
            return task['next_action']
        spec=task['project_spec']; plan=task.get('project_plan')
        title=task.get('request_title') or spec.get('title','NEXUS AI')
        lines=[f"프로젝트: {title}", '요청: '+task['original_goal']]
        if not plan:return '\n'.join(lines+[task['next_action']])
        if task['status']=='PLAN_REVIEW':
            if task.get('plan_origin')=='registered_chapter_workflow':
                lines.append('원본 계획서에 연결해 등록한 작업 순서입니다. AI가 새로 만든 계획으로 표시하지 않습니다.')
                lines.append('주의: 현재 API에는 우선순위 변경/재할당과 UI용 동일 출처 제공 기능이 없습니다. 이 기능의 추가·실제 연결 검증 전에는 CH02 전체 완료를 확인할 수 없습니다.')
            lines+=['확인할 목표:', *[f"- {c['id']}: {c['text']}" for c in plan['requirements']], '진행할 작업:']
            for index,step in enumerate(plan['steps']):
                lines.append(f"{index+1}. {step['title']} — 파일: {', '.join(step['paths'])}; 검사: {', '.join(c['kind'] for c in step['checks'])}")
                lines.append('   목표: '+step['goal'])
                for check in step['checks']:
                    if 'expected' in check:lines.append('   확인할 내용: '+str(check['expected']))
            lines+=['아직 실행하지 않았습니다. 이 계획은 고위험 작업의 별도 승인을 대신하지 않습니다.',
                    '기준: '+', '.join(s['path'] for s in spec.get('sources',[]))]
        else:lines.append(f"단계 진행: {task.get('step_cursor',0)}/{len(plan['steps'])}")
        return '\n'.join(lines+[task['next_action']])
