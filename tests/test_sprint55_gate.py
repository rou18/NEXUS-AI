from contextlib import closing
from pathlib import Path
import tempfile

OUTSIDE = tempfile.gettempdir()
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from nexus import board_engine, delivery, staffing, task_board, workforce
from nexus.state import Blocked, Store


@pytest.fixture
def outside():
    with tempfile.TemporaryDirectory(dir=OUTSIDE) as folder:
        yield Path(folder)


def test_closed_runtime(outside):
    tmp_path = outside
    with closing(Store(tmp_path/'state')) as store:
        coord = SimpleNamespace(store=store, broker=SimpleNamespace(root=tmp_path))
        with pytest.raises(Blocked, match='DISABLED'):
            staffing.plan(store, team_id='T2', need='code')
        with pytest.raises(Blocked, match='DISABLED'):
            workforce.select_agent(store, 'T2', 'code')
        with pytest.raises(Blocked, match='DISABLED'):
            workforce.run(coord, '로컬 앱을 만들어 주세요', kind='local_app')
        with patch.object(delivery, '_require_isolation', side_effect=AssertionError):
            with pytest.raises(Blocked, match='DISABLED'):
                delivery.develop(store, slug='off', kind='expense-app', request='지출 관리 앱',
                                 workspace=tmp_path, worker='T4-2')
        assert store.db.execute("SELECT count(*) FROM events WHERE kind='runtime_blocked'").fetchone()[0] >= 4


@pytest.mark.parametrize('team,detail', [('dev','기존 대기 업무'), ('head','업무 종류: 로컬 앱')])
def test_queue_cannot_start(outside, team, detail):
    tmp_path = outside
    with closing(task_board.Board(tmp_path/'board.db')) as board:
        task, _, _ = board.register(dict(title='대기열', team=team, status='대기',
                                         priority='보통', detail=detail))
        runner = Mock()
        bridge = board_engine.Bridge(board, tmp_path/'state', tmp_path/'work',
                                     dict(mode='local'), runner=runner)
        bridge.deliver(task['id'])
        assert board.get(task['id'])['status'] == '차단'
        assert 'DISABLED' in board.execution(task['id'])['error']
        assert not runner.mock_calls
        with closing(Store(tmp_path/'state')) as store:
            assert store.db.execute("SELECT 1 FROM events WHERE kind='runtime_blocked'").fetchone()


def test_explicit_verification_is_scoped(outside):
    with staffing.verification_directory() as root:
        assert staffing.execution_allowed('T2', root/'state', root/'work')
        assert not staffing.execution_allowed('T2', root/'state', outside)
        assert not staffing.execution_allowed('T2', outside, root/'work')
        with closing(Store(root/'state')) as store:
            assert workforce.select_agent(store, 'T2', 'code')
    assert not staffing.execution_allowed('T2', root/'state', root/'work')
    assert not staffing.execution_allowed('T2', outside, outside)
