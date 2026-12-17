"""P0-2 기반: 37명 조직, 2→5→4팀 인계, 성장 버전/복원 계약 테스트."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus.organization import (
    TEAMS, active_growth, accept_handoff, complete_handoff, create_handoff,
    list_growth, list_handoffs, org_summary, profile, propose_growth, restore_growth,
    review_growth, roster, team_profiles, validate_roster, verification_chain,
)
from nexus.state import Blocked, Store


class OrganizationRosterTests(unittest.TestCase):

    def test_roster_is_37_profiles(self):
        rows = roster()
        self.assertEqual(len(rows), 37)
        self.assertEqual(len({row['id'] for row in rows}), 37)
        self.assertEqual(sum(row['kind'] == 'head' for row in rows), 1)
        self.assertEqual(sum(row['kind'] == 'lead' for row in rows), 6)
        self.assertEqual(sum(row['kind'] == 'member' for row in rows), 30)
        self.assertEqual(set(row['team_id'] for row in rows), set(TEAMS))
        self.assertTrue(all(row['growth_enabled'] for row in rows))

    def test_each_team_has_one_lead_and_five_members(self):
        for team_id in TEAMS:
            rows = team_profiles(team_id)
            if team_id == 'HQ':
                self.assertEqual([row['kind'] for row in rows], ['head'])
            else:
                self.assertEqual(len(rows), 6)
                self.assertEqual(sum(row['kind'] == 'lead' for row in rows), 1)
                self.assertEqual(sum(row['kind'] == 'member' for row in rows), 5)

    def test_profile_and_summary_are_consistent(self):
        self.assertEqual(profile('HQ-0')['kind'], 'head')
        self.assertEqual(profile('T2-L')['team_id'], 'T2')
        self.assertIn('code', profile('T2-2')['allowed_tools'])
        summary = org_summary()
        self.assertEqual((summary['total'], summary['head'], summary['leads'], summary['members']),
                         (37, 1, 6, 30))
        self.assertEqual(len(summary['teams']), 7)

    def test_unknown_profile_and_team_fail_closed(self):
        with self.assertRaises(Blocked):
            profile('T9-1')
        with self.assertRaises(Blocked):
            team_profiles('T9')

    def test_validate_roster_rejects_tampering(self):
        rows = roster()
        with self.assertRaises(Blocked):
            validate_roster(rows[:-1])
        broken = roster()
        broken[1]['id'] = broken[2]['id']
        with self.assertRaises(Blocked):
            validate_roster(broken)
        broken = roster()
        broken[0]['growth_enabled'] = False
        with self.assertRaises(Blocked):
            validate_roster(broken)


class OrganizationHandoffTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_verification_chain_records_2_5_4_teams(self):
        chain = verification_chain(
            self.store, project_id='p1', task_id='t1',
            artifact_refs=['output/result.md'],
            test_evidence='T5 실행: python -m unittest PASS, sha256 일치',
            qa_evidence='T4 독립 QA: 요구사항 3/3, 파일 해시 일치, 반려 사유 없음',
        )
        self.assertEqual(chain['teams'], ['T2', 'T5', 'T4'])
        self.assertEqual(chain['development']['from_team'], 'T2')
        self.assertEqual(chain['development']['to_team'], 'T5')
        self.assertEqual(chain['development']['status'], 'COMPLETED')
        self.assertEqual(chain['qa']['from_team'], 'T5')
        self.assertEqual(chain['qa']['to_team'], 'T4')
        self.assertEqual(chain['qa']['status'], 'COMPLETED')
        self.assertIn('T5 실행', chain['development']['evidence'])
        self.assertIn('T4 독립 QA', chain['qa']['evidence'])
        rows = list_handoffs(self.store, 'p1')
        self.assertEqual([row['status'] for row in rows], ['COMPLETED', 'COMPLETED'])
        kinds = [row['kind'] for row in self.store.db.execute(
            "SELECT kind FROM events WHERE task='t1' ORDER BY seq").fetchall()]
        self.assertEqual(kinds.count('org_handoff_created'), 2)
        self.assertEqual(kinds.count('org_handoff_completed'), 2)

    def test_same_team_handoff_is_rejected(self):
        with self.assertRaises(Blocked):
            create_handoff(self.store, project_id='p1', task_id='t1',
                           from_team='T2', to_team='T2', purpose='자기 검증',
                           artifact_refs=['a.py'])

    def test_unsafe_artifact_reference_is_rejected(self):
        for ref in ('../secret.txt', '/etc/passwd', 'C:/secret.txt', 'a\\b.py'):
            with self.subTest(ref=ref), self.assertRaises(Blocked):
                create_handoff(self.store, project_id='p1', task_id='t1',
                               from_team='T2', to_team='T5', purpose='검증',
                               artifact_refs=[ref])

    def test_handoff_requires_ordered_accept_and_evidence(self):
        row = create_handoff(self.store, project_id='p1', task_id='t1',
                             from_team='T2', to_team='T5', purpose='실행 검증',
                             artifact_refs=['app.py'])
        with self.assertRaises(Blocked):
            complete_handoff(self.store, row['id'], '먼저 완료')
        with self.assertRaises(Blocked):
            accept_handoff(self.store, row['id'], '  ')
        accepted = accept_handoff(self.store, row['id'], '실행 환경 확인')
        self.assertEqual(accepted['status'], 'ACCEPTED')
        with self.assertRaises(Blocked):
            accept_handoff(self.store, row['id'], '중복 수락')
        done = complete_handoff(self.store, row['id'], '실행 PASS')
        self.assertEqual(done['status'], 'COMPLETED')
        with self.assertRaises(Blocked):
            complete_handoff(self.store, row['id'], '중복 완료')

    def test_stop_blocks_handoff_mutations(self):
        (Path(self.temp.name) / 'STOP').touch()
        with self.assertRaises(Blocked):
            create_handoff(self.store, project_id='p1', task_id='t1',
                           from_team='T2', to_team='T5', purpose='검증',
                           artifact_refs=['a.py'])
        self.assertEqual(list_handoffs(self.store), [])

    def test_old_handoff_table_is_migrated(self):
        with self.store.db:
            self.store.db.execute('DROP TABLE IF EXISTS org_handoffs')
            self.store.db.execute('''CREATE TABLE org_handoffs(
                id TEXT PRIMARY KEY, project_id TEXT, task_id TEXT, from_team TEXT, to_team TEXT,
                purpose TEXT, artifact_refs TEXT, status TEXT, evidence TEXT,
                created_at REAL, updated_at REAL)''')
        row = create_handoff(self.store, project_id='p-old', task_id='t-old',
                             from_team='T2', to_team='T5', purpose='구 스키마 이관',
                             artifact_refs=['app.py'], from_agent='T2-L', to_agent='T5-L')
        self.assertEqual((row['from_agent'], row['to_agent']), ('T2-L', 'T5-L'))
        columns = {item[1] for item in self.store.db.execute('PRAGMA table_info(org_handoffs)')}
        self.assertIn('from_agent', columns)
        self.assertIn('to_agent', columns)

    def test_agent_handoff_uses_exact_employee_ids(self):
        row = create_handoff(self.store, project_id='p-agent', task_id='t-agent',
                             from_team='T2', to_team='T5', purpose='직원 실행 검증',
                             artifact_refs=['app.py'], from_agent='T2-L', to_agent='T5-L')
        self.assertEqual(row['from_agent'], 'T2-L')
        self.assertEqual(row['to_agent'], 'T5-L')
        self.assertEqual(list_handoffs(self.store, 'p-agent')[0], row)
        for from_agent, to_agent in ((None, 'T5-L'), ('T2-L', None),
                                     ('T2-L', 'T2-1'), ('T5-1', 'T5-L')):
            with self.subTest(from_agent=from_agent, to_agent=to_agent), self.assertRaises(Blocked):
                create_handoff(self.store, project_id='p-bad', task_id='t-bad',
                               from_team='T2', to_team='T5', purpose='잘못된 직원',
                               artifact_refs=['a.py'], from_agent=from_agent, to_agent=to_agent)

    def test_cross_team_handoff_flows(self):
        h1 = create_handoff(self.store, project_id='p-collab', task_id='t-collab',
                            from_team='T1', to_team='T3', purpose='콘텐츠 블로그 연계',
                            artifact_refs=['blog.md'])
        accept_handoff(self.store, h1['id'], 'T3 수락')
        complete_handoff(self.store, h1['id'], 'T3 완료')
        self.assertEqual(list_handoffs(self.store, 'p-collab')[0]['status'], 'COMPLETED')


class OrganizationGrowthTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_growth_version_and_restore(self):
        first = propose_growth(self.store, team_id='T2', agent_id='T2-2',
                               kind='skill', name='오류 재현 절차',
                               content='실패 로그와 입력을 고정하고 최소 재현을 만든다.',
                               source='task:demo')
        self.assertEqual((first['version'], first['status']), (1, 'CANDIDATE'))
        self.assertIsNone(active_growth(self.store, team_id='T2', agent_id='T2-2',
                                        kind='skill', name='오류 재현 절차'))
        reviewed = review_growth(self.store, first['id'], approved=True,
                                 qa_evidence='T5 독립 재현 2회 일치')
        self.assertEqual(reviewed['status'], 'APPROVED')
        self.assertEqual(active_growth(self.store, team_id='T2', agent_id='T2-2',
                                       kind='skill', name='오류 재현 절차')['id'], first['id'])
        restored = restore_growth(self.store, first['id'], qa_evidence='복원 후 회귀 PASS')
        self.assertEqual((restored['version'], restored['status']), (2, 'APPROVED'))
        self.assertEqual(restored['restored_from'], first['id'])
        self.assertEqual(restored['content'], first['content'])
        self.assertEqual(active_growth(self.store, team_id='T2', agent_id='T2-2',
                                       kind='skill', name='오류 재현 절차')['id'], restored['id'])
        self.assertEqual(len(list_growth(self.store, team_id='T2')), 2)
        kinds = [row['kind'] for row in self.store.db.execute(
            "SELECT kind FROM events WHERE task='T2-2' ORDER BY seq").fetchall()]
        self.assertEqual(kinds.count('org_growth_proposed'), 1)
        self.assertEqual(kinds.count('org_growth_reviewed'), 1)
        self.assertEqual(kinds.count('org_growth_restored'), 1)

    def test_rejected_growth_cannot_be_restored(self):
        row = propose_growth(self.store, team_id='T3', agent_id='T3-3',
                             kind='knowledge', name='검색 의도 분류',
                             content='질문을 정보/거래/탐색 의도로 나눈다.',
                             source='task:demo')
        review_growth(self.store, row['id'], approved=False, qa_evidence='표본 10건 중 4건 오분류')
        with self.assertRaises(Blocked):
            restore_growth(self.store, row['id'], qa_evidence='복원 시도')

    def test_double_review_is_rejected(self):
        row = propose_growth(self.store, team_id='T2', agent_id='T2-1',
                             kind='skill', name='중복 심사 테스트',
                             content='내용', source='task:demo')
        review_growth(self.store, row['id'], approved=True, qa_evidence='1차 검증 PASS')
        with self.assertRaises(Blocked):
            review_growth(self.store, row['id'], approved=False, qa_evidence='2차 심사 시도')

    def test_growth_requires_independent_evidence_and_matching_team(self):
        row = propose_growth(self.store, team_id='T4', agent_id='T4-1',
                             kind='prompt', name='역질문 프롬프트',
                             content='승인 기준이 모호하면 먼저 질문한다.',
                             source='task:demo')
        with self.assertRaises(Blocked):
            review_growth(self.store, row['id'], approved=True, qa_evidence=' ')
        with self.assertRaises(Blocked):
            propose_growth(self.store, team_id='T5', agent_id='T4-1',
                           kind='prompt', name='팀 불일치',
                           content='내용', source='task:demo')
        with self.assertRaises(Blocked):
            propose_growth(self.store, team_id='T4', agent_id='T4-1',
                           kind='unknown', name='잘못된 종류',
                           content='내용', source='task:demo')

    def test_records_survive_store_reopen(self):
        chain = verification_chain(
            self.store, project_id='p2', task_id='t2', artifact_refs=['out.md'],
            test_evidence='T5 PASS', qa_evidence='T4 PASS')
        growth = propose_growth(self.store, team_id='T1', agent_id='T1-2',
                                kind='knowledge', name='제목 패턴',
                                content='숫자와 구체적 이득을 제목에 넣는다.',
                                source='task:demo')
        root = self.store.root
        self.store.close()
        self.store = Store(root)
        self.assertEqual(len(list_handoffs(self.store, 'p2')), 2)
        self.assertEqual(list_growth(self.store, team_id='T1')[0]['id'], growth['id'])
        self.assertEqual(list_handoffs(self.store, 'p2')[0]['id'], chain['development']['id'])


class OrganizationCliTests(unittest.TestCase):

    def test_cli_org_commands(self):
        from nexus.__main__ import main
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, work = root / 'state', root / 'work'
            base = ['--state', str(state), '--workspace', str(work)]

            res, code = main([*base, 'org-status'])
            self.assertEqual(code, 0)
            self.assertEqual(res['schema'], 1)
            self.assertEqual(res['summary']['total'], 37)

            res, code = main([*base, 'org-verify', 'p1', 't1', '--ref', 'output/a.py', '--test-evidence', 'PASS', '--qa-evidence', 'PASS'])
            self.assertEqual(code, 0)
            self.assertEqual(res['teams'], ['T2', 'T5', 'T4'])

            res, code = main([*base, 'org-growth-propose', '--team', 'T2', '--agent', 'T2-2', '--kind', 'skill', '--name', 'test-skill', '--content', 'content', '--source', 'src'])
            self.assertEqual(code, 0)
            vid = res['id']
            self.assertEqual(res['status'], 'CANDIDATE')

            res, code = main([*base, 'org-growth-review', str(vid), '--approve', '--evidence', 'QA PASS'])
            self.assertEqual(code, 0)
            self.assertEqual(res['status'], 'APPROVED')

            res, code = main([*base, 'org-growth-restore', str(vid), '--evidence', 'Restore PASS'])
            self.assertEqual(code, 0)
            self.assertEqual(res['status'], 'APPROVED')


class OrganizationExecutionIntegrationTests(unittest.TestCase):

    def test_project_acceptance_triggers_organization_chain_and_growth(self):
        from nexus.coordinator import Coordinator
        from nexus.broker import Broker
        from nexus.models import Router
        from tests.test_coordinator import proposal, Model
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, work = root / 'state', root / 'work'
            store = Store(state)
            try:
                broker = Broker(work, store)
                router = Router(store)
                coord = Coordinator(store, broker, router)
                with patch('nexus.models.Router.planner', return_value=proposal()), \
                     patch('nexus.models.Router.worker', side_effect=Model().worker):
                    task = coord.run('파이썬 앱 개발 프로그램 구현해 줘')
                    coord.accept_plan(task['id'], task['plan_hash'])
                    coord.resume(task['id'])
                    resumed = store.task(task['id'])
                    self.assertEqual(resumed['status'], 'REVIEW_REQUIRED')

                    completed = coord.accept_result(task['id'], resumed['result_hash'])
                    self.assertEqual(completed['status'], 'COMPLETED')

                    handoffs = list_handoffs(store, task['id'])
                    self.assertEqual(len(handoffs), 2)
                    self.assertEqual(handoffs[0]['from_team'], 'T2')
                    self.assertEqual(handoffs[0]['to_team'], 'T5')
                    self.assertEqual(handoffs[1]['from_team'], 'T5')
                    self.assertEqual(handoffs[1]['to_team'], 'T4')

                    growth_list = list_growth(store, team_id='T2')
                    self.assertGreaterEqual(len(growth_list), 1)
                    self.assertEqual(growth_list[0]['status'], 'CANDIDATE')
                    # Independent QA review of growth proposal
                    reviewed = review_growth(store, growth_list[0]['id'], approved=True, qa_evidence='T4 독립 QA 검증 통과')
                    self.assertEqual(reviewed['status'], 'APPROVED')
            finally:
                store.close()

    def test_team_routing_and_assignment_for_37_profiles(self):
        from nexus.organization import team_for_goal, profile
        routing = team_for_goal('파이썬 앱 개발 프로그램 구현해 줘', ['app.py'])
        self.assertEqual(routing['owner_team'], 'T2')
        lead = profile(routing['lead'])
        self.assertEqual(lead['team_id'], 'T2')
        self.assertEqual(lead['kind'], 'lead')

        routing_crypto = team_for_goal('비트코인 퀀트 백테스트', [])
        self.assertEqual(routing_crypto['owner_team'], 'T6')
        lead_crypto = profile(routing_crypto['lead'])
        self.assertEqual(lead_crypto['team_id'], 'T6')


if __name__ == '__main__':
    unittest.main()
