"""성공 근거 누락 및 동일 업무 실패 중복 회귀."""
import pytest

from nexus import blog_growth, growth
from nexus.state import Store

SKILL = {'version_id': 17, 'sha256': 'a' * 64}


@pytest.mark.parametrize('review', [
    {}, None, {'passed': 'false'}, {'passed': True, 'status': 'UNVERIFIED'},
    {'passed': True, 'verdict': 'INVALID_REVIEW'}, {'passed': True, 'task_id': 'other'},
    {'passed': True, 'sha256': 'b' * 64}, {'passed': True, 'needs_review': True},
])
def test_unverified_use_is_never_success(monkeypatch, review):
    monkeypatch.setattr(growth, 'record_use', lambda *a, **kw: pytest.fail('검증되지 않은 기록'))
    result = blog_growth.record_applied(None, skill=SKILL, task_id='t1',
                                        manuscript={'sha256': 'c' * 64}, review=review)
    assert result['recorded'] is False


def test_repeated_task_does_not_trigger_rollback(tmp_path):
    store = Store(tmp_path)
    try:
        growth.ensure_schema(store)
        for expected in (True, False):
            r = blog_growth.record_failure(store, skill=SKILL, task_id='t1', error='동일 반려')
            assert r['recorded'] is expected and not r['restored']
        assert store.db.execute('SELECT count(*) FROM growth_usage').fetchone()[0] == 1
    finally:
        store.close()
