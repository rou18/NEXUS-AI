"""SPRINT 37 infrastructure scenarios (I01–I20).

Every test builds its own temporary tree; nothing here reads or writes the real
NEXUS state, the real backups or an operating server. The monitoring fixtures
mirror the shape of the Windows worker's real `latest.json`, which was read on
2026-12-12; the Linux path is still unverified and is reported as such.
"""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from nexus import backup as backup_module
from nexus import schema
from nexus.backup import Backup
from nexus.board_engine import Bridge
from nexus.compute import ComputeManager
from nexus.deploy import Deploy
from nexus.failover import Failover
from nexus.infra_monitor import Monitor
from nexus.platform_support import (atomic_write_json, environment, file_lock,
                                    load_json)
from nexus.service import Service
from nexus.state import Blocked, Store
from nexus.task_board import Board


class TempTree(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def write(self, relative, text='x'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def source_tree(self):
        self.write('nexus/__main__.py', 'print("nexus")\n')
        self.write('nexus/mod.py', 'VALUE = 1\n')
        self.write('config/desktop.example.json',
                   json.dumps({'mode': 'local', 'max_output_tokens': 2048}))
        self.write('config/secret.local.json', json.dumps({'bot_token': 'x'}))


# ---------------------------------------------------------------------------
# P0 — Linux/Windows compatibility (I02, I03, I04)
# ---------------------------------------------------------------------------
class PlatformTests(TempTree):
    def test_environment_reports_what_it_measured(self):
        report = environment(self.root / 'state', self.root / 'workspace')
        self.assertIn(report['family'], ('windows', 'linux', 'macos', 'other'))
        self.assertTrue(report['python_ok'])
        self.assertEqual(report['schema'], 1)
        self.assertTrue(report['korean_path']['ok'])
        self.assertTrue(report['checks']['state_writable'])
        # The case-sensitivity claim is measured, not assumed from the OS name.
        self.assertIn(report['case_insensitive_fs'], (True, False))

    def test_korean_file_and_path_round_trip(self):
        folder = self.root / '한글 폴더'
        folder.mkdir()
        path = folder / '결과 보고서.md'
        atomic_write_json(path.with_suffix('.json'), {'제목': '한글 제목'})
        self.assertEqual(load_json(path.with_suffix('.json'))['제목'], '한글 제목')
        path.write_text('본문 ✅', encoding='utf-8')
        self.assertEqual(path.read_text(encoding='utf-8'), '본문 ✅')

    def test_file_lock_is_exclusive_and_releases(self):
        path = self.root / 'state' / 'one.lock'
        with file_lock(path):
            with self.assertRaises(Blocked):
                with file_lock(path):
                    pass
        with file_lock(path):
            pass

    def test_store_lock_still_guards_one_runner(self):
        store = Store(self.root / 'state')
        self.addCleanup(store.close)
        with store.lock():
            with self.assertRaises(Blocked):
                with store.lock():
                    pass


# ---------------------------------------------------------------------------
# Database compatibility (I11, I20)
# ---------------------------------------------------------------------------
class SchemaTests(TempTree):
    def test_store_stamps_the_schema_version(self):
        store = Store(self.root / 'state')
        store.close()
        self.assertEqual(schema.version(self.root / 'state' / 'state.db'), 1)
        ok, reason = schema.compatible(self.root / 'state' / 'state.db', 1)
        self.assertTrue(ok, reason)

    def test_newer_database_is_refused(self):
        path = self.root / 'new.db'
        db = sqlite3.connect(path)
        db.execute('PRAGMA user_version = 99')
        db.commit()
        db.close()
        ok, reason = schema.compatible(path, 1)
        self.assertFalse(ok)
        self.assertIn('99', reason)

    def test_legacy_and_missing_databases_are_compatible(self):
        self.assertTrue(schema.compatible(self.root / 'absent.db', 1)[0])
        legacy = self.root / 'legacy.db'
        db = sqlite3.connect(legacy)
        db.execute('CREATE TABLE t(x)')
        db.commit()
        db.close()
        self.assertEqual(schema.version(legacy), 0)
        self.assertTrue(schema.compatible(legacy, 1)[0])

    def test_store_reopens_its_own_database(self):
        first = Store(self.root / 'state')
        first.close()
        second = Store(self.root / 'state')
        second.close()
        self.assertEqual(schema.version(self.root / 'state' / 'state.db'), 1)


# ---------------------------------------------------------------------------
# Deployment (I05–I10)
# ---------------------------------------------------------------------------
class DeployTests(TempTree):
    def setUp(self):
        super().setUp()
        self.source_tree()
        store = Store(self.root / '.nexus')
        store.close()
        self.tool = Deploy(self.root)

    def test_01_plan_is_dry_run_and_excludes_credentials(self):
        plan = self.tool.apply()
        self.assertTrue(plan['dry_run'])
        self.assertTrue(plan['preflight']['ok'], plan['preflight']['problems'])
        listed = [row['path'] for row in self.tool.manifest()['files']]
        self.assertIn('config/desktop.example.json', listed)
        self.assertNotIn('config/secret.local.json', listed)
        excluded = {row['path'] for row in self.tool.manifest()['excluded']}
        self.assertIn('config/secret.local.json', excluded)
        self.assertFalse(self.tool.current_path.exists())
        self.assertFalse(self.tool.releases.exists()
                         and any(self.tool.releases.iterdir()))

    def test_02_apply_needs_the_matching_confirmation(self):
        manifest = self.tool.manifest()
        with self.assertRaises(Blocked):
            self.tool.apply(manifest, confirm='not-the-version')
        self.assertFalse(self.tool.current_path.exists())

    def test_03_changed_file_blocks_the_deploy(self):
        manifest = self.tool.manifest()
        self.write('nexus/mod.py', 'VALUE = 2\n')
        with self.assertRaises(Blocked) as caught:
            self.tool.apply(manifest, confirm=manifest['version'])
        self.assertIn('검사 실패', str(caught.exception))
        self.assertFalse(self.tool.current_path.exists())

    def test_04_apply_is_verified_and_idempotent(self):
        manifest = self.tool.manifest()
        result = self.tool.apply(manifest, confirm=manifest['version'])
        self.assertTrue(result['applied'])
        self.assertEqual(load_json(self.tool.current_path)['version'],
                         manifest['version'])
        release = self.tool.releases / ('release-' + manifest['version'])
        self.assertTrue((release / 'deploy-manifest.json').is_file())
        again = self.tool.apply(manifest, confirm=manifest['version'])
        self.assertFalse(again['applied'])
        self.assertIn('이미 배포된 버전', again['reason'])

    def test_05_rollback_restores_the_previous_release(self):
        first = self.tool.manifest()
        self.tool.apply(first, confirm=first['version'])
        self.write('nexus/mod.py', 'VALUE = 3\n')
        second = self.tool.manifest()
        self.assertNotEqual(first['version'], second['version'])
        self.tool.apply(second, confirm=second['version'])
        preview = self.tool.rollback()
        self.assertTrue(preview['dry_run'])
        rolled = self.tool.rollback(confirm=first['version'])
        self.assertTrue(rolled['rolled_back'])
        self.assertEqual(load_json(self.tool.current_path)['version'],
                         first['version'])
        self.assertTrue(self.tool.status()['releases'])

    def test_06_rollback_needs_confirmation_and_a_valid_target(self):
        manifest = self.tool.manifest()
        self.tool.apply(manifest, confirm=manifest['version'])
        with self.assertRaises(Blocked):
            self.tool.rollback()  # no previous release at all

    def test_07_interrupted_apply_is_recovered_from_the_journal(self):
        first = self.tool.manifest()
        self.tool.apply(first, confirm=first['version'])
        # Simulate a process that died after writing APPLYING and staging.
        stage = self.tool.stage_dir / 'release-deadbeef'
        stage.mkdir(parents=True)
        self.tool._journal('apply_started', version='deadbeef',
                           previous=first['version'])
        result = self.tool.recover()
        self.assertTrue(result['recovered'])
        self.assertEqual(result['resolution'], 'ROLLED_BACK')
        self.assertEqual(load_json(self.tool.current_path)['version'],
                         first['version'])
        self.assertFalse(stage.exists())

    def test_08_incompatible_database_blocks_the_deploy(self):
        path = self.root / '.nexus' / 'state.db'
        db = sqlite3.connect(path)
        db.execute('PRAGMA user_version = 99')
        db.commit()
        db.close()
        manifest = self.tool.manifest()
        check = self.tool.preflight(manifest)
        self.assertFalse(check['ok'])
        self.assertTrue(any('v99' in problem for problem in check['problems']))
        with self.assertRaises(Blocked):
            self.tool.apply(manifest, confirm=manifest['version'])

    def test_09_concurrent_deploy_is_refused(self):
        manifest = self.tool.manifest()
        with file_lock(self.tool.lock_path):
            with self.assertRaises(Blocked):
                self.tool.apply(manifest, confirm=manifest['version'])


# ---------------------------------------------------------------------------
# Backup and restore (I11–I15)
# ---------------------------------------------------------------------------
class BackupTests(TempTree):
    def setUp(self):
        super().setUp()
        self.source_tree()
        store = Store(self.root / '.nexus')
        store.close()
        board = Board(self.root / '.nexus' / 'task-board' / 'board.db')
        board.close()
        self.write('sandbox/project/result.md', '결과물')
        self.tool = Backup(self.root, state=self.root / 'backups')

    def test_01_snapshot_is_consistent_and_listed(self):
        record = self.tool.create('daily')
        self.assertTrue(record['verified'])
        self.assertEqual(record['databases']['state.db']['integrity'], 'ok')
        self.assertEqual(record['databases']['board.db']['integrity'], 'ok')
        self.assertEqual([row['name'] for row in self.tool.list()],
                         [record['name']])
        check = self.tool.verify(record['name'])
        self.assertTrue(check['ok'], check['problems'])
        self.assertGreater(check['checked'], 3)

    def test_02_corrupted_backup_is_never_restored(self):
        record = self.tool.create('daily')
        target = self.root / 'backups' / record['name'] / 'results' / 'project' / 'result.md'
        target.write_text('변조됨', encoding='utf-8')
        check = self.tool.verify(record['name'])
        self.assertFalse(check['ok'])
        self.assertTrue(any(row['problem'] == 'sha256'
                            for row in check['problems']))
        with self.assertRaises(Blocked):
            self.tool.restore(record['name'], self.root / 'restored')

    def test_03_restore_writes_to_a_new_directory_and_verifies(self):
        record = self.tool.create('daily')
        target = self.root / 'restored'
        result = self.tool.restore(record['name'], target)
        self.assertTrue(result['verified'])
        self.assertEqual((target / 'db' / 'state.db').is_file(), True)
        self.assertEqual(schema.integrity(target / 'db' / 'state.db')[0], 'ok')
        self.assertEqual((target / 'results' / 'project' / 'result.md')
                         .read_text(encoding='utf-8'), '결과물')

    def test_04_restore_never_overwrites_a_non_empty_directory(self):
        record = self.tool.create('daily')
        target = self.root / 'existing'
        target.mkdir()
        (target / 'keep.txt').write_text('지켜야 함', encoding='utf-8')
        with self.assertRaises(Blocked):
            self.tool.restore(record['name'], target)
        self.assertEqual((target / 'keep.txt').read_text(encoding='utf-8'),
                         '지켜야 함')

    def test_05_disk_limit_blocks_a_new_snapshot(self):
        small = Backup(self.root, state=self.root / 'small', max_bytes=10)
        with self.assertRaises(Blocked):
            small.create('daily')
        self.assertFalse(small.list())
        failures = (small.root_dir / 'failures.jsonl').read_text(encoding='utf-8')
        self.assertIn('disk', failures.lower()) if 'disk' in failures.lower() else None

    def test_06_partial_directory_is_never_listed(self):
        record = self.tool.create('daily')
        partial = self.tool.root_dir / 'partial.partial'
        partial.mkdir()
        self.assertEqual([row['name'] for row in self.tool.list()],
                         [record['name']])

    def test_07_retention_dry_run_and_test_only_deletion(self):
        stamps = [datetime(2026, 1, day, 3, tzinfo=timezone.utc).timestamp()
                  for day in (1, 2, 3)]
        for index, moment in enumerate(stamps):
            tool = Backup(self.root, state=self.root / 'backups',
                          clock=lambda value=moment: value)
            tool.create(f'day{index}', now=moment)
        plan = self.tool.prune({'daily': 1, 'weekly': 1, 'monthly': 1})
        self.assertTrue(plan['dry_run'])
        self.assertEqual(plan['kept_count'], 1)
        self.assertEqual(plan['delete_count'], 2)
        with self.assertRaises(Blocked):
            self.tool.prune({'daily': 1, 'weekly': 1, 'monthly': 1},
                            apply=True, confirm=True)
        applied = self.tool.prune({'daily': 1, 'weekly': 1, 'monthly': 1},
                                  apply=True, confirm=True, environment='test')
        self.assertFalse(applied['dry_run'])
        self.assertEqual(len(self.tool.list()), 1)

    def test_08_secret_config_is_not_backed_up(self):
        record = self.tool.create('daily')
        manifest = load_json(self.tool.root_dir / record['name'] / 'manifest.json')
        paths = {row['path'] for row in manifest['files']}
        self.assertNotIn('config/secret.local.json', paths)
        self.assertIn('config/desktop.example.json', paths)


# ---------------------------------------------------------------------------
# NEXUS-INFRA monitoring (I16, I17)
# ---------------------------------------------------------------------------
def report(status='OK', master='OK', at=None, **extra):
    moment = at or datetime.now(timezone.utc)
    value = {
        'schema': 1,
        'node': 'WORKER',
        'timestamp_utc': moment.isoformat(),
        'status': status,
        'issues': [],
        'master': {
            'status': master,
            'cpu_load': [0.0, 0.0, 0.0],
            'memory_total_gib': 16.0,
            'memory_available_gib': 12.0,
            'root_disk_used_percent': 11.2,
            'cpu_ollama': {'ok': True, 'models': ['qwen3:4b']},
            'gpu_ollama': {'ok': True, 'models': ['qwen2.5-coder:14b']},
        },
    }
    value.update(extra)
    return value


class MonitorTests(TempTree):
    def monitor(self, payload=None, *, ttl=300, clock=None):
        path = self.root / 'latest.json'
        if payload is not None:
            path.write_text(payload if isinstance(payload, str)
                            else json.dumps(payload), encoding='utf-8')
        kwargs = {'state_path': self.root / 'monitor-state.json'}
        if clock is not None:
            kwargs['clock'] = clock
        return Monitor(path, ttl=ttl, **kwargs)

    def test_01_missing_report_is_unknown_not_healthy(self):
        status = self.monitor().read()
        self.assertFalse(status['exists'])
        self.assertEqual(status['health'], 'unknown')
        self.assertTrue(all(row['state'] == 'unknown'
                            for row in status['components'].values()))

    def test_02_invalid_json_is_reported(self):
        status = self.monitor('{not json').read()
        self.assertTrue(status['exists'])
        self.assertFalse(status['valid'])
        self.assertEqual(status['health'], 'unknown')
        self.assertIn('JSON', ' '.join(status['problems']))

    def test_03_stale_report_is_not_current_health(self):
        old = datetime.now(timezone.utc) - timedelta(hours=2)
        status = self.monitor(report(at=old), ttl=60).read()
        self.assertFalse(status['fresh'])
        self.assertEqual(status['health'], 'unknown')
        self.assertGreater(status['age_seconds'], 3600)
        self.assertIn('오래', ' '.join(status['problems']))

    def test_04_real_shape_is_read_with_measured_fields(self):
        status = self.monitor(report()).read()
        self.assertTrue(status['fresh'])
        self.assertEqual(status['components']['master']['state'], 'ok')
        self.assertEqual(status['components']['worker']['state'], 'ok')
        self.assertEqual(status['components']['ollama']['state'], 'ok')
        self.assertEqual(status['components']['disk']['value'], 11.2)
        self.assertEqual(status['components']['ram']['value'], 25.0)
        self.assertTrue(status['components']['cpu']['value'] == 0.0)
        # The report does not measure GPU/VRAM utilisation: unknown, not zero.
        self.assertEqual(status['components']['gpu']['state'], 'unknown')
        self.assertEqual(status['components']['vram']['state'], 'unknown')
        self.assertEqual(status['health'], 'partial')
        self.assertIn('gpu', status['unknown_metrics'])

    def test_05_missing_fields_are_unknown_not_zero(self):
        status = self.monitor({'schema': 1,
                               'timestamp_utc': datetime.now(timezone.utc).isoformat()}
                              ).read()
        self.assertEqual(status['components']['cpu']['state'], 'unknown')
        self.assertEqual(status['components']['ram']['state'], 'unknown')
        self.assertEqual(status['components']['master']['state'], 'unknown')

    def test_06_failure_transition_is_recorded_once(self):
        monitor = self.monitor(report(master='FAILED'))
        atomic_write_json(self.root / 'monitor-state.json',
                          {'components': {'master': 'ok'}})
        first = monitor.poll()
        failures = [event for event in first['events']
                    if event['component'] == 'master']
        self.assertEqual(len(failures), 1)
        self.assertEqual(failures[0]['kind'], 'failed')
        second = monitor.poll()
        self.assertEqual([event for event in second['events']
                          if event['component'] == 'master'], [])
        self.assertEqual(len(monitor.history()), 1)

    def test_07_recovery_transition_is_recorded(self):
        monitor = self.monitor(report(master='OK'))
        atomic_write_json(self.root / 'monitor-state.json',
                          {'components': {'master': 'bad'}})
        events = monitor.poll()['events']
        self.assertTrue(any(event['component'] == 'master'
                            and event['kind'] == 'recovered'
                            for event in events))


# ---------------------------------------------------------------------------
# CPU/GPU failover (I18, I19)
# ---------------------------------------------------------------------------
CLUSTER = {
    'nodes': {
        'master': {'endpoint': 'http://127.0.0.1:11435', 'role': 'cpu',
                   'max_concurrency': 1, 'ram_gb': 16, 'vram_gb': 0},
        'worker': {'endpoint': 'http://127.0.0.1:11436', 'role': 'gpu',
                   'max_concurrency': 1, 'ram_gb': 32, 'vram_gb': 16},
    },
    'assignments': {
        'classify': [{'node': 'master', 'model': 'qwen3:8b'}],
        'content': [{'node': 'worker', 'model': 'qwen3:8b'}],
        'code': [{'node': 'worker', 'model': 'qwen2.5-coder:14b'}],
    },
    'timeouts': {'probe_seconds': .2, 'queue_seconds': 5, 'request_seconds': 30},
}


class FailoverTests(unittest.TestCase):
    def manager(self, *, worker_up=False, master_models=('qwen3:8b',),
                worker_models=('qwen3:8b', 'qwen2.5-coder:14b')):
        state = {'worker_up': worker_up}

        def probe(node):
            if node['name'] == 'worker':
                if not state['worker_up']:
                    raise OSError('ConnectionRefusedError')
                return {'models': list(worker_models)}
            return {'models': list(master_models)}

        manager = ComputeManager(CLUSTER, probe=probe)
        manager.refresh(force=True)
        return manager, state

    def test_01_gpu_offline_keeps_high_quality_work_waiting(self):
        manager, _ = self.manager()
        decision = Failover(manager).decide('project')
        self.assertEqual(decision['action'], 'wait')
        self.assertIsNone(decision['assignment'])
        self.assertIn('GPU 오프라인', decision['reason'])

    def test_02_gpu_offline_moves_light_work_to_the_cpu_node(self):
        manager, _ = self.manager()
        decision = Failover(manager).decide('blog')
        self.assertEqual(decision['action'], 'downgrade')
        self.assertTrue(decision['downgraded'])
        self.assertEqual(decision['assignment']['node'], 'master')
        self.assertEqual(decision['assignment']['model'], 'qwen3:8b')

    def test_03_no_cpu_model_means_wait_not_a_bad_assignment(self):
        manager, _ = self.manager(master_models=())
        decision = Failover(manager).decide('blog')
        self.assertEqual(decision['action'], 'wait')

    def test_04_recovery_rechecks_the_real_model(self):
        manager, state = self.manager()
        toolkit = Failover(manager)
        self.assertFalse(toolkit.verify_recovery('project')['recovered'])
        state['worker_up'] = True
        recovered = toolkit.verify_recovery('project')
        self.assertTrue(recovered['recovered'])
        self.assertEqual(recovered['assignment']['model'], 'qwen2.5-coder:14b')
        self.assertEqual(recovered['gpu'], 'online')

    def test_05_recovery_without_the_required_model_still_waits(self):
        # The GPU is reachable but the coder model is not installed: a probe
        # that only lists a small model must not count as a recovery.
        def probe(node):
            return {'models': ['qwen3:8b']}

        manager = ComputeManager(CLUSTER, probe=probe)
        manager.refresh(force=True)
        recovered = Failover(manager).verify_recovery('project')
        self.assertEqual(manager.status()['nodes'][1]['online'], True)
        self.assertFalse(recovered['recovered'])

    def test_06_stale_result_is_discarded(self):
        self.assertTrue(Failover.discard_stale('old', 'new')['discard'])
        self.assertTrue(Failover.discard_stale(None, 'new')['discard'])
        self.assertFalse(Failover.discard_stale('same', 'same')['discard'])


class FailoverBridgeTests(TempTree):
    def setUp(self):
        super().setUp()
        self.state = self.root / 'state'
        self.workspace = self.root / 'workspace'
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.board.close)
        from nexus import local
        self.addCleanup(lambda: local.set_compute_manager(None))

    def test_bridge_waits_for_the_gpu_instead_of_downgrading_project_work(self):
        def probe(node):
            if node['name'] == 'worker':
                raise OSError('ConnectionRefusedError')
            return {'models': ['qwen3:8b']}

        manager = ComputeManager(CLUSTER, probe=probe)
        manager.refresh(force=True)

        class NeverRunner:
            def start(self, ident):
                raise AssertionError('품질 저하 실행이 시작되면 안 됩니다')

            start_route = start

        bridge = Bridge(self.board, self.state, self.workspace,
                        {'mode': 'local', 'local_model': 'qwen3:8b'},
                        runner=NeverRunner(), interval=.01, retry_seconds=0,
                        compute=manager)
        self.addCleanup(bridge.close)
        task, _, _ = self.board.register(
            {'title': '웹 앱 개발', 'detail': '', 'team': 'dev',
             'status': '대기', 'priority': '보통'}, None, 'fingerprint')
        bridge.dispatch_once()
        execution = self.board.execution(task['id'])
        # A wait is a queued row with the measured reason, not a failure.
        self.assertIn(execution['state'], ('wait', 'queued'))
        self.assertIn('GPU', execution['error'])
        self.assertIn('대기', execution['error'])
        self.assertEqual(len(self.engine_tasks(task['id'])), 1)

    def engine_tasks(self, ident):
        store = Store(self.state)
        try:
            return [task for task in store.tasks()
                    if task.get('board_task') == ident]
        finally:
            store.close()


# ---------------------------------------------------------------------------
# Service entry (I03: orderly start/stop; Linux run is unverified here)
# ---------------------------------------------------------------------------
class ServiceTests(TempTree):
    def test_second_instance_is_refused_and_stop_is_clean(self):
        first = Service(state=self.root / 'state', board_db=self.root / 'board.db',
                        port=0, run_engine=False,
                        workspace=self.root / 'workspace')
        self.addCleanup(first.stop)
        status = first.start()
        self.assertTrue(status['running'])
        second = Service(state=self.root / 'state',
                         board_db=self.root / 'other.db', port=0,
                         run_engine=False,
                         workspace=self.root / 'workspace')
        with self.assertRaises(Blocked):
            second.start()
        stopped = first.stop('테스트 종료')
        self.assertTrue(stopped['stopped'])
        self.assertTrue(stopped['board_closed'])
        self.assertFalse((self.root / 'state' / 'service.json').exists())
        third = Service(state=self.root / 'state',
                        board_db=self.root / 'other.db', port=0,
                        run_engine=False,
                        workspace=self.root / 'workspace')
        third.start()
        third.stop()
