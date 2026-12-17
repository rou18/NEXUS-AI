"""Durable bridge from the human task board to the existing NEXUS engine.

The board owns its task rows in `board.db`; the engine owns plans, approvals,
children and result files in the state root. This module only connects the two:
one board task gets at most one NEXUS task and one queued delivery, and the
engine's real status is copied back. It never starts a second scheduler:
every run goes through the existing Coordinator, which holds the same runner
lock as the interactive launcher.
"""
import json
import sqlite3
import threading
import time
from pathlib import Path

from contextlib import closing
from .state import Blocked, Store

POLL_SECONDS = 1.0
RETRY_SECONDS = 5.0
MAX_ATTEMPTS = 3
# Exponential backoff is capped: a flapping node must not be hammered every
# few seconds, and one that never recovers must not be retried forever.
MAX_BACKOFF_SECONDS = 300.0
# The lease is renewed by a heartbeat that is independent of progress reports:
# a long model call that says nothing for ten minutes must not lose its claim,
# and a killed process must stop renewing so the row returns to the queue.
HEARTBEAT_SECONDS = 60.0
# An upper bound on one delivery. It is far above a real local run, so it only
# catches a wedged run, and the measured cause is written to the board.
TASK_SECONDS = 6 * 3600.0
# A run that reports no step change for this long is recorded as a stall, not
# failed: a slow local model is not a broken task.
STALL_SECONDS = 3600.0
TERMINAL = ('COMPLETED', 'FAILED', 'ROLLED_BACK')
STOPPED = ('STOPPED', 'CANCELLED')
# Engine statuses that stop on their own and wait for a human. A plan approval
# (PLAN_REVIEW) belongs here: the engine is not working any more, so a caller
# that waits for "work finished" must not keep waiting on it. It is not
# COMPLETED either — only a human approval may continue it.
HUMAN_WAIT = ('PLAN_REVIEW', 'PLAN_APPROVAL_REQUIRED', 'AWAITING_APPROVAL',
              'APPROVAL_REQUIRED', 'NEEDS_INPUT', 'REVIEW_REQUIRED',
              'BLOCKED', 'CHAT')

# Engine status -> board column. The board keeps its seven columns, so the
# exact engine status and reason stay in the execution record next to it.
BOARD_STATUS = {
    'CHAT': '계획중', 'NEEDS_INPUT': '계획중', 'PLANNED': '계획중',
    'PLAN_REVIEW': '계획중', 'PLAN_APPROVAL_REQUIRED': '계획중',
    'AWAITING_APPROVAL': '계획중', 'APPROVAL_REQUIRED': '계획중',
    'READY': '계획중', 'RUNNING': '작업중',
    'REVIEW_REQUIRED': '검토중', 'COMPLETED': '완료',
    'BLOCKED': '차단', 'STOPPED': '차단', 'CANCELLED': '차단', 'FAILED': '차단',
}


# The board's team is the real route; a team workflow is never guessed from
# the wording of a title when the board already names the team.
TEAM_KIND = {'blog': 'blog', 'youtube': 'youtube', 'invest': 'investment'}


PRODUCTION_MARKERS = ('기획→조사', '기획·조사·블로그·유튜브·QA',
                       '기획 -> 조사')
# SPRINT 32: the board detail may name the work kind explicitly. It is a work
# order from the row, not a guess from the title wording.
KIND_MARKERS = {'업무 종류: 독립 QA': 'review', '업무 종류: 독립QA': 'review',
                '업무 종류: 종합 보고서': 'report',
                '업무 종류: 쇼츠': 'shorts',
                '업무 종류: 로컬 앱': 'local_app',
                '업무 종류: 영상 제작': 'video'}


def team_kind(task):
    """The team path the board row asks for."""
    base = TEAM_KIND.get(task.get('team'), 'project')
    text = str(task.get('title') or '') + ' ' + str(task.get('detail') or '')
    # The board detail may explicitly order the five-department production
    # flow. That is a work order, not a wording guess from the title.
    for marker, kind in KIND_MARKERS.items():
        if marker in text:
            return kind
    if any(marker in text for marker in PRODUCTION_MARKERS):
        return 'production'
    if base in ('blog', 'youtube'):
        if '블로그' in text and '유튜브' in text:
            return 'collaboration'
    return base


def route_text(task):
    """The board request written so the team workflow owns the same topic."""
    kind = team_kind(task)
    if kind == 'project':
        return execution_goal(task)
    title = ' '.join(str(task.get('title') or '').replace('"', ' ').split())
    words = {'blog': '블로그 글 써줘', 'youtube': '유튜브 대본 써줘',
             'investment': '투자 분석해줘',
             'collaboration': '블로그와 유튜브를 함께 만들어줘',
             'production': '콘텐츠를 기획·조사·블로그·유튜브·QA 순서로 제작해줘',
             'review': '이전 업무 산출물을 독립 검수해줘',
             'report': '다른 업무 결과를 종합한 보고서를 작성해줘',
             'shorts': '사용 권한이 확인된 원본 영상으로 세로 쇼츠를 제작해줘',
             'local_app': '새 격리 폴더에 로컬 앱을 개발해줘',
             'video': '공개 출처로 16:9 로컬 영상을 제작해줘'}[kind]
    text = f'"{title}" 주제로 {words}'
    if task.get('detail'):
        text += '\n\n' + str(task['detail'])
    return text


