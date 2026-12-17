"""납품 파일, 엔진, 보드 및 참조 보고서의 바이트 계약."""
import hashlib
import http.client
import threading
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import pytest

from nexus import board_engine, investing, office_ops, task_board, workforce
from nexus.coordinator import Coordinator
from nexus.state import Blocked, digest
try:
    import test_coordinator as coord
    import test_investing as market
except ImportError:
    from tests import test_coordinator as coord, test_investing as market


def snapshot(root):
    file = root / 'x.md'
    file.write_bytes(b'a\r\nb\r\n')
    files = {'x.md': hashlib.sha256(file.read_bytes()).hexdigest()}
    return dict(result_files=files, result_hash=digest(files),
                workforce={'steps':[{'status':'COMPLETED'}]})


def handler(root, task):
    h = Mock()
    h.server.workspace = root
    h.server.state_dir = root
    h.server.board.execution.return_value = dict(files=list(task['result_files']),
        hashes=task['result_files'], result_hash=task['result_hash'])
    return h


class TestInvestment(unittest.TestCase):
    setUp = coord.CoordinatorTests.setUp

    def test_offline_t6_review_and_board_bytes(self):
        original = investing.run_investment_workflow
        def run(store, **kwargs):
            return original(store, **kwargs, rows=market._series(300), provenance=market.PROVENANCE)
        with patch.object(investing, 'run_investment_workflow', side_effect=run):
            task = workforce.run(self.coord, 'SPY ETF의 변동성과 최대 낙폭을 알려줘', kind='investment')['task']
        assert task['status'] == 'REVIEW_REQUIRED', task.get('next_action')
        progress = board_engine.Bridge._progress(SimpleNamespace(config={}), task)
        root = Path(self.broker.root)
        files = {p: hashlib.sha256((root/p).read_bytes()).hexdigest() for p in progress['files']}
        assert len(files) == 3 and files == task['result_files'] == progress['hashes']
        assert digest(files) == progress['result_hash']
        assert set(task['result_roles'].values()) == {'report-json','report-md','series'}
        self.coord._workforce_checks(task, self.broker)
        self.coord._workforce_evidence(task, list(files))
        h = handler(root, task)
        task_board._Handler._files(h, 1)
        assert {r['path']:r['sha256'] for r in h._json.call_args.args[1]['files']} == files

        db = Path(self.tmp.name) / 'board.db'
        server = task_board.make_server(db, 0, state_dir=self.store.root, workspace=root)
        self.addCleanup(server.board.close)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        board, _, _ = server.board.register(dict(title='모의 검증', detail='', team='invest',
            status='대기', priority='보통', depends_on=[], inputs=[], estimate_minutes=None, project=None))
        with server.board.lock, server.board.db:
            server.board.db.execute(
                'UPDATE execution SET files=?,hashes=?,result_hash=?,engine_status=?,nexus_id=? WHERE task=?',
                (json.dumps(progress['files']),json.dumps(progress['hashes']),progress['result_hash'],
                 task['status'],task['id'],board['id']))
        def get(name):
            connection = http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=5)
            try:
                connection.request('GET',f"/api/tasks/{board['id']}/files/{name}")
                response = connection.getresponse()
                return response.status, response.getheader('X-Content-SHA256'), response.read()
            finally:
                connection.close()
        for name, expected in files.items():
            status, header, data = get(name)
            assert status == 200 and header == expected == hashlib.sha256(data).hexdigest()
        with patch.dict('os.environ', {'NEXUS_BOARD_DB':str(db)}):
            outcome = office_ops.run_report(self.store, task_id='summary',
                request=f"참조 업무: {board['id']}", workspace_root=root)
            assert outcome['report']['verified'] == 3
        (root/name).write_bytes(b'changed')
        assert get(name)[0] == 409


