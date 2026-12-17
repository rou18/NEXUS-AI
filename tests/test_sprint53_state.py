import pytest

from nexus.office_data import _stage


@pytest.mark.parametrize('status,workforce,expected', [
    ('REVIEW_REQUIRED', 'COMPLETED', '검수'),
    ('AWAITING_APPROVAL', 'PENDING', '검수'),
    ('PLAN_APPROVAL_REQUIRED', None, '검수'),
    ('APPROVAL_REQUIRED', 'RUNNING', '검수'),
    ('STOPPED', 'RUNNING', '차단'),
    ('CANCELLED', 'COMPLETED', '차단'),
    ('FAILED', 'RUNNING', '차단'),
    ('BLOCKED', 'FAILED', '차단'),
    ('COMPLETED', 'REVIEW_REQUIRED', '완료'),
    ('RUNNING', 'RUNNING', '진행'),
    ('수정중', 'PENDING', '검수'),
])
def test_stage_uses_outer_review_state(status, workforce, expected):
    assert _stage(dict(status=status, workforce={'status': workforce}), {}) == expected
