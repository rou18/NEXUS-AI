import concurrent.futures
import tempfile
import threading
import unittest
from pathlib import Path
from nexus.task_board import Board


class BoardAtomicTests(unittest.TestCase):
    def test_two_connections_register_one_task(self):
        with tempfile.TemporaryDirectory() as temp:
            boards = [Board(Path(temp) / 'board.db') for _ in range(2)]
            barrier = threading.Barrier(2)
            class Connection:
                def __init__(self, db): self.db = db
                def __getattr__(self, name): return getattr(self.db, name)
                def __enter__(self): self.db.__enter__(); return self
                def __exit__(self, *args): return self.db.__exit__(*args)
                def execute(self, sql, *args):
                    result = self.db.execute(sql, *args)
                    if sql.startswith('SELECT * FROM requests') and not self.db.in_transaction:
                        barrier.wait(timeout=3)
                    return result
            for board in boards:
                board.db = Connection(board.db)
            fields = {'title': '동일 요청', 'detail': '', 'team': 'dev', 'status': '대기', 'priority': '보통'}
            try:
                with concurrent.futures.ThreadPoolExecutor(2) as pool:
                    results = list(pool.map(lambda b: b.register(fields, 'same-key', 'same-body'), boards))
                self.assertEqual(results[0][0]['id'], results[1][0]['id'])
                self.assertEqual(boards[0].db.execute('SELECT count(*) FROM tasks').fetchone()[0], 1)
                self.assertEqual(boards[0].db.execute('SELECT count(*) FROM execution_outbox').fetchone()[0], 1)
            finally:
                for board in boards: board.close()