def execution_goal(task):
    """The engine reads the board's own request; nothing is invented here."""
    from .task_board import TEAMS
    parts = [task['title']]
    if task['detail']:
        parts.append(task['detail'])
    parts.append('담당 팀: ' + TEAMS[task['team']])
    parts.append('우선순위: ' + task['priority'])
    text = '\n\n'.join(parts)
    if len(text) > 8000:
        raise Blocked('업무 제목과 설명이 실행 엔진 한도(8000자)를 넘습니다')
    return text


def read_task(state_dir, ident):
    """Read one engine task without opening a writable Store.

    Polling must never create tables, write events or take the runner lock.
    """
    path = Path(state_dir) / 'state.db'
    if not path.is_file() or not ident:
        return None
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
    try:
        row = db.execute('SELECT data FROM tasks WHERE id=?', (ident,)).fetchone()
    finally:
        db.close()
    return json.loads(row[0]) if row else None


def default_config():
    """The project's local-model config; the board never runs a mock engine."""
    path = Path(__file__).resolve().parent.parent / 'config' / 'desktop.example.json'
    if not path.is_file():
        raise Blocked('로컬 모델 설정이 없습니다: config/desktop.example.json')
    config = json.loads(path.read_text(encoding='utf-8-sig'))
    if config.get('mode') != 'local':
        raise Blocked('업무 보드 실행은 로컬 모델(local) 설정에서만 동작합니다')
    return config


class EngineRunner:
    """Run one real engine task through the existing Coordinator."""

    def __init__(self, state_dir, workspace, config):
        self.state_dir = Path(state_dir)
        self.workspace = Path(workspace)
        self.config = config

    def _coordinator(self, store):
        from .broker import Broker
        from .coordinator import Coordinator
        from .models import Router
        # SPRINT 18-B2 policy: the coordinator decides and starts ordinary
        # new-file work; existing files and high-risk requests still need a
        # human approval. The engine enforces that, not this bridge.
        return Coordinator(store, Broker(self.workspace, store),
                           Router(store, self.config, allow_cloud=False),
                           auto_plan=True)

    def start(self, ident):
        store = Store(self.state_dir)
        try:
            self._coordinator(store).resume(ident)
        finally:
            store.close()

    def configure(self, config):
        """Use a per-task model assignment without mutating the bridge config."""
        self.config = config

    def start_route(self, ident, text, kind):
        """Start the board task on the team path the board assigned.

        Blog, YouTube and investment rows run the existing team workflow
        (real roster assignment, local models, T5/T4 review). Development,
        QA and HQ rows keep the existing project path.
        """
        if kind == 'project':
            return self.start(ident)
        store = Store(self.state_dir)
        try:
            from .workforce import run as run_workforce
            run_workforce(self._coordinator(store), text, ident=ident, kind=kind)
        finally:
            store.close()

    def accept(self, ident, expected_hash):
        """Accept the exact result the human reviewed, through the engine."""
        store = Store(self.state_dir)
        try:
            return self._coordinator(store).accept_result(ident, expected_hash)
        finally:
            store.close()

    def accept_plan(self, ident, expected_hash):
        """Approve the exact plan the human reviewed, through the engine."""
        store = Store(self.state_dir)
        try:
            return self._coordinator(store).accept_plan(ident, expected_hash)
        finally:
            store.close()


