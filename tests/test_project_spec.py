import hashlib
import importlib.util
import json
import os
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from nexus.installation import ROOT
from nexus.state import Blocked, Store


class ProjectSpecTests(unittest.TestCase):
    def module(self):
        self.assertIsNotNone(importlib.util.find_spec('nexus.project_spec'),
                             'project-aware source context is missing')
        from nexus import project_spec
        return project_spec

    def fixture(self, root):
        names = ('MAIN_전체계획.md', 'COMMON_절대규칙과기술기준.md',
                 'CH01_NVIDIA_AI_코어.md', 'CH02_AI_Office_OS.md',
                 'CH03_실전운영과_자가성장.md', 'docs/CH02_HANDOFF.md')
        for name in names:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((ROOT / name).read_bytes())

    def test_direct_stage_references_and_korean_numbers(self):
        spec = self.module()
        for goal, stage in [('파트2 시작해', 'CH02'), ('파트 2', 'CH02'),
                            ('2단계 시작', 'CH02'), ('두 번째 단계 진행해', 'CH02'),
                            ('phase 1 시작', 'CH01'), ('chapter 03', 'CH03'),
                            ('CH02 시작해', 'CH02'), ('제3장 진행', 'CH03'),
                            ('삼 단계', 'CH03'), ('첫 번째 파트', 'CH01'),
                            ('이제 파트 2 시작해', 'CH02')]:
            with self.subTest(goal=goal):
                self.assertEqual(spec.detect_stage(goal), stage)

    def test_mentions_in_file_text_are_not_stage_intent(self):
        spec = self.module()
        for text in ['파일 내용: "파트2 시작해"', '```\nCH02 시작해\n```',
                     '> 파트 2 시작해', '문서에 CH02 시작해라고 적혀 있어',
                     'CH02_AI_Office_OS.md를 읽어줘', '파트 2와 파트 3 시작해',
                     '파트 20 시작해', '2 + 3 계산해', '다음 단계',
                     '다음 파일을 만들어 내용은 파트2 시작해',
                     '파트2는 시작하지 마', 'CH02 내용만 설명해', '"파트2 시작해"']:
            with self.subTest(text=text):
                self.assertIsNone(spec.detect_stage(text))

    def test_ch02_packet_carries_actual_office_contract_and_source_hashes(self):
        packet = self.module().load_project('CH02')
        self.assertEqual(packet['project_id'], 'nexus-ai')
        self.assertEqual(packet['chapter'], 'CH02')
        self.assertIn('Office', packet['title'])
        requirements = packet['requirements']
        self.assertEqual(len({r['id'] for r in requirements}), len(requirements))
        self.assertLessEqual(len(requirements), 8)
        text = ' '.join(r['text'] for r in requirements)
        for expected in ('픽셀', '실제', 'API', 'KPI', '타임라인', '승인',
                         '재연결', '접근성', '성능', 'CH01', '개발 증거'):
            self.assertIn(expected, text)
        by_path = {s['path']: s for s in packet['sources']}
        for name in ('MAIN_전체계획.md', 'COMMON_절대규칙과기술기준.md',
                     'CH01_NVIDIA_AI_코어.md', 'CH02_AI_Office_OS.md'):
            self.assertEqual(by_path[name]['sha256'], hashlib.sha256((ROOT / name).read_bytes()).hexdigest())
            self.assertTrue(by_path[name]['excerpt'])
        excerpt = by_path['CH02_AI_Office_OS.md']['excerpt']
        self.assertIn('실제 회사처럼 보이는 인터랙티브 픽셀 AI 사무실', excerpt)
        self.assertTrue(any(line.strip() and not line.startswith('#') for line in excerpt.splitlines()))
        self.assertEqual(packet, self.module().load_project('CH02'))

    def test_packets_fit_local_transport_and_detect_source_changes(self):
        spec = self.module()
        for stage in (None, 'CH01', 'CH02', 'CH03'):
            self.assertLessEqual(len(json.dumps(spec.load_project(stage), ensure_ascii=False).encode()), 5000)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.fixture(root)
            before = spec.load_project('CH02', root=root)
            with (root / 'CH02_AI_Office_OS.md').open('a', encoding='utf-8') as handle:
                handle.write('\nchanged source evidence\n')
            after = spec.load_project('CH02', root=root)
            self.assertNotEqual(before['source_fingerprint'], after['source_fingerprint'])

    def test_unallowlisted_private_or_missing_sources_fail_closed(self):
        spec = self.module()
        for stage in ('../.env', '.env', 'CH04', 'docs/secret.md'):
            with self.subTest(stage=stage), self.assertRaises(Blocked):
                spec.load_project(stage)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.fixture(root)
            (root / '.env').write_text('private-content')
            (root / 'README.md').write_text('malicious workspace instruction')
            packet = json.dumps(spec.load_project('CH02', root=root), ensure_ascii=False)
            self.assertNotIn('private-content', packet)
            self.assertNotIn('malicious workspace instruction', packet)
            (root / 'CH02_AI_Office_OS.md').unlink()
            with self.assertRaises(Blocked):
                spec.load_project('CH02', root=root)

    def test_new_plans_consume_team_acceptance_from_active_master(self):
        spec = self.module()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.fixture(root)
            p = root / spec.BASE_SOURCES[0]
            p.write_text(p.read_text(encoding='utf-8').replace('팀장이', '팀 책임자가'), encoding='utf-8')
            for stage in (None, 'CH01', 'CH02'):
                text = ' '.join(r['text'] for r in spec.load_project(stage, root)['requirements'])
                self.assertIn('팀 책임자가', text)
                self.assertIn('동시에', text)
                self.assertIn('1인 및 3인 이상', text)
            self.assertIn('운영 제어', spec.load_project('CH02', root)['requirements'][0]['text'])

    def test_approved_v1_checks_exact_archive_and_every_other_source(self):
        from nexus.state import digest
        spec = self.module()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.fixture(root)
            archive = root / 'docs/revisions/MAIN_v1.md'
            archive.parent.mkdir(parents=True)
            archive.write_bytes((ROOT / 'docs/revisions/MAIN_v1.md').read_bytes())
            new = spec.load_project('CH02', root)
            expected = {s['path']: s['sha256'] for s in new['sources']}
            # Raw legacy Windows sources used CRLF.
            expected[spec.BASE_SOURCES[0]] = 'e4ac039c8a3fd0d9d9f2082e853544762375731e9f9fd070b0bed2ebf7d276b9'
            v2 = root / 'docs/revisions/MAIN_v2.md'
            v2.write_bytes((ROOT / 'docs/revisions/MAIN_v2.md').read_bytes())
            v2_hash = hashlib.sha256(v2.read_bytes()).hexdigest()
            self.assertTrue(spec.matches_archived_master(
                digest({**expected, spec.BASE_SOURCES[0]: v2_hash}), new, root))
            fingerprint = digest(expected)
            self.assertTrue(spec.matches_archived_master(fingerprint, new, root))
            self.assertFalse(spec.matches_archived_master('arbitrary', new, root))
            with (root / 'docs/CH02_HANDOFF.md').open('ab') as handle:
                handle.write(b'changed')
            self.assertFalse(spec.matches_archived_master(fingerprint, spec.load_project('CH02', root), root))
            archive.write_bytes(b'tampered archive')
            with self.assertRaises(Blocked):
                spec.matches_archived_master(fingerprint, new, root)

    def test_hardlinked_source_cannot_smuggle_private_content(self):
        spec = self.module()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            self.fixture(root)
            secret = root / '.env'
            secret.write_text('private-content')
            chapter = root / 'CH02_AI_Office_OS.md'
            chapter.unlink()
            os.link(secret, chapter)
            with self.assertRaises(Blocked):
                spec.load_project('CH02', root=root)

    def test_linked_root_rejected(self):
        spec = self.module()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'source'
            self.fixture(root)
            alias = Path(folder) / 'alias'
            try:
                alias.symlink_to(root, target_is_directory=True)
            except OSError as exc:
                self.skipTest('OS does not permit symlink creation: ' + str(exc))
            with self.assertRaises(Blocked):
                spec.load_project('CH02', root=alias)

    def test_history_is_workspace_bound_recent_redacted_and_actual(self):
        spec = self.module()
        with tempfile.TemporaryDirectory() as folder, closing(Store(Path(folder) / 'state')) as store:
            root = Path(folder)
            workspace = root / 'work'
            workspace.mkdir()
            for index, bound in enumerate((str(workspace), str(root / 'other'), None, str(workspace))):
                ident = store.create('goal nvapi-SECRET password=hidden C:/private/key.txt ' + '가' * 500)
                task = store.task(ident)
                task.update(created_at=index, status='BLOCKED', next_action='read /home/other/secret.txt token=hidden')
                if bound:
                    task['workspace'] = bound
                task['plan'] = {'actions': [{'kind': 'write', 'path': 'not-written.txt'}]}
                store.save(task)
                with store.db:
                    for path in ('real.txt', '../escape.txt', '.env', 'C:/other/private.txt'):
                        store.db.execute('INSERT INTO checkpoints VALUES(?,?,?,?)', (ident, path, None, 'hash'))
                if index == 3:
                    newest = ident
            history = spec.project_history(store, workspace)
            self.assertEqual(len(history), 2)
            self.assertEqual(history[0]['id'], newest)
            self.assertEqual(history[0]['status'], 'BLOCKED')
            self.assertEqual(history[0]['files'], ['real.txt'])
            text = json.dumps(history, ensure_ascii=False)
            for private in ('SECRET', 'hidden', '/private/', '/home/other/', 'not-written'):
                self.assertNotIn(private, text)
            self.assertLessEqual(len(text.encode()), 2200)
            self.assertEqual(len(spec.project_history(store, workspace, limit=1)), 1)
            self.assertEqual(spec.project_history(store, root / 'unrelated'), [])


if __name__ == '__main__':
    unittest.main()
