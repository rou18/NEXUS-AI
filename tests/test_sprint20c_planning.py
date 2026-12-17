import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from nexus.broker import Broker
from nexus.coordinator import Coordinator, validate_project, unrequested_auth_steps
from nexus.models import Router
from nexus.state import Blocked, Store
from tests.test_coordinator import Model, proposal


class MappingTests(unittest.TestCase):
    def test_saved_model_response_names_req05_and_rejects_extra_auth(self):
        plan = json.loads((Path(__file__).parent / 'fixtures' / 'sprint20_failed_plans.json').read_text(encoding='utf-8'))[-1]['plan']
        with self.assertRaisesRegex(Blocked, 'REQ-05'):
            validate_project(plan, self.broker, require_code=True)
        self.assertEqual(unrequested_auth_steps(plan, 'SQLite 업무 관리 웹 앱을 만들어줘'), ['s1'])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'state')
        self.addCleanup(self.store.close)
        self.broker = Broker(Path(self.temp.name) / 'work', self.store)

    def test_duplicate_refs_are_rejected(self):
        plan = proposal()
        plan['steps'][0]['requirement_ids'] = ['r1', 'r1']
        with self.assertRaises(Blocked):
            validate_project(plan, self.broker)

    def test_missing_error_names_exact_ids(self):
        plan = proposal()
        plan['requirements'].append({'id': 'r3', 'text': '세 번째 완료 기준'})
        with self.assertRaisesRegex(Blocked, 'r3'):
            validate_project(plan, self.broker)

    def test_repair_cannot_drop_criteria(self):
        plan = proposal()
        plan['requirements'].append({'id': 'r3', 'text': '세 번째 완료 기준'})
        router = Model()
        coord = Coordinator(self.store, self.broker, router)
        with patch.object(router, 'planner', side_effect=[plan, proposal()]):
            task = coord.run('프로젝트: 두 파일을 만들어줘', auto_plan=False)
        self.assertEqual(task['status'], 'BLOCKED')

    def test_structured_mapping_repairs_only_missing_references(self):
        plan = proposal()
        plan['requirements'].append({'id': 'r3', 'text': '둘째 파일 내용 확인'})
        router = Router(self.store, {'mode': 'local'}, allow_cloud=False)
        history = {'mapping_repair': {'plan': plan, 'missing': ['r3']}}
        with patch.object(router, 'call', return_value={'mappings': [{'step_id': 's2', 'requirement_ids': ['r3']}] } ):
            result = router.planner('두 파일 작성', {}, history, 'mapping')
        expected = copy.deepcopy(plan)
        expected['steps'][1]['requirement_ids'].append('r3')
        self.assertEqual(result, expected)
        validate_project(result, self.broker)

    def test_mapping_repair_rejects_invented_or_duplicate_ids(self):
        plan = proposal()
        plan['requirements'].append({'id': 'r3', 'text': '둘째 파일 내용 확인'})
        router = Router(self.store, {'mode': 'local'}, allow_cloud=False)
        for ids in (['unknown'], ['r3', 'r3'], ['r1'], []):
            with self.subTest(ids=ids), patch.object(router, 'call', return_value={'mappings': [{'step_id': 's2', 'requirement_ids': ids}]}):
                with self.assertRaises(Blocked):
                    router.planner('두 파일 작성', {}, {'mapping_repair': {'plan': plan, 'missing': ['r3']}}, 'mapping')
