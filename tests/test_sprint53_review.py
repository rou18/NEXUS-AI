import json
from unittest.mock import Mock, patch

import pytest

from nexus import blog_live as blog, qa
from nexus.state import Blocked, InfrastructureError


@pytest.mark.parametrize("status,count", [(400, 1), (422, 1), (429, 2), (500, 2), (503, 2)])
def test_metadata(status, count):
    calls = []

    def fake(store, *, schema, **kwargs):
        if schema is blog.SECTION_SCHEMA:
            return dict(heading='섹션', body='근거 있는 문장[1]입니다. ' * 55)
        calls.append(schema)
        raise InfrastructureError('로컬 AI 서버 오류: 상태 ' + str(status))

    with patch.object(blog.local_ai, 'chat_json', side_effect=fake):
        try:
            blog._sectioned_draft(Mock(), task_id='t', model='m', topic='재택근무 생산성',
                                  source_text='근거', style_guide='', min_words=600, plan=4)
        except Blocked:
            if count > 1:
                raise
    assert len(calls) == count
    assert all(isinstance(fmt, dict) and fmt['type'] == 'object' for fmt in calls)


def review(note, reason):
    sha = '1' * 64
    ask = Mock(return_value=(json.dumps(dict(verdict='FAIL', reviewed_sha=sha,
                reasons=[dict(criterion='parts', reason=reason)])), {}))
    return qa.review_artifact([dict(name='parts', ok=True)], sha, dict(note=note), ask)


def test_contradiction_is_not_approval_or_rejection():
    result = review('## 잔여 위험\n운영 지연', "'잔여 위험', '관련 파일' 항목이 누락되었습니다.")
    assert result['status'] == 'UNVERIFIED'
    assert len(result['attempts']) == 2
    assert result['attempts'][0]['category'] == 'evidence_conflict'


@pytest.mark.parametrize("note,reason", [
    ('## 잔여 위험\n', "'잔여 위험' 절이 누락되었습니다."),
    ('```md\n## 잔여 위험\n내용\n```', "'잔여 위험' 항목이 없습니다."),
    ('## 잔여 위험\n지연', "'잔여 위험' 절의 검증 날짜가 누락되었습니다."),
])
def test_real_failure(note, reason):
    result = review(note, reason)
    assert result['status'] == 'FAIL'
    assert len(result['attempts']) == 1
