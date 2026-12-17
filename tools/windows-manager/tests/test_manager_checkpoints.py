import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


HELPER = Path(__file__).resolve().parents[1] / 'manager' / 'checkpoints.py'


def digest(value):
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode()).hexdigest()


class CheckpointTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.state = self.root / '.nexus'
        self.state.mkdir()
        self.path = self.state / 'state.db'
        self.journal = self.root / 'boot.json'
        self.sql('CREATE TABLE tasks(id TEXT PRIMARY KEY, data TEXT)')
        self.sql('CREATE TABLE approvals(id TEXT PRIMARY KEY, task TEXT, hash TEXT, action TEXT, expires REAL, used INTEGER)')
        self.sql('CREATE TABLE checkpoints(task TEXT, path TEXT, before BLOB, after TEXT)')

    def sql(self, query, args=()):
        connection = sqlite3.connect(self.path)
        try:
            with connection:
                connection.execute(query, args)
        finally:
            connection.close()

    def task(self, number, status, **fields):
        ident = f'{number:032x}'
        data = dict(id=ident, goal='private input: not permitted', status=status, cursor=0, **fields)
        self.sql('INSERT OR REPLACE INTO tasks VALUES (?,?)', (ident, json.dumps(data)))
        return ident

    def report(self, boot=None, ok=True, ack=None):
        args = [sys.executable, '-B', '-X', 'utf8', str(HELPER), '--root', str(self.root)]
        if boot:
            args += ['--boot-id', boot, '--journal', str(self.journal)]
        if ack:
            args += ['--ack-digest', ack]
        result = subprocess.run(args, capture_output=True, text=True, encoding='utf-8', timeout=10)
        self.assertEqual(result.returncode, 0 if ok else 1, result.stderr)
        self.assertNotIn('private input', result.stdout)
        return json.loads(result.stdout)

    def test_stop_held_interrupted_tasks_and_approval(self):
        plan = {'actions': [{'kind':'write'}]}
        checked = self.task(1, 'RUNNING', plan=plan, approved_plan=digest(plan))
        self.task(2, 'RUNNING', plan=plan, approved_plan='f' * 64)
        self.task(3, 'FAILED')
        self.task(4, 'PLAN_REVIEW')
        self.task(5, 'COMPLETED')
        self.task(6, 'BLOCKED')
        self.sql('INSERT INTO approvals VALUES (?,?,?,?,?,?)', ('e'*32, f'{6:032x}', '0'*64, 'private input', 0, 0))
        self.sql('INSERT INTO checkpoints VALUES (?,?,?,?)', (checked, 'private input', b'private input', 'a'*64))
        self.sql('CREATE TABLE adaptive_jobs(id TEXT, status TEXT, report TEXT)')
        self.sql('INSERT INTO adaptive_jobs VALUES(?,?,?)', ('e'*16, 'open', json.dumps({'project_id':checked})))
        self.sql('CREATE TABLE api_jobs(id INTEGER,task TEXT,status TEXT,operation TEXT)')
        self.sql("INSERT INTO api_jobs VALUES(1,?,?,'resume')", (checked, 'running'))
        before = self.path.read_bytes()
        report = self.report()
        self.assertEqual(report['counts']['resumable'], 1)
        self.assertEqual(report['counts']['failed_unverified'], 2)
        self.assertEqual(report['counts']['needs_approval'], 2)
        self.assertTrue(report['hold_agents'])
        self.assertTrue(report['hold_api'])
        self.assertEqual(report['open_issues'][0]['project_id'], checked)
        self.assertFalse(report['emergency_stop'])
        self.assertEqual(report['tasks']['resumable'][0]['id'], checked)
        self.assertEqual(report['tasks']['resumable'][0]['checkpoint_files'], 1)
        (self.state / 'STOP').touch()
        self.assertTrue(self.report()['emergency_stop'])
        self.assertEqual(before, self.path.read_bytes())
        self.assertTrue((self.state / 'STOP').exists())

    def test_compare_boot_and_unlisted_checkpoint_without_mutating_sources(self):
        for i in range(40):
            self.task(i, 'FAILED')
        baseline = self.report('boot-one')['boot']
        self.assertEqual(baseline['state'], 'baseline')
        self.assertFalse(baseline['checkpoint_persistence_verified'])
        self.assertEqual(self.report('boot-one')['boot']['state'], 'same_boot')
        matched = self.report('boot-two')['boot']
        self.assertEqual(matched['state'], 'new_boot_checkpoints_matched')
        self.assertTrue(matched['checkpoint_persistence_verified'])
        pair = matched['last_comparison']
        self.assertEqual(pair['before']['boot_id'], 'boot-one')
        self.assertEqual(pair['after']['boot_id'], 'boot-two')
        self.assertEqual(pair['before']['sha256'], pair['after']['sha256'])
        self.assertEqual(self.report('boot-two')['boot']['last_transition'], matched['last_transition'])
        self.task(39, 'BLOCKED')
        changed = self.report('boot-three')
        self.assertEqual(changed['boot']['state'], 'new_boot_checkpoints_changed')
        self.assertFalse(changed['boot']['checkpoint_persistence_verified'])
        self.assertTrue(changed['hold_agents'])
        self.assertTrue(changed['hold_api'])
        self.assertGreater(changed['pending_count'], len(changed['tasks']['failed_unverified']))

    def test_acknowledgement_requires_current_boot_digest_and_preserves_stop(self):
        self.task(1, 'FAILED')
        self.report('boot-one')
        self.task(2, 'FAILED')
        changed = self.report('boot-two')
        evidence = changed['boot']['last_mismatch']
        self.assertTrue(self.report('boot-two')['hold_agents'])
        current_hash = changed['checkpoint_sha256']
        journal = self.journal.read_bytes()
        self.report('boot-three', ack=current_hash, ok=False)
        self.report('boot-two', ack='f'*64, ok=False)
        self.assertEqual(self.journal.read_bytes(), journal)
        (self.state / 'STOP').touch()
        acked = self.report('boot-two', ack=current_hash)
        self.assertEqual(acked['boot']['state'], 'acknowledged')
        self.assertTrue(acked['emergency_stop'])
        self.assertTrue(acked['hold_api'])
        self.assertEqual(acked['boot']['last_mismatch'], evidence)
        self.assertFalse(acked['boot']['checkpoint_persistence_verified'])
        (self.state / 'STOP').unlink()
        self.assertFalse(self.report('boot-two')['hold_agents'])
        self.assertEqual(json.loads(self.journal.read_text())['acknowledgement']['sha256'], current_hash)

    def test_project_with_failed_current_child_stays_unverified(self):
        child = self.task(2, 'FAILED', parent_id=f'{1:032x}')
        plan = {'steps': [{'id':'one'}]}
        self.task(1, 'RUNNING', kind='project', project_plan=plan, accepted_plan=digest(plan),
                  plan_hash=digest(plan), step_cursor=0, children=[child])
        self.assertEqual(self.report()['counts']['failed_unverified'], 2)

    def test_empty_baseline_corrupt_journal_and_unreadable_store(self):
        self.report('boot-one')
        self.assertEqual(self.report('boot-two')['boot']['state'], 'new_boot_no_pending')
        self.journal.write_text('{broken')
        self.assertTrue(self.report('boot-two', ok=False)['hold_agents'])
        self.assertEqual(self.journal.read_text(), '{broken')
        self.path.unlink()
        result = self.report(ok=False)
        self.assertFalse(self.path.exists())
        self.assertFalse(result['ok'])
        self.assertTrue(result['hold_api'])

    def test_install_profile_and_live_wal(self):
        (self.root / 'config').mkdir()
        profile = self.root / 'config' / 'install.local.json'
        moved = self.root / 'alternate'
        self.state.rename(moved)
        profile.write_text(json.dumps({'state': str(moved), 'workspace': str(self.root / 'sandbox')}))
        db = sqlite3.connect(moved / 'state.db')
        self.addCleanup(db.close)
        self.assertEqual(db.execute('PRAGMA journal_mode=WAL').fetchone()[0], 'wal')
        ident = 'a'*32
        db.execute('INSERT INTO tasks VALUES(?,?)', (ident, json.dumps({'id':ident,'status':'FAILED'})))
        db.commit()
        self.assertEqual(self.report()['counts']['failed_unverified'], 1)
        self.assertFalse(self.state.exists())
