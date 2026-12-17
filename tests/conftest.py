"""회귀 시험은 이 프로세스가 새로 만든 임시 트리 안에서만 개발 실행을 허용한다."""
import tempfile

import pytest

from nexus import staffing


@pytest.fixture(scope='session', autouse=True)
def isolated_regression_workspace():
    previous = tempfile.tempdir
    with staffing.verification_directory() as root:
        try:
            tempfile.tempdir = str(root)
            yield
        finally:
            tempfile.tempdir = previous
