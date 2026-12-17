import sqlite3
import tempfile
import unittest
from pathlib import Path

from nexus.board_engine import (HUMAN_WAIT, TERMINAL, Bridge, execution_goal,
                                read_task)
from nexus.state import Blocked, Store
from nexus.task_board import Board, Conflict


FIELDS = {'title': '실제 실행', 'detail': '엔진까지 간다', 'team': 'dev',
          'status': '대기', 'priority': '보통'}


class FakeRunner:
    """Test double for the Coordinator; the real model run is verified apart."""

    def __init__(self, state_dir, mode='complete'):
        self.state_dir = Path(state_dir)
        self.mode = mode
        self.calls = []
        self.accepts = []

    def _record(self, ident, status):
        store = Store(self.state_dir)
        try:
            task = store.task(ident)
            if status == 'RUNNING':
                task.update(
                    status='RUNNING', next_action='1/2 단계',
                    project_plan={'steps': [{'id': 's1'}, {'id': 's2'}]},
                    step_cursor=1,
                    workforce={'status': 'RUNNING', 'steps': [
                        {'id': 'research', 'status': 'RUNNING'}],
                        'assignment': [{'agent_id': 'T3-2', 'team_id': 'T3',
                                        'tool': 'research', 'step': 'research',
                                        'role': '조사'}]})
            elif status in ('PLAN_REVIEW', 'NEEDS_INPUT'):
                # A plan that waits for a human has no child step and no file.
                task.update(status=status, next_action='계획 승인 대기',
                            project_plan={'steps': [{'id': 's1'}]},
                            step_cursor=0, children=[])
            else:
                child = store.create('결과 파일 작성')
                data = store.task(child)
                data.update(parent_id=ident, step_id='s1', status='COMPLETED',
                            evidence={'critic': {'status': 'PASS',
                                                 'reason': '검사 통과'}})
                store.save(data)
                task.update(status=status, next_action='결과를 확인하세요',
                            children=[child], step_cursor=2,
                            result_files={'result.md': 'a' * 64},
                            result_hash='b' * 64,
                            evidence={'project_checks': [{'passed': True,
                                                          'path': 'result.md'}]})
            store.save(task)
        finally:
            store.close()

    def start(self, ident):
        self.calls.append(ident)
        self._record(ident, 'RUNNING')
        if self.mode == 'raise':
            raise Blocked('로컬 모델을 호출할 수 없습니다')
        if self.mode == 'failed':
            self._record(ident, 'FAILED')
        elif self.mode == 'plan':
            self._record(ident, 'PLAN_REVIEW')
        elif self.mode in ('review', 'refuse'):
            self._record(ident, 'REVIEW_REQUIRED')
        else:
            self._record(ident, 'COMPLETED')

    def accept(self, ident, expected_hash):
        self.accepts.append((ident, expected_hash))
        if self.mode == 'refuse':
            raise Blocked('결과 해시가 다릅니다')
        store = Store(self.state_dir)
        try:
            task = store.task(ident)
            task.update(status='COMPLETED')
            store.save(task)
        finally:
            store.close()


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / 'state'
        self.workspace = self.root / 'workspace'
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.board.close)

    def register(self, **overrides):
        fields = dict(FIELDS)
        fields.update(overrides)
        task = self.board.create(fields)
        if fields['status'] == '대기':
            self.board.queue(task['id'])
        return task

    def bridge(self, runner, retry_seconds=0):
        config = {'mode': 'local', 'local_model': 'planner-model',
                  'local_worker_model': 'worker-model',
                  'local_critic_model': 'critic-model'}
        return Bridge(self.board, self.state, self.workspace, config,
                      runner=runner, interval=.01, retry_seconds=retry_seconds)

    def engine_tasks(self, ident):
        store = Store(self.state)
        try:
            return [task for task in store.tasks()
                    if task.get('board_task') == ident]
        finally:
            store.close()

    def test_a_waiting_task_reaches_the_engine_exactly_once(self):
        task = self.register()
        self.assertEqual(self.board.execution(task['id'])['outbox']['status'],
                         'pending')
        runner = FakeRunner(self.state)
        self.assertEqual(self.bridge(runner).dispatch_once(), [task['id']])
        self.assertEqual(len(runner.calls), 1)
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(execution['engine_status'], 'COMPLETED')
        self.assertEqual(execution['files'], ['result.md'])
        self.assertEqual(execution['hashes'], {'result.md': 'a' * 64})
        self.assertEqual(execution['step'], 2)
        self.assertEqual(execution['steps'], 2)
        self.assertEqual(execution['result_hash'], 'b' * 64)
        self.assertEqual(execution['rework'], 0)
        self.assertEqual(execution['qa']['critic'], 'PASS')
        self.assertEqual((execution['qa']['checks'], execution['qa']['passed']),
                         (1, 1))
        self.assertEqual(execution['models'], {'planner': 'planner-model',
                                               'worker': 'worker-model',
                                               'critic': 'critic-model'})
        self.assertEqual(execution['team'], 'T3')
        self.assertEqual(execution['staff'], 'T3-2')
        self.assertEqual(execution['nexus_id'], runner.calls[0])
        self.assertEqual(self.board.get(task['id'])['status'], '완료')
        engine = read_task(self.state, execution['nexus_id'])
        self.assertEqual(engine['board_task'], task['id'])
        self.assertIn('실제 실행', engine['goal'])
        self.assertIn('담당 팀: 개발팀', engine['goal'])
        self.assertEqual(len(self.engine_tasks(task['id'])), 1)

        self.bridge(runner).dispatch_once()
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(len(self.engine_tasks(task['id'])), 1)

    def test_a_manual_record_never_queues_an_engine_run(self):
        task = self.board.create(dict(FIELDS, status='작업중'))
        self.assertIsNone(self.board.execution(task['id']))
        self.assertIsNone(self.board.snapshot()['tasks'][0]['execution'])

    def test_failed_runs_are_bounded_and_keep_their_real_reason(self):
        task = self.register()
        runner = FakeRunner(self.state, 'raise')
        bridge = self.bridge(runner)
        bridge.dispatch_once()
        first = self.board.execution(task['id'])
        self.assertEqual(first['outbox']['status'], 'pending')
        self.assertEqual(first['outbox']['attempts'], 1)
        self.assertIn('로컬 모델을 호출할 수 없습니다', first['error'])
        # The engine really reported RUNNING before it raised, so the board
        # shows that real progress rather than the waiting column.
        self.assertEqual(self.board.get(task['id'])['status'], '작업중')

        bridge.dispatch_once()
        bridge.dispatch_once()
        last = self.board.execution(task['id'])
        self.assertEqual(last['outbox']['status'], 'failed')
        self.assertEqual(last['outbox']['attempts'], 3)
        self.assertIn('로컬 모델을 호출할 수 없습니다', last['error'])
        self.assertEqual(self.board.get(task['id'])['status'], '차단')
        self.assertEqual(len(runner.calls), 3)
        self.assertEqual(len(self.engine_tasks(task['id'])), 1)

    def test_a_human_column_change_is_not_overwritten(self):
        task = self.register(title='사람이 바꾼 업무')
        self.board.sync(task['id'], engine_status='RUNNING', state='running',
                        board_status='작업중')
        self.assertEqual(self.board.get(task['id'])['status'], '작업중')
        self.board.patch(task['id'], {'status': '검토중'})
        self.board.sync(task['id'], engine_status='COMPLETED', state='done',
                        board_status='완료')
        self.assertEqual(self.board.get(task['id'])['status'], '검토중')
        self.assertEqual(self.board.execution(task['id'])['engine_status'],
                         'COMPLETED')

    def test_a_running_row_is_not_deleted_and_a_queued_row_cleans_up(self):
        task = self.register()
        self.assertEqual(self.board.claim(), [task['id']])
        with self.assertRaises(Conflict):
            self.board.delete(task['id'])
        self.assertEqual(self.board.get(task['id'])['title'], '실제 실행')
        self.board.finish(task['id'], 'done', engine_status='COMPLETED',
                          board_status='완료')
        self.assertEqual(self.board.delete(task['id']), {'deleted': task['id']})
        self.assertIsNone(self.board.execution(task['id']))

        queued = self.register(title='큐에서 삭제')
        self.assertEqual(self.board.delete(queued['id']),
                         {'deleted': queued['id']})
        self.assertIsNone(self.board.execution(queued['id']))
        self.assertEqual(self.board.claim(), [])

    def test_a_restart_delivers_a_claimed_run_again(self):
        task = self.register()
        self.assertEqual(self.board.claim(), [task['id']])
        reopened = Board(self.root / 'board.db')
        self.addCleanup(reopened.close)
        reopened.reconcile()
        self.assertEqual(reopened.execution(task['id'])['outbox']['status'],
                         'pending')
        runner = FakeRunner(self.state)
        Bridge(reopened, self.state, self.workspace, {'mode': 'local'},
               runner=runner, interval=.01, retry_seconds=0).dispatch_once()
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(reopened.execution(task['id'])['state'], 'done')

    def test_a_crash_between_create_and_link_adopts_the_engine_task(self):
        task = self.register()
        bridge = self.bridge(FakeRunner(self.state))
        engine_id = bridge._create(self.board.get(task['id']))
        self.assertIsNone(self.board.execution(task['id'])['nexus_id'])
        self.assertEqual(bridge._create(self.board.get(task['id'])), engine_id)
        self.assertEqual(len(self.engine_tasks(task['id'])), 1)

    def test_two_boards_sharing_a_state_dir_never_adopt_each_other(self):
        other = Board(self.root / 'other.db')
        self.addCleanup(other.close)
        first = self.register()
        second = other.create(dict(FIELDS))
        other.queue(second['id'])
        self.assertEqual(first['id'], second['id'])
        one = self.bridge(FakeRunner(self.state))._create(self.board.get(first['id']))
        two = Bridge(other, self.state, self.workspace, {'mode': 'local'},
                     runner=FakeRunner(self.state), interval=.01,
                     retry_seconds=0)._create(other.get(second['id']))
        self.assertNotEqual(one, two)
        store = Store(self.state)
        try:
            tasks = store.tasks()
        finally:
            store.close()
        self.assertEqual(len(tasks), 2)
        self.assertEqual({task['board_task'] for task in tasks},
                         {first['id'], second['id']})
        self.assertEqual({task['board_source'] for task in tasks},
                         {self.board.source, other.source})
        # A restart re-adopts the same engine task for the same board row.
        again = self.bridge(FakeRunner(self.state))._create(
            self.board.get(first['id']))
        self.assertEqual(again, one)

    def test_the_board_team_selects_the_real_route(self):
        from nexus.board_engine import route_text, team_kind
        blog = dict(FIELDS, team='blog', title='재택근무 생산성')
        self.assertEqual(team_kind(blog), 'blog')
        self.assertIn('"재택근무 생산성" 주제로 블로그 글 써줘', route_text(blog))
        youtube = dict(FIELDS, team='youtube', title='재택근무 생산성')
        self.assertEqual(team_kind(youtube), 'youtube')
        self.assertIn('유튜브 대본', route_text(youtube))
        invest = dict(FIELDS, team='invest', title='삼성전자')
        self.assertEqual(team_kind(invest), 'investment')
        dev = dict(FIELDS, team='dev', title='웹 앱')
        self.assertEqual(team_kind(dev), 'project')
        self.assertIn('담당 팀: 개발팀', route_text(dev))
        both = dict(FIELDS, team='blog', title='블로그 정리',
                    detail='유튜브 대본도 필요하다')
        self.assertEqual(team_kind(both), 'collaboration')

    def test_a_stop_file_defers_without_calling_the_engine(self):
        self.state.mkdir(parents=True, exist_ok=True)
        (self.state / 'STOP').touch()
        task = self.register()
        runner = FakeRunner(self.state)
        self.bridge(runner).dispatch_once()
        self.assertEqual(runner.calls, [])
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['outbox']['status'], 'pending')
        self.assertIn('STOP', execution['error'])
        self.assertEqual(self.board.get(task['id'])['status'], '대기')

    def test_polling_never_writes_the_state_db(self):
        task = self.register()
        self.bridge(FakeRunner(self.state)).dispatch_once()
        engine_id = self.board.execution(task['id'])['nexus_id']
        db = self.state / 'state.db'
        before = db.read_bytes()
        for _ in range(3):
            self.assertEqual(read_task(self.state, engine_id)['status'],
                             'COMPLETED')
        self.assertEqual(db.read_bytes(), before)

    def test_the_engine_goal_is_the_board_request(self):
        task = self.register(title='블로그 초안', detail='출처를 적는다', team='blog')
        goal = execution_goal(self.board.get(task['id']))
        self.assertIn('블로그 초안', goal)
        self.assertIn('출처를 적는다', goal)
        self.assertIn('담당 팀: 블로그팀', goal)
        with self.assertRaises(Blocked):
            execution_goal(dict(self.board.get(task['id']), title='x' * 8000,
                                detail='y' * 2000))

    def test_done_on_a_reviewed_task_goes_through_the_engine_accept(self):
        task = self.register()
        runner = FakeRunner(self.state, 'review')
        bridge = self.bridge(runner)
        bridge.dispatch_once()
        self.assertEqual(self.board.get(task['id'])['status'], '검토중')
        self.board.patch(task['id'], {'status': '완료'})
        queued = self.board.request_accept(task['id'])
        self.assertEqual(queued['outbox']['operation'], 'accept')
        self.assertEqual(queued['outbox']['status'], 'pending')
        self.assertEqual(queued['board_status'], '완료')
        bridge.dispatch_once()
        self.assertEqual(runner.accepts, [(runner.calls[0], 'b' * 64)])
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(execution['engine_status'], 'COMPLETED')
        self.assertEqual(execution['error'], '')
        self.assertEqual(self.board.get(task['id'])['status'], '완료')

    def test_a_refused_accept_overrides_the_human_done(self):
        task = self.register()
        runner = FakeRunner(self.state, 'refuse')
        bridge = self.bridge(runner)
        bridge.dispatch_once()
        self.board.patch(task['id'], {'status': '완료'})
        self.board.request_accept(task['id'])
        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'failed')
        self.assertIn('결과 해시가 다릅니다', execution['error'])
        self.assertEqual(self.board.get(task['id'])['status'], '차단')

    def test_a_legacy_board_db_gains_the_progress_columns(self):
        legacy = self.root / 'legacy.db'
        db = sqlite3.connect(legacy)
        db.executescript('''
            CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT,
              title TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
              team TEXT NOT NULL, status TEXT NOT NULL,
              priority TEXT NOT NULL, created_at REAL NOT NULL,
              updated_at REAL NOT NULL);
            CREATE TABLE execution (task INTEGER PRIMARY KEY, nexus_id TEXT,
              state TEXT NOT NULL, board_status TEXT,
              attempts INTEGER NOT NULL DEFAULT 0, engine_status TEXT,
              error TEXT, files TEXT NOT NULL DEFAULT '[]',
              requested_at REAL NOT NULL, started_at REAL,
              updated_at REAL NOT NULL);
        ''')
        db.execute("INSERT INTO tasks(title,detail,team,status,priority,"
                   "created_at,updated_at) VALUES('이전 업무','','dev','검토중','보통',1,1)")
        db.commit()
        db.close()
        board = Board(legacy)
        self.addCleanup(board.close)
        columns = {row[1] for row in board.db.execute(
            'PRAGMA table_info(execution)')}
        self.assertTrue({'hashes', 'step', 'steps', 'rework', 'result_hash',
                         'qa', 'models'} <= columns)
        self.assertEqual(board.tasks()[0]['title'], '이전 업무')

    def test_a_plan_approval_counts_as_work_that_stopped(self):
        """PLAN_REVIEW waits for a human, so it is not still running.

        A caller that waits for "all work finished" used to miss it and sat
        idle until its own timeout; the engine was never working.
        """
        self.assertIn('PLAN_REVIEW', HUMAN_WAIT)
        self.assertIn('REVIEW_REQUIRED', HUMAN_WAIT)
        self.assertNotIn('PLAN_REVIEW', TERMINAL)
        task = self.register()
        runner = FakeRunner(self.state, mode='plan')
        bridge = Bridge(self.board, self.state, self.workspace, {'mode': 'local'},
                        runner=runner, interval=.01, retry_seconds=0)
        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['engine_status'], 'PLAN_REVIEW')
        self.assertEqual(execution['board_status'], '계획중')
        self.assertEqual(self.board.tasks()[0]['status'], '계획중')
        # The engine record itself must not be rewritten into a completion.
        record = read_task(self.state, execution['nexus_id'])
        self.assertEqual(record['status'], 'PLAN_REVIEW')

    def test_an_missing_model_config_never_runs_a_mock_engine(self):
        task = self.register()
        runner = FakeRunner(self.state)
        bridge = Bridge(self.board, self.state, self.workspace, None,
                        problem='로컬 모델 설정이 없습니다', runner=runner,
                        interval=.01, retry_seconds=0)
        bridge.dispatch_once()
        self.assertEqual(runner.calls, [])
        self.assertIn('로컬 모델 설정이 없습니다',
                      self.board.execution(task['id'])['error'])


