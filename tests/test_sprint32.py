"""SPRINT 32: numeric-claim precision, independent review, cross-task report."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus import board_engine, content_qa, office_ops, shorts
from nexus.state import Blocked


SOURCES = [{'citation': 1, 'url': 'https://example.com/a',
            'published_at': '2026-11-20'},
           {'citation': 2, 'url': 'https://example.com/b',
            'published_at': '2026-11-22'}]
PAD = ('로컬 환경에서 실행되는 작은 도구이며 표준 라이브러리만 사용합니다. ' * 25)


def _blog(extra=''):
    return ('# 지출 관리 앱\n\n'
            '## 개요\nPython과 SQLite로 만든 지출 관리 앱입니다. [1]\n'
            '## 기능\n지출을 등록하고 조회할 수 있습니다. [2]\n'
            '## 구조\n월별 합계를 3개월 기준으로 계산합니다. [1]\n'
            '## 정리\n' + PAD + '\n' + extra)


class NumericClaimTest(unittest.TestCase):
    def _items(self, text, **facts):
        review = content_qa.review(
            text, kind='blog', request='지출 관리 앱', topic='지출 관리 앱',
            sources=SOURCES, facts=facts or None, min_chars=700)
        return {row['name']: row for row in review['checks']}

    def test_identifiers_versions_and_dates_are_not_numeric_claims(self):
        text = _blog('sqlite3 모듈, h264/aac 스트림, MCP 1.16.0, app.py, '
                     '2026-11-20 배포, sha256 해시를 확인했습니다.')
        items = self._items(text)
        self.assertTrue(items['claims_cited']['ok'], items['claims_cited']['detail'])

    def test_uncited_real_quantity_is_rejected(self):
        text = _blog('전체 사용자의 87%가 만족했습니다.')
        items = self._items(text)
        self.assertFalse(items['claims_cited']['ok'])
        self.assertIn('87%', items['claims_cited']['detail'])

    def test_cited_quantity_passes_and_allowed_measurement_passes(self):
        cited = self._items(_blog('응답 시간은 12초입니다. [2]'))
        self.assertTrue(cited['claims_cited']['ok'])
        allowed = self._items(_blog('화면은 44초 분량입니다.'),
                              numbers=[44])
        self.assertTrue(allowed['claims_cited']['ok'])

    def test_wrong_stack_and_unsupported_feature_are_rejected(self):
        wrong = self._items(_blog('React로 만들었습니다. [1]'),
                           forbidden_terms=['React', 'Flask'])
        self.assertFalse(wrong['forbidden:React']['ok'])
        feature = self._items(_blog('클라우드 동기화 기능을 지원합니다.'),
                              feature_terms=['지출', '등록', '조회', '합계'])
        self.assertFalse(feature['feature_claims']['ok'])

    def test_unknown_link_is_rejected(self):
        items = self._items(_blog('자세한 내용은 https://fake.example.net/x 입니다.'))
        self.assertFalse(items['links_verified']['ok'])

    def test_dates_must_match_a_source(self):
        items = self._items(_blog('2026-11-25에 공개했습니다.'))
        self.assertFalse(items['dates_sourced']['ok'])


class FakeStore:
    def __init__(self):
        self.events = []
        self.db = self

    def event(self, task, kind, data=None):
        self.events.append((task, kind, data or {}))

    def check_stop(self):
        return None

    def execute(self, *_args, **_kwargs):
        return self

    def fetchone(self):
        return ('COMPLETED',)


class RoutingTest(unittest.TestCase):
    def test_explicit_kind_markers(self):
        cases = {'업무 종류: 독립 QA': 'review',
                 '업무 종류: 종합 보고서': 'report',
                 '업무 종류: 쇼츠': 'shorts',
                 '업무 종류: 로컬 앱': 'local_app'}
        for marker, kind in cases.items():
            task = {'team': 'dev', 'title': '업무', 'detail': marker}
            self.assertEqual(board_engine.team_kind(task), kind)

    def test_kind_marker_wins_over_the_team_column(self):
        task = {'team': 'youtube', 'title': '세로 영상',
                'detail': '업무 종류: 쇼츠\n사용 권한: 자체 제작'}
        self.assertEqual(board_engine.team_kind(task), 'shorts')
        self.assertIn('사용 권한: 자체 제작', board_engine.route_text(task))


class ReviewTest(unittest.TestCase):
    def _app(self, root, extra=''):
        app = Path(root) / 'app'
        app.mkdir()
        (app / 'app.py').write_text('def add(a, b):\n    return a + b\n' + extra,
                                    encoding='utf-8')
        (app / 'test_app.py').write_text(
            'import unittest\n\nclass T(unittest.TestCase):\n'
            '    def test_add(self):\n        self.assertEqual(1 + 1, 2)\n',
            encoding='utf-8')
        (app / 'README.md').write_text('# 앱\n\n실행 방법\n', encoding='utf-8')
        return app

    def test_review_runs_tests_in_container_and_pins_files(self):
        with tempfile.TemporaryDirectory() as temp:
            self._app(temp)
            store = FakeStore()
            with patch.object(office_ops.devtools, '_container',
                              return_value={'exit_code': 0,
                                            'stdout': 'Ran 1 test in 0.01s\n\nOK\n',
                                            'stderr': ''}) as run:
                outcome = office_ops.run_review(
                    store, task_id='t1', request='검수 대상: app',
                    workspace_root=temp)
            self.assertTrue(outcome['report']['passed'])
            self.assertEqual(outcome['report']['container']['tests_run'], 1)
            self.assertTrue(run.called)
            self.assertIn('qa/t1/independent-review.json', outcome['files'])
            self.assertIn('app/app.py', outcome['files'])

    def test_placeholder_and_missing_tests_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp) / 'app'
            app.mkdir()
            (app / 'app.py').write_text('# TODO: 구현\n', encoding='utf-8')
            with patch.object(office_ops.devtools, '_container',
                              return_value={'exit_code': 0, 'stdout': 'OK',
                                            'stderr': ''}):
                with self.assertRaises(Blocked):
                    office_ops.run_review(
                        FakeStore(), task_id='t2', request='검수 대상: app',
                        workspace_root=temp)

    def test_review_refuses_a_path_outside_the_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(Blocked):
                office_ops.run_review(FakeStore(), task_id='t3',
                                      request='검수 대상: ../outside',
                                      workspace_root=temp)


class FailureModeTest(unittest.TestCase):
    def test_local_model_timeout_is_an_infrastructure_block(self):
        from nexus import local_ai
        from nexus.state import InfrastructureError
        with patch.object(local_ai, 'request',
                          side_effect=InfrastructureError('로컬 응답 제한 300초 초과')):
            with self.assertRaises(InfrastructureError):
                local_ai.chat_text(FakeStore(), task_id='t', model=local_ai.MODEL,
                                   system='s', user='u')

    def test_unavailable_container_blocks_the_review_instead_of_passing(self):
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp) / 'app'
            app.mkdir()
            (app / 'app.py').write_text('x = 1\n', encoding='utf-8')
            (app / 'test_app.py').write_text('import unittest\n', encoding='utf-8')
            (app / 'README.md').write_text('# 앱\n', encoding='utf-8')
            with patch.object(office_ops.devtools, '_container',
                              side_effect=Blocked('Docker 엔진 없음')):
                with self.assertRaises(Blocked):
                    office_ops.run_review(FakeStore(), task_id='t4',
                                          request='검수 대상: app',
                                          workspace_root=temp)

    def test_refuses_an_unnamed_app_kind_instead_of_building_another_app(self):
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(Blocked) as caught:
                office_ops.run_local_app(
                    FakeStore(), task_id='t6',
                    request='할 일을 추가·완료·삭제하는 웹앱을 만들어줘',
                    workspace_root=temp)
            self.assertIn('앱 종류가 지정되지 않았습니다', str(caught.exception))
            self.assertFalse((Path(temp) / 'projects').exists())

    def test_refuses_to_reuse_an_already_delivered_project(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'projects/s32-x').mkdir(parents=True)
            (root / 'projects/s32-x/analyzer.py').write_text('x', encoding='utf-8')
            artifacts = Path(temp) / 'state' / 'artifacts'
            artifacts.mkdir(parents=True)
            (artifacts / 's32-x-report.json').write_text(
                json.dumps({'status': 'DELIVERED'}), encoding='utf-8')
            store = FakeStore()
            store.root = Path(temp) / 'state'
            with self.assertRaises(Blocked):
                office_ops.run_local_app(
                    store, task_id='t5',
                    request='업무 종류: 로컬 앱\n프로젝트 이름: s32-x',
                    workspace_root=temp)


class ReportTest(unittest.TestCase):
    def _board(self, root):
        board = Path(root) / 'board.db'
        db = sqlite3.connect(board)
        db.executescript('''
            CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, detail TEXT,
                team TEXT, status TEXT, priority TEXT, created_at REAL, updated_at REAL);
            CREATE TABLE execution (task INTEGER PRIMARY KEY, nexus_id TEXT,
                state TEXT, engine_status TEXT, files TEXT, hashes TEXT,
                result_hash TEXT, reviewed_at REAL);
        ''')
        deliverable = Path(root) / 'production' / 'e1' / 'blog.md'
        deliverable.parent.mkdir(parents=True)
        deliverable.write_text('본문', encoding='utf-8')
        hashes = {'production/e1/blog.md':
                  office_ops._sha(deliverable)}
        db.execute("INSERT INTO tasks VALUES (1,'블로그','','blog','검토중','보통',0,0)")
        db.execute('INSERT INTO execution VALUES (1,?,?,?,?,?,?,0)',
                   ('e1', 'reviewed', 'REVIEW_REQUIRED',
                    json.dumps(['production/e1/blog.md']),
                    json.dumps(hashes), 'abc'))
        db.commit()
        db.close()
        return board

    def test_report_recomputes_hashes_and_composes_facts(self):
        with tempfile.TemporaryDirectory() as temp:
            board = self._board(temp)
            with patch.dict('os.environ', {'NEXUS_BOARD_DB': str(board)}):
                outcome = office_ops.run_report(
                    FakeStore(), task_id='r1', request='참조 업무: 1',
                    workspace_root=temp)
            report = Path(temp) / 'reports/r1/report.md'
            text = report.read_text(encoding='utf-8')
            self.assertIn('일치 1', text)
            self.assertEqual(outcome['report']['verified'], 1)
            self.assertTrue(outcome['report']['passed'])

    def test_report_blocks_when_a_referenced_file_is_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            board = self._board(temp)
            (Path(temp) / 'production/e1/blog.md').unlink()
            with patch.dict('os.environ', {'NEXUS_BOARD_DB': str(board)}):
                with self.assertRaises(Blocked):
                    office_ops.run_report(FakeStore(), task_id='r2',
                                          request='참조 업무: 1',
                                          workspace_root=temp)

    def test_report_requires_reference_ids(self):
        with self.assertRaises(Blocked):
            office_ops.run_report(FakeStore(), task_id='r3', request='보고서',
                                  workspace_root='.')


class ShortsTest(unittest.TestCase):
    def test_windows_are_bounded_and_cue_aligned(self):
        cues = [{'start': index * 5.0, 'end': index * 5.0 + 4.5,
                 'text': f'문장 {index}'} for index in range(12)]
        windows = shorts._windows(cues)
        self.assertTrue(windows)
        self.assertTrue(all(20 <= row['end'] - row['start'] <= 40 for row in windows))

    def test_rights_marker_is_required(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / 'video.mp4').write_bytes(b'x')
            path, rights = shorts._source(
                '원본 영상: video.mp4\n사용 권한: 자체 제작', temp)
            self.assertEqual(rights, '자체 제작')
            self.assertTrue(path.is_file())
            with self.assertRaises(Blocked):
                shorts._source('원본 영상: video.mp4', temp)


if __name__ == '__main__':
    unittest.main()
