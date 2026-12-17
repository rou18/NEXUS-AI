"""SPRINT 31: production planning, routing, QA defects and resume checkpoints."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus import board_engine, production, workforce
from nexus.state import Blocked


APP = '''import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/expenses/summary":
            return
        if self.path == "/expenses/search":
            return
        if self.path == "/expenses":
            return
'''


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


def _write(root, relative, data=b'x'):
    target = Path(root) / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    import hashlib
    return {'path': relative, 'sha256': hashlib.sha256(data).hexdigest()}


class InventoryTest(unittest.TestCase):
    def test_source_facts_and_forbidden_stacks(self):
        with tempfile.TemporaryDirectory() as temp:
            app = Path(temp) / 'app'
            app.mkdir()
            (app / 'app.py').write_text(APP, encoding='utf-8')
            (app / 'tests').mkdir()
            (app / 'tests' / 'test_app.py').write_text('', encoding='utf-8')
            facts = production.inventory_app(app)
        self.assertEqual(facts['stack'][:2], ['Python', 'SQLite'])
        self.assertIn('/expenses/summary', facts['routes'])
        self.assertIn('지출 등록·조회·수정·삭제', facts['features'])
        self.assertIn('Flask', facts['forbidden_terms'])
        self.assertNotIn('Flask', facts['stack'])

    def test_implementation_path_must_stay_inside_workspace(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'app').mkdir()
            self.assertEqual(
                production.implementation_root('구현 자료: app', root),
                (root / 'app').resolve())
            with self.assertRaises(Blocked):
                production.implementation_root('구현 자료: ../outside', root)
            with self.assertRaises(Blocked):
                production.implementation_root('구현 자료 없음', root)


class BlogGateTest(unittest.TestCase):
    sources = [{'citation': 1, 'url': 'https://example.com/1'},
               {'citation': 2, 'url': 'https://example.com/2'}]

    def _body(self):
        return ('## 개요\n' + 'Python과 SQLite로 만든 지출 관리 앱입니다. [1]\n'
                + '## 기능\n' + '지출을 등록하고 조회합니다. [2]\n'
                + '## 구조\n' + '표준 라이브러리만 사용합니다.\n'
                + '## 정리\n' + ('로컬에서 실행되는 도구입니다. ' * 80))

    def test_accepts_a_grounded_stack_accurate_draft(self):
        failures = production._blog_failures(
            self._body(), sources=self.sources,
            required=['Python', 'SQLite'], forbidden=['React', 'Flask'])
        self.assertEqual(failures, [])

    def test_rejects_missing_citations_and_wrong_stack(self):
        body = ('## 하나\nReact와 Flask로 만든 앱입니다.\n## 둘\n내용\n'
                '## 셋\n내용\n## 넷\n' + ('가' * 900))
        failures = production._blog_failures(
            body, sources=self.sources,
            required=['Python', 'SQLite'], forbidden=['React', 'Flask'])
        self.assertTrue(any('출처' in row for row in failures))
        self.assertTrue(any('누락' in row for row in failures))
        self.assertTrue(any('다른 기술' in row for row in failures))

    def test_korean_python_spelling_is_accepted(self):
        self.assertTrue(production._term_present('Python', '파이썬으로 작성'))
        self.assertFalse(production._term_present('SQLite', '파이썬으로 작성'))


class RoutingTest(unittest.TestCase):
    def test_board_marker_routes_to_production(self):
        task = {'team': 'youtube', 'title': '로컬 AI 지출 관리 앱 소개',
                'detail': '구현 자료: projects/app\n제작 흐름: 기획→조사→블로그→유튜브→QA'}
        self.assertEqual(board_engine.team_kind(task), 'production')
        text = board_engine.route_text(task)
        self.assertIn('로컬 AI 지출 관리 앱 소개', text)
        self.assertIn('구현 자료: projects/app', text)

    def test_both_teams_without_marker_keep_collaboration(self):
        task = {'team': 'blog', 'title': '블로그와 유튜브', 'detail': ''}
        self.assertEqual(board_engine.team_kind(task), 'collaboration')

    def test_production_steps_have_real_owners(self):
        steps = workforce._steps('production', '주제')
        self.assertEqual([row[0] for row in steps],
                         ['brief', 'research', 'blog', 'handoff', 'youtube', 'qa'])
        owners = {row[0]: row[1] for row in steps}
        self.assertEqual(owners['brief'], 'HQ-0')
        self.assertEqual(owners['qa'], 'T4-3')
        assignments = workforce._assignment('production')
        self.assertEqual({row['step'] for row in assignments},
                         {row[0] for row in steps})


class ProductionFlowTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / 'app').mkdir()
        (self.root / 'app' / 'app.py').write_text(APP, encoding='utf-8')
        self.store = FakeStore()
        self.spec = {
            'schema': 1, 'request': '앱 소개 콘텐츠',
            'topic': '로컬 AI 지출 관리 앱',
            'app': {'app_root': 'app', 'stack': ['Python', 'SQLite'],
                    'features': ['지출 등록'], 'routes': ['/expenses'],
                    'imports': ['sqlite3'], 'tests': [],
                    'required_terms': ['Python', 'SQLite'],
                    'forbidden_terms': ['React']},
        }
        self.calls = {'plan': 0, 'research': 0, 'blog': 0, 'video': 0}

    def tearDown(self):
        self.temp.cleanup()

    def _planning(self, *_args, **_kwargs):
        self.calls['plan'] += 1
        brief = production._write_text(self.root, 'production/brief.md', '# 기획\n')
        spec = dict(self.spec, brief_file=brief)
        spec_file = production._write_json(self.root, 'production/spec.json', spec)
        spec['spec_file'] = spec_file
        return {'spec': spec, 'spec_file': spec_file, 'brief_file': brief}

    def _sources(self):
        return [{'citation': 1, 'url': 'https://example.com/1',
                 'title': '자료', 'content': '내용'},
                {'citation': 2, 'url': 'https://example.com/2',
                 'title': '자료2', 'content': '내용2'}]

    def _research(self, *_args, **_kwargs):
        self.calls['research'] += 1
        return {'id': 'd1', 'keyword': '로컬 AI 지출 관리 앱',
                'sources': self._sources()}

    def _archive(self, *_args, **_kwargs):
        import hashlib
        sources = [dict(row, archive_sha256=hashlib.sha256(
            row['content'].encode()).hexdigest()) for row in self._sources()]
        dossier = {'status': 'RESEARCH_VERIFIED', 'origin': 'live_web',
                   'sources': sources}
        entry = _write(self.root, 'research/dossier-d1.json',
                       json.dumps(dossier).encode())
        return entry

    def _blog(self, *_args, **_kwargs):
        self.calls['blog'] += 1
        entry = _write(self.root, 'production/blog.md', b'# blog\n')
        return {'artifact': entry, 'manuscript': {'title': '제목'},
                'review': {'id': 'r1', 'passed': True, 'score_percent': 100.0},
                'sources': self._sources()}

    def _video(self, *_args, **_kwargs):
        self.calls['video'] += 1
        video = _write(self.root, 'video/a.mp4', b'v')
        subtitles = _write(self.root, 'video/a.srt', b's')
        thumbnail = _write(self.root, 'video/a.png', b'i')
        package = _write(self.root, 'publish/a.json', b'{}')
        package_md = _write(self.root, 'publish/a.md', b'm')
        result = {'video': dict(video, subtitles=subtitles),
                  'thumbnail': thumbnail, 'package': {
                      'json_path': package['path'], 'json_sha256': package['sha256'],
                      'markdown_path': package_md['path'],
                      'markdown_sha256': package_md['sha256']}}
        return {'video': dict(video, subtitles=subtitles),
                'files': {video['path']: video['sha256'],
                          subtitles['path']: subtitles['sha256'],
                          thumbnail['path']: thumbnail['sha256'],
                          package['path']: package['sha256'],
                          package_md['path']: package_md['sha256']},
                'script': {'citations': [1]},
                'dossier': {'keyword': '로컬 AI 지출 관리 앱',
                            'sources': self._sources()},
                'result': result}

    def _browser(self, *_args, **_kwargs):
        report = _write(self.root, 'qa/browser/report.json', b'{}')
        shot = _write(self.root, 'qa/browser/shot.png', b'p')
        return {'status': 'PASS', 'report': report['path'],
                'report_sha256': report['sha256'], 'screenshot': shot['path'],
                'screenshot_bytes': 1}

    def _qa(self, passed, owners):
        entry = _write(self.root, 'qa/production-qa.json',
                       json.dumps({'passed': passed}).encode())
        return {'passed': passed, 'owners': owners,
                'failed': [] if passed else ['blog_stack'],
                'items': [{'key': 'blog_stack', 'ok': passed, 'detail': 'defect',
                           'owner': owners[0] if owners else 'blog'}],
                'report': entry}

    def test_qa_blog_defect_is_returned_and_rewritten_once(self):
        reports = [self._qa(False, ['blog']), self._qa(True, [])]
        with patch.object(production, 'planning', side_effect=self._planning), \
                patch.object(production, 'research', side_effect=self._research), \
                patch.object(production.blog_live, '_store_dossier',
                             side_effect=self._archive), \
                patch.object(production, 'write_blog', side_effect=self._blog), \
                patch.object(production, 'create_handoff',
                             return_value={'id': 'h1'}), \
                patch.object(production, 'accept_handoff'), \
                patch.object(production, 'complete_handoff'), \
                patch.object(production, 'make_video', side_effect=self._video), \
                patch.object(production, 'browser_qa', side_effect=self._browser), \
                patch.object(production, 'independent_qa', side_effect=reports):
            outcome = production.run_production(
                self.store, task_id='t1', request='요청',
                topic='로컬 AI 지출 관리 앱', workspace_root=self.root)
        self.assertEqual(self.calls['blog'], 2)
        self.assertTrue(outcome['qa']['passed'])
        kinds = [kind for _task, kind, _data in self.store.events]
        self.assertIn('production_qa_rework_requested', kinds)

    def test_video_defect_blocks_without_rewriting_blog(self):
        with patch.object(production, 'planning', side_effect=self._planning), \
                patch.object(production, 'research', side_effect=self._research), \
                patch.object(production.blog_live, '_store_dossier',
                             side_effect=self._archive), \
                patch.object(production, 'write_blog', side_effect=self._blog), \
                patch.object(production, 'create_handoff',
                             return_value={'id': 'h1'}), \
                patch.object(production, 'accept_handoff'), \
                patch.object(production, 'complete_handoff'), \
                patch.object(production, 'make_video', side_effect=self._video), \
                patch.object(production, 'browser_qa', side_effect=self._browser), \
                patch.object(production, 'independent_qa',
                             return_value=self._qa(False, ['youtube'])):
            with self.assertRaises(Blocked):
                production.run_production(
                    self.store, task_id='t1', request='요청',
                    topic='로컬 AI 지출 관리 앱', workspace_root=self.root)
        self.assertEqual(self.calls['blog'], 1)

    def test_missing_video_forces_a_rerender_but_keeps_research_and_blog(self):
        with patch.object(production, 'planning', side_effect=self._planning), \
                patch.object(production, 'research', side_effect=self._research), \
                patch.object(production.blog_live, '_store_dossier',
                             side_effect=self._archive), \
                patch.object(production, 'write_blog', side_effect=self._blog), \
                patch.object(production, 'create_handoff',
                             return_value={'id': 'h1'}), \
                patch.object(production, 'accept_handoff'), \
                patch.object(production, 'complete_handoff'), \
                patch.object(production, 'make_video', side_effect=self._video), \
                patch.object(production, 'browser_qa', side_effect=self._browser), \
                patch.object(production, 'independent_qa',
                             return_value=self._qa(True, [])):
            production.run_production(
                self.store, task_id='t1', request='요청',
                topic='로컬 AI 지출 관리 앱', workspace_root=self.root)
            (self.root / 'video' / 'a.mp4').unlink()
            production.run_production(
                self.store, task_id='t1', request='요청',
                topic='로컬 AI 지출 관리 앱', workspace_root=self.root)
        self.assertEqual(self.calls['research'], 1)
        self.assertEqual(self.calls['blog'], 1)
        self.assertEqual(self.calls['video'], 2)

    def test_research_failure_blocks_before_writing(self):
        with patch.object(production, 'planning', side_effect=self._planning), \
                patch.object(production, 'research',
                             side_effect=Blocked('출처 수집 실패')), \
                patch.object(production, 'write_blog') as blog:
            with self.assertRaises(Blocked):
                production.run_production(
                    self.store, task_id='t1', request='요청',
                    topic='로컬 AI 지출 관리 앱', workspace_root=self.root)
        blog.assert_not_called()

    def test_restart_skips_hash_valid_steps(self):
        with patch.object(production, 'planning', side_effect=self._planning), \
                patch.object(production, 'research', side_effect=self._research), \
                patch.object(production.blog_live, '_store_dossier',
                             side_effect=self._archive), \
                patch.object(production, 'write_blog', side_effect=self._blog), \
                patch.object(production, 'create_handoff',
                             return_value={'id': 'h1'}), \
                patch.object(production, 'accept_handoff'), \
                patch.object(production, 'complete_handoff'), \
                patch.object(production, 'make_video', side_effect=self._video), \
                patch.object(production, 'browser_qa', side_effect=self._browser), \
                patch.object(production, 'independent_qa',
                             return_value=self._qa(True, [])):
            production.run_production(
                self.store, task_id='t1', request='요청',
                topic='로컬 AI 지출 관리 앱', workspace_root=self.root)
            production.run_production(
                self.store, task_id='t1', request='요청',
                topic='로컬 AI 지출 관리 앱', workspace_root=self.root)
        self.assertEqual(self.calls['plan'], 1)
        self.assertEqual(self.calls['research'], 1)
        self.assertEqual(self.calls['blog'], 1)
        self.assertEqual(self.calls['video'], 1)


if __name__ == '__main__':
    unittest.main()
