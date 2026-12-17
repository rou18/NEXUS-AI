import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from nexus import board_delivery, delivery
from nexus.broker import Broker
from nexus.coordinator import Coordinator
from nexus.state import Store, Blocked
from tests.test_coordinator import Model
from tests.test_board_engine import FakeRunner, FIELDS
from nexus.board_engine import Bridge
from nexus.task_board import Board
from nexus.state import digest

REQUEST = 'SQLite 기반 업무 관리 웹 애플리케이션을 제작해줘. 업무 등록, 수정, 삭제, 검색, 우선순위 변경, 완료 처리 기능이 필요하다.'


class DeliveryBridgeTests(unittest.TestCase):
    def test_reviewed_zip_and_all_files_can_be_accepted_but_tampering_cannot(self):
        import hashlib
        temp = self.enterContext(tempfile.TemporaryDirectory())
        store = Store(Path(temp) / 'state')
        self.addCleanup(store.close)
        broker = Broker(Path(temp) / 'work', store)
        router = Model()
        coord = Coordinator(store, broker, router)
        ident = store.create(REQUEST)
        task = store.task(ident);task['delivery_kind']='web-app';store.save(task)
        plan = {'summary':'업무 앱', 'requirements':board_delivery.requirements('web-app'), 'steps':[{
            'id':'s1','title':'구현 검증','goal':REQUEST,'paths':['app.py','tests/test_app.py','README.md'],
            'checks':[{'kind':'python_syntax','path':'app.py'},{'kind':'python_test','path':'tests/test_app.py'},{'kind':'text_nonempty','path':'README.md'}],
            'requirement_ids':[r['id'] for r in board_delivery.requirements('web-app')]}]}
        with patch.object(router,'planner',return_value=plan):task=coord.run(REQUEST,ident=ident,force_project=True)
        coord.accept_plan(ident,task['plan_hash'])
        def deliver(store, **kwargs):
            target = Path(kwargs['workspace'])/'projects'/kwargs['slug']
            for name in ('app.py','tests/test_app.py','README.md'):
                path=target/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text('fixture-only',encoding='utf-8')
            files=delivery._hashes(target,['app.py','tests/test_app.py','README.md'])
            archive=store.root/'artifacts'/(kwargs['slug']+'.zip')
            artifact=delivery._package(target,archive,list(files))
            return {'status':'DELIVERED','kind':'web-app','files':files,'artifact':artifact,
                    'qa':{'approved':True},'qa_acceptance':{'sha256':digest({name:row['sha256'] for name,row in files.items()}),'checks':[{'name':n,'ok':True} for n in ('create_task','unittest_suite','readme_run')]}}
        with patch.object(delivery,'develop',side_effect=deliver):result=coord.resume(ident)
        self.assertEqual(result['status'],'REVIEW_REQUIRED',result.get('next_action'))
        path=Path(result['workspace'])/'delivery.zip';raw=path.read_bytes();path.write_bytes(b'tampered')
        with self.assertRaises(Blocked):coord.accept_result(ident,result['result_hash'])
        path.write_bytes(raw)
        self.assertEqual(coord.accept_result(ident,result['result_hash'])['status'],'COMPLETED')

    def test_contract_criteria_cannot_omit_priority(self):
        task = {'delivery_kind':'web-app', 'delivery_contract_hash':digest(delivery.CONTRACTS['web-app'])}
        plan = {'requirements':[{'id':'r1','text':'업무 등록'}], 'steps':[{'paths':list(delivery.CONTRACTS['web-app']['required'])}]}
        with self.assertRaises(Blocked): board_delivery.validate_plan(task,plan)

    def test_bridge_resumes_only_after_a_real_plan_acceptance(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        board = Board(Path(temp) / 'board.db')
        self.addCleanup(board.close)
        state = Path(temp) / 'state'
        runner = FakeRunner(state, 'plan')
        bridge = Bridge(board, state, Path(temp) / 'work', {'mode':'local'}, runner=runner)
        row, _, _ = board.register(FIELDS, 'plan-key', 'body')
        bridge.dispatch_once()
        ident = board.execution(row['id'])['nexus_id']
        store = Store(state)
        self.addCleanup(store.close)
        task = store.task(ident)
        task.update(status='READY', plan_hash=digest(task['project_plan']))
        store.save(task)
        bridge.dispatch_once()
        self.assertEqual(len(runner.calls), 1)
        task['accepted_plan'] = task['plan_hash']
        store.save(task)
        runner.mode = 'review'
        bridge.dispatch_once()
        self.assertEqual(len(runner.calls), 2)
        self.assertEqual(board.execution(row['id'])['engine_status'], 'REVIEW_REQUIRED')

    def test_route_only_matches_supported_contract(self):
        self.assertEqual(board_delivery.supported_kind(REQUEST), 'web-app')
        self.assertIsNone(board_delivery.supported_kind('날씨 예보 웹 앱 만들어줘'))

    def test_approval_gates_delivery_and_contract_tampering_is_refused(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        store = Store(Path(temp) / 'state')
        self.addCleanup(store.close)
        broker = Broker(Path(temp) / 'work', store)
        router = Model()
        coord = Coordinator(store, broker, router, auto_plan=True)
        ident = store.create(REQUEST)
        task = store.task(ident)
        task['delivery_kind'] = 'web-app'
        store.save(task)
        plan = {'summary': '업무 웹 앱', 'requirements': board_delivery.requirements('web-app'), 'steps': [{
            'id':'s1','title':'구현과 검증','goal':REQUEST,
            'paths':['app.py','tests/test_app.py','README.md'],
            'checks':[{'kind':'python_syntax','path':'app.py'}, {'kind':'python_test','path':'tests/test_app.py'}, {'kind':'text_nonempty','path':'README.md'}],
            'requirement_ids':[r['id'] for r in board_delivery.requirements('web-app')]}]}
        with patch.object(router, 'planner', return_value=plan), patch.object(delivery, 'develop') as develop:
            task = coord.run(REQUEST, ident=ident, force_project=True, auto_plan=True)
            self.assertEqual(task['status'], 'PLAN_REVIEW')
            coord.resume(ident)
            develop.assert_not_called()
            coord.accept_plan(ident, task['plan_hash'])
            with patch.dict(delivery.CONTRACTS['web-app'], {'features':['changed contract']}):
                with self.assertRaises(Blocked): coord.resume(ident)
            develop.assert_not_called()