class _StubCompute:
    """Only the measured interface Bridge uses; no network in these tests."""

    def __init__(self, assignment):
        self.assignment = assignment
        self.config = {'wait_retry_seconds': 15,
                       'timeouts': {'queue_seconds': 1,
                                    'request_seconds': 300}}

    def assign(self, kind):
        return self.assignment

    def explain(self, kind):
        return {'checked': [{'node': 'worker',
                             'model': 'qwen2.5-coder:14b',
                             'reason': '\uc624\ud504\ub77c\uc778'}]}

    def endpoint_for_model(self, model):
        return ('127.0.0.1', 11436, 'worker')


class ComputeBridgeTests(unittest.TestCase):
    def setUp(self):
        from nexus import local
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / 'state'
        self.workspace = self.root / 'workspace'
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.board.close)
        self.addCleanup(lambda: local.set_compute_manager(None))

    def register(self, **overrides):
        fields = dict(FIELDS)
        fields.update(overrides)
        task, _, _ = self.board.register(fields, None, 'test')
        return task

    def test_offline_worker_waits_without_burning_an_attempt(self):
        task = self.register(team='dev')
        bridge = Bridge(self.board, self.state, self.workspace, {'mode': 'local'},
                        runner=FakeRunner(self.state), interval=.01,
                        retry_seconds=0, compute=_StubCompute(None))
        bridge.deliver(task['id'])
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['outbox']['status'], 'pending')
        self.assertEqual(execution['outbox']['attempts'], 0)
        self.assertEqual(execution['outbox']['waits'], 1)
        self.assertEqual(self.board.tasks()[0]['status'],
                         '\ub300\uae30')
        self.assertIn('\uc5f0\uc0b0 \uc790\uc6d0 \ub300\uae30',
                      execution['error'])

    def test_assignment_is_passed_to_the_real_runner_and_recorded(self):
        task = self.register(team='dev')
        runner = FakeRunner(self.state)
        stub = _StubCompute({
            'kind': 'project', 'workload': 'code', 'node': 'worker',
            'model': 'qwen2.5-coder:14b',
            'endpoint': 'http://127.0.0.1:11436',
            'fallback': False, 'reason': '\uae30\ubcf8 \ubc30\uc815'})
        bridge = Bridge(self.board, self.state, self.workspace, {'mode': 'local'},
                        runner=runner, interval=.01, retry_seconds=0,
                        compute=stub)
        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        self.assertEqual(execution['state'], 'done')
        self.assertEqual(runner.calls, [execution['nexus_id']])
        self.assertEqual(bridge.current_models['node'], 'worker')
        self.assertEqual(bridge.current_models['worker'],
                         'qwen2.5-coder:14b')


if __name__ == '__main__':
    unittest.main()