class Bridge:
    """One delivery per board task, retried only by an explicit attempt."""

    def __init__(self, board, state_dir, workspace, config, *, problem=None,
                 runner=None, interval=POLL_SECONDS, retry_seconds=RETRY_SECONDS,
                 compute=None, lease_seconds=None, heartbeat_seconds=None,
                 task_seconds=None, stall_seconds=None):
        self.board = board
        # The engine binds a task to its exact workspace path, so record the
        # resolved root here instead of a relative one.
        self.state_dir = Path(state_dir).resolve()
        self.workspace = Path(workspace).resolve()
        self.config = config
        self.problem = problem
        self.runner = runner or EngineRunner(state_dir, workspace, config or {})
        self.interval = interval
        self.retry_seconds = retry_seconds
        if compute is None and isinstance(config, dict) and config.get('compute'):
            from .compute import ComputeManager
            compute = ComputeManager.from_config(config)
        self.compute = compute
        self.failover = None
        if self.compute is not None and all(
                callable(getattr(self.compute, name, None))
                for name in ('status', 'workload', 'assign', 'explain')):
            # Only the real manager exposes measured node state. A test double
            # that implements just `assign` keeps the plain assignment path.
            from .failover import Failover
            self.failover = Failover(
                self.compute,
                policy=(self.compute.config.get('failover')
                        if isinstance(self.compute.config, dict) else None))
        if self.compute is not None:
            from . import local
            limits = self.compute.config.get('timeouts') or {}
            request_seconds = limits.get('request_seconds')
            # `nexus.local` applies the manager's own request limit, and its
            # global override has a 30s floor so a real completion is never cut
            # off. A smaller configured value is still honoured by the manager
            # below; passing it here would raise and silently stop the bridge.
            if not isinstance(request_seconds, (int, float)) \
                    or not 30 <= request_seconds <= 3600:
                request_seconds = None
            local.set_compute_manager(self.compute,
                                      request_timeout=request_seconds)
        limits = (config or {}).get('execution') if isinstance(config, dict) else None
        limits = limits if isinstance(limits, dict) else {}
        from .task_board import LEASE_SECONDS
        self.lease_seconds = float(lease_seconds or limits.get('lease_seconds')
                                   or LEASE_SECONDS)
        self.heartbeat_seconds = float(
            heartbeat_seconds or limits.get('heartbeat_seconds')
            or min(HEARTBEAT_SECONDS, self.lease_seconds / 3))
        self.task_seconds = float(task_seconds or limits.get('task_seconds')
                                  or TASK_SECONDS)
        self.stall_seconds = float(stall_seconds or limits.get('stall_seconds')
                                   or STALL_SECONDS)
        if not 0 < self.heartbeat_seconds < self.lease_seconds:
            raise Blocked('임대 갱신 주기는 임대 시간보다 짧아야 합니다')
        self.current_models = None
        # Measured outcomes of fencing; a stale run's result never lands.
        self.stats = {'lease_lost': 0, 'cancelled': 0, 'timed_out': 0,
                      'settled': 0, 'renewed': 0, 'unproven': 0}
        self.lost = []
        self._wake = threading.Event()
        self._closing = threading.Event()
        self._thread = None
        # The row currently inside a delivery. A graceful shutdown reads this
        # to decide whether it may close the board database or must leave the
        # row to the lease/restart path.
        self.current = None

    def start(self):
        if self._thread is not None:
            return self
        self.board.reconcile()
        self._thread = threading.Thread(target=self._loop, name='nexus-board-engine',
                                        daemon=True)
        self._thread.start()
        return self

    def wake(self):
        self._wake.set()

    def close(self):
        self._closing.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None

    def _loop(self):
        while not self._closing.is_set():
            try:
                self.dispatch_once()
            except Exception:
                # A bridge fault must not take the board server down; the
                # delivery it was handling stays claimed until the next start.
                pass
            self._wake.wait(self.interval)
            self._wake.clear()

    def dispatch_once(self):
        """Claim every due delivery once and run it through the engine."""
        # Human approval happens in the existing Coordinator. Observe it;
        # never create approval here or retry a still-blocked plan.
        for ident, execution in self.board.executions().items():
            if execution.get('state') != 'blocked' or not execution.get('nexus_id'):
                continue
            task = read_task(self.state_dir, execution['nexus_id'])
            if not task:
                continue
            if (task.get('status') == 'READY' and task.get('plan_hash')
                    and task.get('accepted_plan') == task['plan_hash']):
                self.board.defer(ident, '확인된 계획 승인 이후 실행 재개', 0)
            elif task.get('status') != execution.get('engine_status') and task.get('status') in HUMAN_WAIT + TERMINAL:
                self._settle(ident, task)
            elif (task.get('status') in HUMAN_WAIT and task.get('result_hash')
                  and task.get('result_hash') != execution.get('result_hash')):
                # A reviewed result can change without a status change (an
                # adopted delivery or a later revision). The board record must
                # follow the hash the engine actually pins, or the human would
                # approve a result the board never recorded.
                self._settle(ident, task)
        # A claim whose owner died returns to the queue before anything is
        # claimed; the task keeps its retry budget (the run never reported).
        # The owner string names host and pid, so a killed local bridge is
        # recovered at once instead of after the whole lease period.
        from .task_board import owner_token
        self.board.reclaim_stale_owners()
        self.board.expire_leases()
        used = []
        for ident, lease in self.board.claim_leases(
                owner=owner_token(), lease_seconds=self.lease_seconds).items():
            used.append(ident)
            self.current = ident
            try:
                self.deliver(ident, lease)
            except Exception as exc:
                self._retry(ident, lease, '연결 오류: ' + type(exc).__name__)
            finally:
                self.current = None
        return used

    @property
    def busy(self):
        return self.current is not None

    def deliver(self, ident, lease=None):
        if lease is not None and not self.board.holds_lease(ident, lease):
            return self._lease_lost(ident)
        if self.config is None:
            return self._retry(ident, lease,
                               self.problem or '실행 모델 설정이 없습니다')
        # A cancellation that arrived before any work started is honoured
        # before the engine task is created, so nothing runs at all.
        if self.board.cancel_requested(ident):
            return self._cancelled(ident, lease, '취소 요청을 엔진 실행 전에 확인했습니다')
        if (self.state_dir / 'STOP').exists():
            return self.board.defer(
                ident, 'STOP 파일이 있어 실행하지 않았습니다 (사람이 clear-stop 후 다시 시도)',
                60, lease_id=lease)
        try:
            task = self.board.get(ident)
        except KeyError:
            return self.board.finish(ident, 'failed', board_status='차단',
                                     error='업무 보드 행이 사라졌습니다',
                                     lease_id=lease)
        execution = self.board.execution(ident)
        engine_id = execution['nexus_id']
        operation = (execution['outbox'] or {}).get('operation')
        from .staffing import execution_allowed, require_execution
        from .board_delivery import supported_kind
        previous = read_task(self.state_dir, engine_id) if engine_id else None
        if (task.get('team') == 'dev' or team_kind(task) == 'local_app'
                or (previous or {}).get('delivery_kind')
                or (team_kind(task) == 'project' and supported_kind(execution_goal(task)))):
            if not execution_allowed('T2', self.state_dir, self.workspace):
                try:
                    with closing(Store(self.state_dir)) as store:
                        require_execution(store, 'T2', engine_id or f'board:{ident}', self.workspace)
                except Blocked as exc:
                    return self.board.finish(ident, 'blocked', engine_status='BLOCKED',
                                             board_status='차단', error=str(exc), lease_id=lease)
        # Declared input files are a prerequisite of a first run. A rework or
        # an acceptance must still be deliverable over the same row. The board
        # parks the row for a human instead of sending a job with missing data
        # to the model, and the retry route resumes it after the file appears.
        if operation == 'run':
            missing = []
            for name in task.get('inputs') or []:
                target = self.workspace / name
                try:
                    target.relative_to(self.workspace)
                except ValueError:
                    missing.append(name)
                    continue
                if not target.is_file():
                    missing.append(name)
            if missing:
                return self.board.hold(
                    ident, '입력 자료 누락: ' + ', '.join(missing[:5]), lease_id=lease)
        if operation == 'accept':
            return self._accept(ident, engine_id, lease)
        if operation == 'plan':
            # The human approved the plan shown on the board. The engine checks
            # the same hash again before any file is written, then this same
            # delivery continues into the ordinary run.
            expected = (execution.get('outbox') or {}).get('plan_hash')
            if not engine_id or not expected:
                return self._retry(ident, lease,
                                   '승인할 계획 해시가 기록되지 않았습니다')
            accept_plan = getattr(self.runner, 'accept_plan', None)
            if accept_plan is None:
                return self._retry(ident, lease,
                                   '계획 승인을 사용할 수 없습니다')
            try:
                accept_plan(engine_id, expected)
            except Blocked as exc:
                return self.board.finish(
                    ident, 'blocked', engine_status='PLAN_REVIEW',
                    board_status='차단', error='계획 승인 거부: ' + str(exc)[:400],
                    lease_id=lease)
            except Exception as exc:
                return self._retry(ident, lease,
                                   '계획 승인 오류: ' + type(exc).__name__)
            if self.board.set_operation(ident, 'run', lease_id=lease) is None:
                return self._lease_lost(ident)
            self.board.event(ident, 'plan_approved', expected, lease)
            operation = 'run'
        if operation == 'run' and engine_id:
            # A restart or a human retry can find the engine run already
            # finished. Re-running it only raised a blocking error; the board
            # must show the real result and wait for its user instead.
            existing = read_task(self.state_dir, engine_id)
            if existing and existing.get('status') in (TERMINAL + HUMAN_WAIT):
                return self._settle(ident, existing, lease)
        if operation == 'rework':
            try:
                engine_id = self._rework(task, engine_id, execution, lease)
            except Blocked as exc:
                return self._retry(ident, lease, str(exc)[:500])
            if engine_id is None:
                return None
        try:
            if engine_id is None:
                engine_id = self._create(task)
                if not self.board.link(ident, engine_id, lease_id=lease):
                    return self._lease_lost(ident)
        except Blocked as exc:
            return self._retry(ident, lease, str(exc)[:500])
        except Exception as exc:
            return self._retry(ident, lease,
                               '상태 기록을 열지 못했습니다: ' + type(exc).__name__)
        text, kind = route_text(task), team_kind(task)
        if operation == 'rework':
            # The team route derives its brief from the board row, so the
            # rejection reason has to travel with it or the revision reruns the
            # same defect.
            reason = ((execution.get('outbox') or {}).get('rework_reason') or (execution.get('outbox') or {}).get('error') or '').strip()
            if reason:
                text += '\n\n[QA 반려 및 재작업 요청]\n' + reason
        assignment, route = None, None
        if self.compute is not None:
            decision = self.failover.decide(kind) if self.failover else None
            if decision is None:
                assignment = self.compute.assign(kind)
            else:
                assignment = decision['assignment']
                if decision['action'] == 'wait' or assignment is None:
                    return self.board.wait(
                        ident, decision.get('reason') or self._wait_reason(kind),
                        float(self.compute.config.get('wait_retry_seconds', 15)),
                        lease_id=lease)
                if decision.get('downgraded'):
                    # A CPU substitution is recorded as a measured downgrade so
                    # the result is not mistaken for a GPU run.
                    self.board.event(ident, 'compute_fallback',
                                     decision.get('reason'), lease_id=lease)
            if assignment is None:
                return self.board.wait(
                    ident, self._wait_reason(kind),
                    float(self.compute.config.get('wait_retry_seconds', 15)),
                    lease_id=lease)
            task_config = dict(self.config or {})
            task_config.update(local_model=assignment['model'],
                               local_worker_model=assignment['model'],
                               local_critic_model=assignment['model'])
            configure = getattr(self.runner, 'configure', None)
            if configure is not None:
                configure(task_config)
            self.current_models = {
                'planner': assignment['model'],
                'worker': assignment['model'],
                'critic': assignment['model'],
                'node': assignment['node'],
                # CPU/GPU is the measured role of the chosen node, not a guess.
                'role': ((self.compute.config.get('nodes') or {})
                         .get(assignment['node']) or {}).get('role'),
                'endpoint': assignment['endpoint'],
            }
            from urllib.parse import urlsplit
            parts = urlsplit(assignment['endpoint'])
            route = {assignment['model']:
                     (assignment['node'], parts.hostname, parts.port)}
        if self.board.sync(ident, engine_status='', state='running',
                           lease_id=lease) is None:
            return self._lease_lost(ident)
        result = {}

        start = getattr(self.runner, 'start_route', None)

        def work():
            try:
                if start is None:
                    self.runner.start(engine_id)
                elif route is None:
                    start(engine_id, text, kind)
                else:
                    from . import local
                    with local.route_to(route):
                        start(engine_id, text, kind)
            except BaseException as exc:
                result['error'] = exc

        thread = threading.Thread(target=work, name=f'nexus-board-run-{ident}', daemon=True)
        thread.start()
        outcome = self._watch(ident, lease, engine_id, thread)
        latest = read_task(self.state_dir, engine_id)
        # A cancellation that landed between the watcher's last check and the
        # run's own end is still a cancellation: the human's request is durable,
        # so the terminal write must be re-checked against it.
        if outcome in ('finished', 'timeout') and self.board.cancel_requested(ident):
            outcome = 'cancelled'
        if outcome == 'cancelled':
            return self._cancelled(ident, lease)
        if outcome == 'lost':
            return self._lease_lost(ident)
        if outcome == 'timeout':
            return self._timeout(ident, lease)
        if result.get('error') is not None:
            return self._fail(ident, lease, result['error'])
        if latest is None:
            return self._retry(ident, lease, '실행 엔진 상태를 읽지 못했습니다')
        return self._settle(ident, latest, lease)

    def _watch(self, ident, lease, engine_id, thread):
        """Keep the lease alive and watch for cancellation while work runs.

        The heartbeat is independent of progress reports, so a long single
        model call keeps its claim; it stops as soon as the token stops owning
        the row, which is how a killed or superseded executor is detected.
        Returns 'finished', 'cancelled', 'lost' or 'timeout'.
        """
        stop = threading.Event()
        lost = threading.Event()

        def beat():
            while not stop.wait(self.heartbeat_seconds):
                if not self.board.renew(ident, lease_id=lease,
                                        lease_seconds=self.lease_seconds):
                    lost.set()
                    return
                self.stats['renewed'] += 1

        heartbeat = threading.Thread(target=beat,
                                     name=f'nexus-board-heartbeat-{ident}',
                                     daemon=True)
        heartbeat.start()
        deadline = time.monotonic() + self.task_seconds
        last_step, last_change = None, time.monotonic()
        stalled = False
        try:
            while True:
                if lost.is_set():
                    return 'lost'
                if self.board.cancel_requested(ident):
                    return 'cancelled'
                engine_task = read_task(self.state_dir, engine_id)
                if engine_task is not None:
                    step = engine_task.get('step_cursor')
                    if step != last_step:
                        last_step, last_change = step, time.monotonic()
                    elif (not stalled
                          and time.monotonic() - last_change >= self.stall_seconds):
                        # Recorded, never failed: a slow local model is not a
                        # broken task, and the lease heartbeat keeps it alive.
                        stalled = True
                        self.board.event(
                            ident, 'stall',
                            f'{int(self.stall_seconds)}초 동안 단계 진행 없음 '
                            f'(단계 {step})', lease)
                    if self._mirror(ident, engine_task, lease) is None:
                        return 'lost'
                # The run may already be over on the first pass, so its last
                # real status is always mirrored before the loop ends.
                if not thread.is_alive():
                    return 'finished'
                if time.monotonic() >= deadline:
                    return 'timeout'
                thread.join(self.interval)
        finally:
            stop.set()
            heartbeat.join(timeout=5)

    def _accept(self, ident, engine_id, lease=None):
        """Finish a reviewed task only when the engine accepts its result."""
        task = read_task(self.state_dir, engine_id)
        if task is None:
            return self._retry(ident, lease, '실행 엔진 작업을 찾지 못했습니다')
        if task.get('status') == 'COMPLETED':
            # The acceptance already landed before a restart; record it.
            return self._settle(ident, task, lease)
        # Accept exactly the hash the human reviewed: the board saved it when
        # the task entered 검토중, so a later file change cannot slip through.
        execution = self.board.execution(ident) or {}
        expected = execution.get('result_hash')
        if task.get('status') != 'REVIEW_REQUIRED' or not expected:
            return self.board.finish(
                ident, 'blocked', engine_status=task.get('status', ''),
                board_status='검토중', progress=self._progress(task),
                lease_id=lease,
                error='결과 확인 대기 상태가 아닙니다: '
                      + str(task.get('next_action') or task.get('status'))[:300])
        accept = getattr(self.runner, 'accept', None)
        if accept is None:
            return self._retry(ident, lease,
                               '실행 엔진 결과 확인을 사용할 수 없습니다')
        try:
            if task.get('kind') == 'workforce':
                from .results import check_manifest
                if sorted(execution.get('files') or []) != sorted(task.get('result_files') or {}):
                    raise Blocked('검토한 보드의 파일 목록이 변경됐습니다')
                check_manifest(execution.get('hashes'), expected, engine=task)
            accept(engine_id, expected)
        except Blocked as exc:
            return self.board.finish(ident, 'failed', engine_status='FAILED',
                                     board_status='차단',
                                     progress=self._progress(task),
                                     lease_id=lease,
                                     error='결과 확인 거부: ' + str(exc)[:400])
        except Exception as exc:
            return self._retry(ident, lease,
                               '결과 확인 오류: ' + type(exc).__name__)
        latest = read_task(self.state_dir, engine_id) or task
        return self._settle(ident, latest, lease)

    def _create(self, task, *, revision_of=None, revision=0, reason='',
                token=None):
        """Create the one engine task for this board row, or adopt it.

        Adopting by `board_task` means a crash between create and link cannot
        produce a second engine task for the same board row. A rework revision
        is identified by its own token instead, so the first run and every
        later revision stay separate tasks and each one is adopted exactly once.
        """
        store = Store(self.state_dir)
        try:
            # Two board files can both hold a task with id 1 and one state
            # directory. An unlinked legacy task without provenance cannot be
            # assigned to a new board merely because the integer ID matches.
            # Serialize adoption with the first durable insert, including provenance.
            store.db.execute('BEGIN IMMEDIATE')
            for candidate in store.tasks():
                if candidate.get('board_source') != self.board.source:
                    continue
                if revision_of:
                    if candidate.get('rework_token') == token:
                        return candidate['id']
                elif (candidate.get('board_task') == task['id']
                        and not candidate.get('rework_of')):
                    return candidate['id']
            goal = execution_goal(task)
            if revision_of:
                # The reason the first result was rejected is part of the work
                # order: a revision that never sees it would repeat the defect.
                goal = (goal + '\n\n[QA 반려 및 재작업 요청]\n' + str(reason)
                        + '\n이전 결과물은 보존되어 있으며, 지적된 항목을 실제로 고친 '
                          '새 결과를 제출하세요.')
            data = {}
            # A board row is a work order with a title, detail, team and
            # priority, so the engine runs it through the project workflow
            # that produces a result. Without this the engine asks the user
            # what result they want and the board task never progresses.
            data.update(workspace=str(self.workspace),
                        provider=self.config.get('mode', 'local'),
                        intent_pending=True, force_project=True,
                        board_task=task['id'],
                        board_source=self.board.source, auto_plan=True)
            from .board_delivery import supported_kind
            delivery_kind = supported_kind(execution_goal(task)) if team_kind(task) == 'project' else None
            if delivery_kind:
                data.update(delivery_kind=delivery_kind, auto_plan=False)
            if revision_of:
                data.update(rework_of=str(revision_of), revision=int(revision),
                            rework_token=token)
            return store.create(goal, board_context=data)
        finally:
            store.close()

    def _rework(self, task, engine_id, execution, lease=None):
        """Turn a recorded rejection into a new engine revision.

        The reviewed run is not resumed in place: `resume()` stops at
        REVIEW_REQUIRED because that result is waiting for a human. A new task
        carries the rejection reason, records which run it replaces, and the
        old run is frozen so its result can no longer be accepted.
        """
        old = read_task(self.state_dir, engine_id) if engine_id else None
        if old is None:
            raise Blocked('재작업할 원본 실행 기록을 찾지 못했습니다')
        revision = int(execution.get('rework') or 0)
        if revision < 1:
            raise Blocked('재작업 회차가 기록되지 않았습니다')
        token = f'{self.board.source}:{task["id"]}:{revision}'
        # Recovery can see either side of the cross-database link. Never
        # interpret the same request as rejection of its own replacement.
        if old.get('superseded_by') or old.get('rework_token') == token:
            child = old if not old.get('superseded_by') else read_task(
                self.state_dir, old['superseded_by'])
            if (not child or child.get('rework_token') != token
                    or child.get('board_source') != self.board.source
                    or child.get('board_task') != task['id']
                    or child.get('superseded_by')
                    or child is not old and child.get('rework_of') != engine_id):
                raise Blocked('이미 더 새 재작업 결과로 대체된 실행입니다')
            if not self.board.link(task['id'], child['id'], lease_id=lease):
                return self._lease_lost(task['id'])
            return child['id']
        if old.get('status') != 'REVIEW_REQUIRED':
            raise Blocked('검토 대기 중인 실행만 재작업할 수 있습니다: '
                          + str(old.get('status')))
        reason = ((execution.get('outbox') or {}).get('rework_reason') or (execution.get('outbox') or {}).get('error') or '').strip()
        if not reason:
            raise Blocked('재작업 사유가 기록되지 않았습니다')
        new_id = self._create(task, revision_of=engine_id, revision=revision,
                              reason=reason, token=token)
        store = Store(self.state_dir)
        try:
            store.db.execute('BEGIN IMMEDIATE')
            frozen = store.task(engine_id)
            if (frozen.get('status') != 'REVIEW_REQUIRED'
                    or frozen.get('superseded_by') not in (None, new_id)):
                raise Blocked('재작업 원본 상태가 변경됐습니다')
            if frozen.get('superseded_by') != new_id:
                frozen.update(superseded_by=new_id, superseded_at=time.time(),
                              superseded_revision=revision)
                store.save(frozen)
        finally:
            store.close()
        if not self.board.link(task['id'], new_id, lease_id=lease):
            return self._lease_lost(task['id'])
        self.board.event(
            task['id'], 'rework_created',
            json.dumps({'from': engine_id, 'to': new_id, 'revision': revision,
                        'preserved_result_hash': old.get('result_hash'),
                        'preserved_files': sorted(old.get('result_files') or {})},
                       ensure_ascii=False)[:500], lease_id=lease)
        return new_id

    def _wait_reason(self, kind):
        """Measured reason a high-performance task waits instead of downgrading."""
        detail = self.compute.explain(kind)
        rows = [f"{row.get('node')}/{row.get('model')}: {row.get('reason')}"
                for row in detail.get('checked') or []]
        text = '연산 자원 대기: ' + (', '.join(rows) or '설정된 노드 없음')
        return text[:500]

    def _progress(self, engine_task):
        """Read-only copy of the engine's real plan, QA and result fields."""
        plan = engine_task.get('project_plan') or {}
        steps = plan.get('steps') or []
        files = engine_task.get('result_files') or {}
        checks = (engine_task.get('evidence') or {}).get('project_checks') or []
        children = engine_task.get('children') or []
        child = read_task(self.state_dir, children[-1]) if children else None
        critic = ((child or {}).get('evidence') or {}).get('critic') or {}
        if engine_task.get('delivery'):
            review = engine_task['delivery'].get('qa') or {}
            critic = {'status': 'PASS' if review.get('approved') is True else 'BLOCKED', 'reason': '납품 독립 QA 기록'}
        # A team workflow ran its own T5/T4 steps; those real steps are the
        # QA evidence when the project check list is empty.
        workforce = engine_task.get('workforce') or {}
        assignment = [row for row in (workforce.get('assignment') or [])
                      if isinstance(row, dict)]
        team_steps = workforce.get('steps') or []
        # The board records the real team and staff ids that own the work.
        team = ','.join(sorted({str(row.get('team_id')) for row in assignment
                                 if row.get('team_id')})) or None
        staff = ','.join(sorted({str(row.get('agent_id')) for row in assignment
                                  if row.get('agent_id')})) or None
        if not checks and team_steps:
            qa = {'checks': len(team_steps),
                  'passed': sum(1 for step in team_steps
                                if step.get('status') == 'COMPLETED'),
                  'critic': next((step.get('status') for step in team_steps
                                  if step.get('id') in ('qa', 'risk')), None),
                  'reason': '팀 워크플로 단계: ' + ', '.join(
                      f"{step.get('id')}={step.get('status')}"
                      for step in team_steps)[:300]}
        validation = (engine_task.get('delivery') or {}).get('validation')
        if validation is not None:
            verified_checks = validation.get('checks') or []
            qa = {'checks': len(verified_checks),
                  'passed': sum(row.get('ok') is True for row in verified_checks),
                  'validation_status': validation['status'],
                  'critic': critic.get('status') if (engine_task['delivery'].get('qa')) else 'NOT RUN',
                  'reason': str(engine_task['delivery'].get('reason') or '')[:300]}
        plan_view = None
        if plan:
            plan_view = {
                'hash': engine_task.get('plan_hash'),
                'accepted': (engine_task.get('accepted_plan')
                             == engine_task.get('plan_hash')),
                'summary': str(plan.get('summary') or '')[:400],
                'requirements': [{'id': str(row.get('id')),
                                  'text': str(row.get('text'))[:300]}
                                 for row in plan.get('requirements') or []
                                 if isinstance(row, dict)][:20],
                'steps': [{'id': str(row.get('id')),
                           'title': str(row.get('title'))[:120],
                           'paths': list(row.get('paths') or [])[:20]}
                          for row in steps if isinstance(row, dict)][:20],
            }
        return {
            'plan': plan_view,
            'step': engine_task.get('step_cursor'),
            'steps': len(steps),
            # A rework revision carries its own 1-based number. Reading the
            # engine's repair attempts here used to reset the board's rework
            # counter on every revision, which removed the upper bound.
            'rework': (int(engine_task.get('revision') or 0)
                       or len(engine_task.get('failed_attempts') or [])),
            'result_hash': engine_task.get('result_hash'),
            'files': sorted(files),
            'hashes': files,
            'qa': qa if validation is not None or (not checks and team_steps) else {
                   'checks': len(checks),
                   'passed': sum(1 for check in checks if check.get('passed')),
                   'critic': critic.get('status'),
                   'reason': str(critic.get('reason') or '')[:300]},
            'models': dict(getattr(self, 'current_models', None) or {
                       'planner': self.config.get('local_model'),
                       'worker': self.config.get('local_worker_model'),
                       'critic': self.config.get('local_critic_model')}),
            'team': team,
            'staff': staff,
        }

    def _mirror(self, ident, engine_task, lease=None):
        status = engine_task.get('status', '')
        return self.board.sync(ident, engine_status=status, state='running',
                               board_status=BOARD_STATUS.get(status),
                               progress=self._progress(engine_task),
                               lease_id=lease)

    @staticmethod
    def completion_evidence(engine_task, progress):
        """Whether a run produced a result a human may accept.

        A status of COMPLETED alone is not completion: the engine can finish a
        conversational turn with nothing to deliver. The board marks work done
        only when a result file, an accepted delivery validation, a passing
        project check or a completed team QA step really exists.
        Returns (ok, reason).
        """
        delivery = engine_task.get('delivery') or {}
        validation = delivery.get('validation') or {}
        checks = (engine_task.get('evidence') or {}).get('project_checks') or []
        workforce = engine_task.get('workforce') or {}
        team_steps = workforce.get('steps') or []
        files = progress.get('files') or []
        if any(check.get('passed') is not True for check in checks):
            return False, '완료 조건 미충족: 실패 또는 미확인 프로젝트 검사'
        if validation and validation.get('status') not in ('PASS', 'APPROVED', 'ok', 'passed'):
            return False, '완료 조건 미충족: 납품 검증 실패'
        if any(step.get('status') in ('FAILED', 'BLOCKED') for step in team_steps):
            return False, '완료 조건 미충족: 팀 단계 실패'
        if files:
            return True, f'결과물 {len(files)}개'
        if validation.get('status') in ('PASS', 'APPROVED', 'ok', 'passed'):
            return True, '납품 검증 통과'
        if any(check.get('passed') for check in checks):
            return True, '프로젝트 검사 통과'
        if any(step.get('id') in ('qa', 'review') and step.get('status') == 'COMPLETED'
               for step in team_steps):
            return True, '팀 검수 완료'
        return False, '완료 조건 미충족: 결과물 파일과 검수 증거가 없습니다'

    def _settle(self, ident, engine_task, lease=None):
        # The single place a terminal state is written also honours a pending
        # cancellation, so a late "finished" observation can never win.
        if self.board.cancel_requested(ident):
            return self._cancelled(ident, lease)
        status = engine_task.get('status', '')
        progress = self._progress(engine_task)
        files = progress['files']
        self.stats['settled'] += 1
        if status == 'COMPLETED':
            ok, reason = self.completion_evidence(engine_task, progress)
            if not ok:
                self.stats['unproven'] += 1
                return self.board.finish(
                    ident, 'blocked', engine_status=status,
                    board_status='검토중', files=files, progress=progress,
                    lease_id=lease, error=reason)
            return self.board.finish(ident, 'done', engine_status=status,
                                     board_status='완료', files=files,
                                     progress=progress, lease_id=lease)
        if status in TERMINAL or status in STOPPED:
            return self.board.finish(ident, 'failed', engine_status=status,
                                     board_status='차단', files=files,
                                     progress=progress, lease_id=lease,
                                     error='실행 엔진 결과: ' + status)
        # PLAN_REVIEW, BLOCKED, NEEDS_INPUT and REVIEW_REQUIRED wait for a
        # human step in NEXUS; retrying would only repeat the same state.
        return self.board.finish(
            ident, 'blocked', engine_status=status,
            board_status=BOARD_STATUS.get(status), files=files,
            progress=progress, lease_id=lease,
            error=str(engine_task.get('next_action') or status)[:500])

    def _retry(self, ident, lease, reason):
        execution = self.board.execution(ident) or {}
        outbox = execution.get('outbox') or {}
        attempts = outbox.get('attempts', 0)
        if attempts < MAX_ATTEMPTS:
            delay = min(self.retry_seconds * (2 ** max(0, attempts - 1)),
                        MAX_BACKOFF_SECONDS)
            return self.board.defer(ident, reason[:500], delay, lease_id=lease)
        return self.board.finish(ident, 'failed', board_status='차단',
                                 error=reason[:500], lease_id=lease)

    def _fail(self, ident, lease, exc):
        reason = str(exc) if isinstance(exc, Blocked) else type(exc).__name__
        return self._retry(ident, lease, '실행 엔진 오류: ' + reason)

    def _lease_lost(self, ident):
        """A fenced-out run stopped writing; the board keeps the newer owner."""
        from .task_board import LEASE_LOST
        self.stats['lease_lost'] += 1
        self.lost.append({'task': ident, 'reason': LEASE_LOST,
                          'at': time.time()})
        self.board.event(ident, 'lease_lost', LEASE_LOST)
        return None

    def _cancelled(self, ident, lease=None, reason=None):
        """Close the row as cancelled; the engine's late result is discarded."""
        from .task_board import CANCELLED
        self.stats['cancelled'] += 1
        text = reason or CANCELLED
        return self.board.finish(
            ident, 'cancelled', engine_status='CANCELLED', board_status='차단',
            error=text[:500], lease_id=lease)

    def _timeout(self, ident, lease=None):
        """One delivery exceeded the configured limit; record the real cause."""
        self.stats['timed_out'] += 1
        reason = ('실행 제한시간 ' + str(int(self.task_seconds))
                  + '초를 넘었습니다. 임대는 반납하고 업무는 차단으로 기록합니다')
        return self.board.finish(ident, 'failed', engine_status='TIMEOUT',
                                 board_status='차단', error=reason,
                                 lease_id=lease)
