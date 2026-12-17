import time
import unittest

from nexus import stall


def task(ident=1, status='PLANNED', **extra):
    row = {'id': ident, 'title': f'업무 {ident}', 'status': status}
    row.update(extra)
    return row


def event(kind, at, ident=1, **data):
    return {'at': at, 'task': str(ident), 'kind': kind, 'data': data}


class DiagnoseTests(unittest.TestCase):
    def now(self):
        return 10_000.0

    def test_planned_task_without_a_run_is_a_queue_stall(self):
        rows = stall.diagnose([task()], [event('task_created', self.now() - 600)], now=self.now())
        row = rows['tasks'][0]
        self.assertEqual(row['cause'], 'queue_stalled')
        self.assertTrue(row['stalled'])
        self.assertTrue(row['recoverable'])
        self.assertIn('워커', row['next_action'])

    def test_task_with_no_events_is_not_called_stalled(self):
        row = stall.diagnose([task()], [], now=self.now())['tasks'][0]
        self.assertEqual(row['cause'], 'no_activity')
        self.assertFalse(row['stalled'])
        self.assertIsNone(row['recoverable'])

    def test_run_without_any_local_call_is_engine_not_connected(self):
        events = [event('workforce_lease_acquired', self.now() - 500)]
        runs = [{'task': '1', 'status': 'RUNNING', 'started': self.now() - 400,
                 'heartbeat': self.now() - 50, 'lease_until': self.now() + 60}]
        row = stall.diagnose([task(status='RUNNING')], events, runs=runs,
                             now=self.now())['tasks'][0]
        self.assertEqual(row['cause'], 'engine_not_connected')
        self.assertTrue(row['stalled'])

    def test_open_local_call_past_the_deadline_is_model_latency(self):
        events = [event('local_start', self.now() - 400, role='writer', model='qwen3:8b')]
        row = stall.diagnose([task(status='RUNNING')], events, now=self.now())['tasks'][0]
        self.assertEqual(row['cause'], 'model_latency')
        self.assertTrue(row['stalled'])
        self.assertIn('모델', row['next_action'])

    def test_finished_local_call_is_running(self):
        events = [event('local_start', self.now() - 30), event('local_result', self.now() - 10)]
        row = stall.diagnose([task(status='RUNNING')], events, now=self.now())['tasks'][0]
        self.assertEqual(row['cause'], 'running')
        self.assertFalse(row['stalled'])

    def test_three_rejections_stop_automatic_retries(self):
        events = [event('t1_youtube_script_rejected', self.now() - 300),
                  event('t1_youtube_script_rejected', self.now() - 200),
                  event('t1_youtube_script_rejected', self.now() - 100)]
        row = stall.diagnose([task(status='RUNNING')], events, now=self.now())['tasks'][0]
        self.assertEqual(row['cause'], 'retry_loop')
        self.assertFalse(row['recoverable'])
        self.assertTrue(row['stalled'])

    def test_review_required_is_waiting_not_stalled(self):
        row = stall.diagnose([task(status='REVIEW_REQUIRED')],
                             [event('t4_content_qa_rejected', self.now() - 60)],
                             now=self.now())['tasks'][0]
        self.assertEqual(row['cause'], 'awaiting_review')
        self.assertFalse(row['stalled'])
        self.assertFalse(row['recoverable'])

    def test_review_required_without_result_files_is_a_mismatch(self):
        row = stall.diagnose([task(status='REVIEW_REQUIRED', workforce={'status': 'REVIEW_REQUIRED'})],
                             [], now=self.now())['tasks'][0]
        self.assertEqual(row['cause'], 'board_engine_mismatch')
        self.assertTrue(row['stalled'])

    def test_pending_approval_does_not_block_other_tasks(self):
        approvals = [{'task': '1', 'used': 0, 'reserved': 0, 'expires': self.now() + 60}]
        rows = stall.diagnose([task(status='APPROVAL_REQUIRED')],
                              [event('approval_requested', self.now() - 30)],
                              approvals=approvals, now=self.now())
        self.assertEqual(rows['tasks'][0]['cause'], 'approval_wait')
        self.assertEqual(rows['approval_wait'], 1)
        self.assertFalse(rows['tasks'][0]['stalled'])

    def test_expired_lease_without_a_heartbeat_needs_recovery(self):
        runs = [{'task': '1', 'status': 'RUNNING', 'started': self.now() - 900,
                 'heartbeat': 0, 'lease_until': self.now() - 300}]
        row = stall.diagnose([task(status='RUNNING')], [], runs=runs, now=self.now())['tasks'][0]
        self.assertEqual(row['cause'], 'restart_recovery_missing')
        self.assertTrue(row['recoverable'])

    def test_blocked_task_keeps_its_recorded_reason(self):
        row = stall.diagnose([task(status='BLOCKED')],
                             [event('workforce_run_blocked', self.now() - 60,
                                    reason='승인 필요')], now=self.now())['tasks'][0]
        self.assertEqual(row['cause'], 'blocked')
        self.assertEqual(row['reason'], '승인 필요')
        self.assertTrue(row['recoverable'])

    def test_diagnosis_db_reads_only_stored_records(self):
        import sqlite3
        db = sqlite3.connect(':memory:')
        db.executescript("""
            CREATE TABLE tasks (data TEXT);
            CREATE TABLE events (seq INTEGER PRIMARY KEY, at REAL, task TEXT, kind TEXT, data TEXT);
            CREATE TABLE approvals (task TEXT, used INTEGER, reserved INTEGER, expires REAL);
            CREATE TABLE workforce_runs (task TEXT, status TEXT, started REAL,
                                         heartbeat REAL, lease_until REAL, owner TEXT);
        """)
        db.execute('INSERT INTO tasks VALUES (?)',
                   ('{"id": 1, "title": "업무", "status": "PLANNED"}',))
        db.execute('INSERT INTO events (at, task, kind, data) VALUES (?,?,?,?)',
                   (self.now() - 600, '1', 'task_created', '{}'))
        rows = stall.diagnose_db(db, now=self.now())
        self.assertEqual(rows['schema'], 1)
        self.assertEqual(rows['tasks'][0]['cause'], 'queue_stalled')
        self.assertIn('no_activity', rows['note'])


if __name__ == '__main__':
    unittest.main()