@pytest.mark.parametrize('kind', ['wrong','revision','changed','missing','absent'])
def test_corruption_stops_accept_and_download(tmp_path, kind):
    task = snapshot(tmp_path)
    file = tmp_path / 'x.md'
    if kind == 'wrong':
        task['result_files']['x.md'] = 'report-md'
    if kind == 'absent':
        task['result_files']['x.md'] = None
    if kind == 'revision':
        task['result_hash'] = '0' * 64
    if kind == 'changed':
        file.write_bytes(b'a\nb\n')
    if kind == 'missing':
        file.unlink()
    with pytest.raises(Blocked):
        Coordinator._workforce_checks(None, task, SimpleNamespace(path=tmp_path.joinpath))
    h = handler(tmp_path, task)
    try:
        task_board._Handler._files(h, 1, 'x.md')
    except KeyError:
        assert kind == 'missing'
    else:
        assert h._json.call_args.args[0] == 409
    h._send.assert_not_called()


def reference(task):
    return dict(id=3,title='시세',team='invest',status='검토중',nexus_id='abc',
                files=json.dumps(list(task['result_files'])), hashes=json.dumps(task['result_files']),
                result_hash=task['result_hash'],engine_status='REVIEW_REQUIRED')


@pytest.mark.parametrize('key,value', [('hashes','{}'), ('hashes','{"x.md":"report-md"}'),
                                       ('result_hash','f'*64),('files','[]')])
def test_unverified_source_blocked(tmp_path, key, value):
    row = reference(snapshot(tmp_path))
    row[key] = value
    with patch.object(office_ops,'_board_rows',return_value=[row]), pytest.raises(Blocked):
        office_ops.run_report(Mock(),task_id='r',request='참조 업무: 3',workspace_root=tmp_path)


def test_recheck_reference_at_final_review(tmp_path):
    row = reference(snapshot(tmp_path))
    broker = SimpleNamespace(path=tmp_path.joinpath,root=tmp_path)
    with patch.object(office_ops,'_board_rows',return_value=[row]):
        report = office_ops.run_report(Mock(),task_id='r',request='참조 업무: 3',workspace_root=tmp_path)
        task = dict(workforce={'steps':[{'status':'COMPLETED'}]},report=report['meta'],
                    original_goal='참조 업무: 3',result_files=report['files'],result_hash=digest(report['files']))
        Coordinator._workforce_checks(None, task, broker)
        (tmp_path/'x.md').write_bytes(b'changed')
        with pytest.raises(Blocked):
            Coordinator._workforce_checks(None, task, broker)

def test_report_rejects_replaced_revision_even_when_bytes_are_valid(tmp_path):
    row = reference(snapshot(tmp_path))
    broker = SimpleNamespace(path=tmp_path.joinpath,root=tmp_path)
    with patch.object(office_ops,'_board_rows',return_value=[row]):
        report = office_ops.run_report(Mock(),task_id='r',request='참조 업무: 3',workspace_root=tmp_path)
        task = dict(workforce={'steps':[{'status':'COMPLETED'}]},report=report['meta'],
                    original_goal='참조 업무: 3',result_files=report['files'],result_hash=digest(report['files']))
        row['nexus_id'] = 'other'
        with pytest.raises(Blocked):
            Coordinator._workforce_checks(None, task, broker)


def test_engine_board_disagreement(tmp_path):
    task = snapshot(tmp_path)
    h = handler(tmp_path, task)
    with patch.object(board_engine, 'read_task', return_value=dict(task, result_hash='a'*64)):
        task_board._Handler._files(h,1,'x.md')
    assert h._json.call_args.args[0] == 409
    h._send.assert_not_called()


def test_missing_revision_during_review(tmp_path):
    task = snapshot(tmp_path)
    task.pop('result_hash')
    task['status'] = 'REVIEW_REQUIRED'
    with pytest.raises(Blocked):
        Coordinator._workforce_checks(None, task, SimpleNamespace(path=tmp_path.joinpath))


def test_missing_linked_engine_blocks_references_and_download(tmp_path):
    task = snapshot(tmp_path)
    row = reference(task)
    with pytest.raises(Blocked):
        office_ops._reference_manifest(row, SimpleNamespace(root=tmp_path), final=True)
    h = handler(tmp_path, task)
    h.server.board.execution.return_value.update(nexus_id='lost', engine_status='REVIEW_REQUIRED')
    task_board._Handler._files(h, 1, 'x.md')
    assert h._json.call_args.args[0] == 409
    h._send.assert_not_called()
