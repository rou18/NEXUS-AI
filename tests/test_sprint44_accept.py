"""SPRINT 44 P0-01: a bounded delivery failure must keep its real cause.

SPRINT 43 stopped with one open defect: when a repair loop gave up, the raised
``Blocked`` text was cut to the first 300 characters. The failing check names
sit at the END of that text, so the human saw the contract list but never the
line that actually failed. These tests pin both halves of the reason.
"""
import contextlib
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from nexus import ai_dev, delivery
from nexus.state import Store, Blocked

LONG_TEXT = 'x' * 700


def _long_failure():
    build = {'passed': False, 'step': 'unit-tests', 'sha256': 'a',
             'output': 'HEAD-MARKER\n' + LONG_TEXT}
    acceptance = {'passed': False, 'checks': [], 'reason': 'build failed'}
    return build, acceptance


def test_clip_reason_keeps_head_and_tail():
    text = 'HEAD\n' + LONG_TEXT + '\nTAIL'
    clipped = delivery.clip_reason(text, 200)
    assert clipped.startswith('HEAD')
    assert clipped.endswith('TAIL')
    assert len(clipped) <= 220


def test_clip_reason_leaves_short_text_alone():
    assert delivery.clip_reason('short cause') == 'short cause'


def test_a_bounded_failure_keeps_the_end_of_the_reason():
    from tests.test_delivery import ANALYSIS

    build, acceptance = _long_failure()
    with tempfile.TemporaryDirectory() as temp, \
            contextlib.closing(Store(Path(temp) / 'state')) as store:
        workspace = Path(temp) / 'work'
        workspace.mkdir()
        with patch.object(delivery, '_require_isolation'), \
                patch.object(ai_dev, 'analyze_requirements', return_value=ANALYSIS), \
                patch.object(ai_dev, 'generate_code',
                             return_value={'analyzer.py': 'import csv\n'}), \
                patch.object(ai_dev, 'write_files'), \
                patch.object(delivery, '_build', return_value=build), \
                patch.object(delivery, '_acceptance', return_value=acceptance):
            with pytest.raises(Blocked) as caught:
                delivery.develop(store, slug='keep-tail', kind='cli-app',
                                 request='Build the folder analyzer',
                                 workspace=str(workspace), max_attempts=1)
        report = json.loads(
            (store.root / 'artifacts' / 'keep-tail-report.json').read_text(
                encoding='utf-8'))
    reason = report['reason']
    text = str(caught.value)
    assert len(reason) > 500
    assert reason[:100] in text
    assert reason[-150:] in text
    assert len(text) <= 1200
