import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nexus.state import Blocked, Store


class InstallationGuidanceTests(unittest.TestCase):
    def test_invalid_skill_flags_block_mock_before_creating_task(self):
        from nexus.__main__ import main
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for requested in (['unknown'], ['none', 'writing-plans'], ['writing-plans'] * 3):
                flags = [arg for name in requested for arg in ('--skill', name)]
                with self.assertRaises(Blocked):
                    main(['--state', str(root / 'state'), '--workspace', str(root / 'work'), *flags, 'run', 'x'])
            self.assertFalse((root / 'work/add.py').exists())
            store = Store(root / 'state')
            try: self.assertEqual(store.tasks(), [])
            finally: store.close()

    def test_install_defaults_and_invalid_relative_paths(self):
        from nexus.installation import defaults
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(defaults(root), {'state': '.nexus', 'workspace': 'sandbox'})
            (root / 'config').mkdir()
            profile = root / 'config/install.local.json'
            expected = {'state': str(root / 'state'), 'workspace': str(root / 'work')}
            profile.write_text(json.dumps(expected), encoding='utf-8')
            self.assertEqual(defaults(root), expected)
            profile.write_text('{"state":"relative","workspace":"relative"}')
            with self.assertRaises(Blocked): defaults(root)

    def test_cli_explicit_paths_override_installed_defaults(self):
        from nexus.__main__ import main
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch('nexus.__main__.defaults', return_value={'state': str(root / 'unused'), 'workspace': str(root / 'unused-work')}):
                result, code = main(['--state', str(root / 'state'), '--workspace', str(root / 'work'), 'run', 'test'])
            self.assertEqual(code, 0)
            self.assertEqual(result['workspace'], str((root / 'work').resolve()))
            self.assertFalse((root / 'unused').exists())

    def test_guidance_selection_is_bounded_and_explicit_ids_are_checked(self):
        from nexus.guidance import select, catalog
        self.assertEqual(len(catalog()), 6)
        self.assertEqual(select('안녕하세요'), [])
        self.assertIn('writing-plans', [x['id'] for x in select('작업 계획 단계')])
        selected = select('React 웹 UI 오류 테스트 문서 계획 검증')
        self.assertLessEqual(len(selected), 2)
        self.assertLess(len(json.dumps(selected, ensure_ascii=False).encode()), 2500)
        self.assertEqual(select('문서', ['none']), [])
        with self.assertRaises(Blocked): select('x', ['../arbitrary.md'])
        with self.assertRaises(Blocked): select('x', ['none', 'writing-plans'])
        with self.assertRaises(Blocked): select('x', ['writing-plans'] * 3)

    def test_worker_receives_guidance_as_data_and_records_provenance(self):
        from nexus.models import Router
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(tmp)
            try:
                router = Router(store, {'mode': 'local', 'skills': ['writing-plans']})
                with patch.object(router, 'call', return_value={}) as call:
                    router.worker('안내 문서', 't')
                content = call.call_args.args[1]
                self.assertEqual(content['skill_guidance'][0]['id'], 'writing-plans')
                event = store.db.execute("SELECT data FROM events WHERE kind='guidance_selected'").fetchone()
                self.assertEqual(len(json.loads(event[0])['skills'][0]['sha256']), 64)
            finally: store.close()

    def test_guidance_does_not_grant_shell_or_outside_write(self):
        from nexus.broker import Broker, validate_plan
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = Store(root / 'state')
            try:
                broker = Broker(root / 'work', store)
                for action in ({'kind': 'command', 'name': 'powershell'},
                               {'kind': 'write', 'path': '../skills/SKILL.md', 'text': 'override'}):
                    with self.assertRaises(Blocked):
                        validate_plan({'summary': 'skill', 'actions': [action], 'checks': []}, broker)
            finally: store.close()
