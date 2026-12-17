from contextlib import closing
import tempfile
from pathlib import Path
from unittest.mock import patch

OUTSIDE = tempfile.gettempdir()
import pytest

from nexus import staffing
from nexus.state import Blocked, Store


@pytest.fixture
def outside():
    with tempfile.TemporaryDirectory(dir=OUTSIDE) as folder:
        yield Path(folder)


def test_test_only_teams_blocked_on_production_paths(outside):
    root = outside.resolve()
    with patch.object(staffing, '_PROJECT_ROOT', root):
        production_state = root / '.nexus'
        production_work = root / 'sandbox'
        isolated = root / '.nexus-temp' / 'sprint57'
        assert not staffing.execution_allowed('T3', production_state, production_work)
        assert not staffing.execution_allowed('T5', production_state)
        assert not staffing.execution_allowed('T3', production_state / 'state')
        assert staffing.execution_allowed('T3', isolated / 'state', isolated / 'workspace')
        assert staffing.execution_allowed('T3', isolated / 'state', root / 'sandbox' / 'sprint57')
        assert staffing.execution_allowed('T5', isolated / 'state')
        assert not staffing.execution_allowed('T3', isolated / 'state', root / 'sandbox')
        assert not staffing.execution_allowed('T3', production_state / 'state',
                                               root / 'sandbox' / 'sprint57')
        assert staffing.execution_allowed('T4', production_state, production_work)
        assert staffing.execution_allowed('T1', production_state, production_work)
        assert staffing.execution_allowed('T6', production_state, production_work)


def test_test_only_team_outside_project_is_isolated(outside):
    assert staffing.execution_allowed('T3', outside / 'state', outside / 'work')
    assert not staffing.execution_allowed('T3', None)
    assert not staffing.execution_allowed('T3', '')
    assert not staffing.execution_allowed('T2', outside / 'state', outside / 'work')


def test_disabled_and_test_only_raise_with_grade(tmp_path):
    state = tmp_path / 'state'
    with closing(Store(state)) as store:
        with patch.object(staffing, 'execution_allowed', return_value=False):
            with pytest.raises(Blocked, match='T2 DISABLED'):
                staffing.plan(store, team_id='T2', need='code')
            with pytest.raises(Blocked, match='T3 TEST_ONLY'):
                staffing.plan(store, team_id='T3', need='write')
            with pytest.raises(Blocked, match='T5 TEST_ONLY'):
                staffing.plan(store, team_id='T5', need='execute')
        kinds = [row[0] for row in store.db.execute(
            "SELECT kind FROM events WHERE kind='runtime_blocked'")]
        assert len(kinds) == 3


def test_explicit_verification_allows_test_only_and_disabled(tmp_path):
    with staffing.verification_directory() as root:
        with closing(Store(root / 'state')) as store:
            assert staffing.execution_allowed('T3', root / 'state', root / 'work')
            assert staffing.execution_allowed('T5', root / 'state', root / 'work')
            assert staffing.execution_allowed('T2', root / 'state', root / 'work')
            assert staffing.plan(store, team_id='T3', need='write')
            assert staffing.plan(store, team_id='T5', need='execute')
            assert staffing.plan(store, team_id='T2', need='code')
    outside_project = OUTSIDE  # temp roots stay isolated; T2 still needs an explicit root
    assert not staffing.execution_allowed('T2', root / 'state', root / 'work')
    assert staffing.execution_allowed('T3', root / 'state', root / 'work')
    assert not staffing.execution_allowed('T2', Path(outside_project) / 'state')


def test_graded_team_ids_are_registered():
    assert staffing.TEAM_GRADES == {'T2': 'DISABLED', 'T3': 'TEST_ONLY', 'T5': 'TEST_ONLY'}
