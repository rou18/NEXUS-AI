"""P1-3: 블로그 팀 실제 자료 조사·원고·게시 직전 브라우저 점검, 전 팀 성장/공유 기억 테스트."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from nexus.business import (
    produce_blog_manuscript, research_blog_sources, review_blog_manuscript,
    run_blog_workflow, write_blog_artifact,
)
from nexus.organization import (
    TEAMS, list_growth, propose_growth, read_shared_memory, restore_growth,
    review_growth, share_memory,
)
from nexus.publishing import write_publish_draft
from nexus.state import Blocked, Store

KEYWORD = '인공지능'


def _sources():
    return [
        {'title': '인공지능 기초 개념 정리',
         'url': 'https://example.org/ai-basics',
         'published_at': '2026-10-01',
         'snippet': (
             '인공지능은 데이터에서 패턴을 학습해 판단을 돕는 기술이다. '
             '인공지능을 도입할 때는 문제 정의와 데이터 품질을 먼저 확인해야 한다. '
             '학습 데이터의 편향은 결과의 신뢰성을 떨어뜨리므로 정기적인 점검이 필요하다. '
             '전문가들은 작은 범위의 시범 운영으로 위험을 줄이라고 권한다. '
             '운영 단계에서는 결과를 사람이 검토하는 절차를 남겨야 한다.')},
        {'title': '인공지능 도입 사례와 교훈',
         'url': 'https://example.net/ai-cases',
         'published_at': '2026-09-15',
         'snippet': (
             '제조 현장의 인공지능 품질 검사 사례에서는 불량 탐지 시간이 줄었다. '
             '반면 목표 지표만 강조한 프로젝트는 현장 적용에서 실패했다. '
             '인공지능 프로젝트는 업무 담당자와 함께 완료 기준을 합의해야 한다. '
             '도입 후에는 오탐과 미탐을 모두 기록해 개선 주기를 정해야 한다. '
             '비용 대비 효과는 최소 3개월의 실측 자료로 판단하는 것이 안전하다.')},
        {'title': '인공지능 거버넌스 체크리스트',
         'url': 'https://example.com/ai-governance',
         'snippet': (
             '인공지능 거버넌스는 책임자, 승인 절차, 감사 기록을 함께 정의한다. '
             '민감한 정보는 학습과 추론 과정에서 분리해 보관해야 한다. '
             '자동화된 결정에는 이의 제기 경로와 설명 가능한 근거가 필요하다. '
             '인공지능 시스템의 변경 이력은 버전 단위로 남겨야 재현과 복원이 가능하다. '
             '정기 감사에서는 실제 운영 로그와 승인 기록을 대조한다.')},
    ]


class BlogResearchAndManuscriptTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.work = Path(self.temp.name) / 'work'
        self.work.mkdir()

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_research_validates_sources_and_ranks_by_keyword(self):
        dossier = research_blog_sources(self.store, project_id='p1', task_id='t1',
                                        keyword=KEYWORD, sources=_sources())
        self.assertEqual(dossier['status'], 'RESEARCH_VERIFIED')
        self.assertEqual(dossier['source_count'], 3)
        self.assertEqual([row['citation'] for row in dossier['sources']], [1, 2, 3])
        rows = self.store.db.execute(
            "SELECT kind FROM events WHERE task='t1' ORDER BY seq").fetchall()
        self.assertIn('t3_blog_sources_researched', [row[0] for row in rows])
        memory = self.store.recall('research', 'p1:' + dossier['id'])
        self.assertIsNotNone(memory)
        self.assertEqual(memory['value']['status'], 'RESEARCH_VERIFIED')

    def test_research_rejects_bad_or_duplicate_sources(self):
        bad_rows = [dict(_sources()[0], url='file:///etc/passwd'), _sources()[1]]
        with self.assertRaises(Blocked):
            research_blog_sources(self.store, project_id='p1', task_id='t1',
                                  keyword=KEYWORD, sources=bad_rows)
        local = [dict(_sources()[0], url='http://127.0.0.1/a'), _sources()[1]]
        with self.assertRaises(Blocked):
            research_blog_sources(self.store, project_id='p1', task_id='t1',
                                  keyword=KEYWORD, sources=local)
        duplicate = [_sources()[0], dict(_sources()[1], url=_sources()[0]['url'])]
        with self.assertRaises(Blocked):
            research_blog_sources(self.store, project_id='p1', task_id='t1',
                                  keyword=KEYWORD, sources=duplicate)
        with self.assertRaises(Blocked):
            research_blog_sources(self.store, project_id='p1', task_id='t1',
                                  keyword=KEYWORD, sources=_sources()[:1])

    def test_manuscript_uses_only_researched_sources(self):
        dossier = research_blog_sources(self.store, project_id='p1', task_id='t1',
                                        keyword=KEYWORD, sources=_sources())
        manuscript = produce_blog_manuscript(self.store, project_id='p1', task_id='t1',
                                             keyword=KEYWORD, dossier=dossier)
        self.assertEqual(manuscript['status'], 'MANUSCRIPT_READY')
        self.assertIn(KEYWORD, manuscript['title'])
        self.assertGreaterEqual(manuscript['word_count'], 350)
        self.assertLessEqual(manuscript['keyword_density_pct'], 6.0)
        self.assertEqual(manuscript['citations'], [1, 2, 3])
        for row in dossier['sources']:
            self.assertIn(f"[{row['citation']}]", manuscript['body'])
        with self.assertRaises(Blocked):
            produce_blog_manuscript(self.store, project_id='other', task_id='t1',
                                    keyword=KEYWORD, dossier=dossier)

    def test_manuscript_rejects_insufficient_material(self):
        thin = [dict(row, snippet='짧은 요약입니다.') for row in _sources()]
        dossier = research_blog_sources(self.store, project_id='p1', task_id='t1',
                                        keyword=KEYWORD, sources=thin)
        with self.assertRaises(Blocked):
            produce_blog_manuscript(self.store, project_id='p1', task_id='t1',
                                    keyword=KEYWORD, dossier=dossier)

    def test_artifact_and_independent_review(self):
        dossier = research_blog_sources(self.store, project_id='p1', task_id='t1',
                                        keyword=KEYWORD, sources=_sources())
        manuscript = produce_blog_manuscript(self.store, project_id='p1', task_id='t1',
                                             keyword=KEYWORD, dossier=dossier)
        artifact = write_blog_artifact(self.work, manuscript)
        self.assertEqual(artifact['path'], f"blog/{manuscript['slug']}.md")
        review = review_blog_manuscript(self.store, project_id='p1', task_id='t1',
                                        manuscript_path=artifact['path'],
                                        workspace_root=self.work, dossier=dossier)
        self.assertTrue(review['passed'])
        self.assertEqual(review['citations'], [1, 2, 3])
        self.assertEqual(review['source_count'], 3)

    def test_review_rejects_weak_or_tampered_manuscript(self):
        dossier = research_blog_sources(self.store, project_id='p1', task_id='t1',
                                        keyword=KEYWORD, sources=_sources())
        manuscript = produce_blog_manuscript(self.store, project_id='p1', task_id='t1',
                                             keyword=KEYWORD, dossier=dossier)
        artifact = write_blog_artifact(self.work, manuscript)
        target = self.work / artifact['path']
        original = target.read_text(encoding='utf-8')
        target.write_text(original.replace('[2]', ''), encoding='utf-8')
        with self.assertRaises(Blocked):
            review_blog_manuscript(self.store, project_id='p1', task_id='t1',
                                   manuscript_path=artifact['path'],
                                   workspace_root=self.work, dossier=dossier)
        target.write_text(original.replace('## 실천 체크리스트', '## 실천 체크리스트\nTODO 작성'), encoding='utf-8')
        with self.assertRaises(Blocked):
            review_blog_manuscript(self.store, project_id='p1', task_id='t1',
                                   manuscript_path=artifact['path'],
                                   workspace_root=self.work, dossier=dossier)
        target.write_text(original.replace('https://example.com/ai-governance', ''), encoding='utf-8')
        with self.assertRaises(Blocked):
            review_blog_manuscript(self.store, project_id='p1', task_id='t1',
                                   manuscript_path=artifact['path'],
                                   workspace_root=self.work, dossier=dossier)

    def test_publish_draft_is_local_and_stops_before_publish(self):
        dossier = research_blog_sources(self.store, project_id='p1', task_id='t1',
                                        keyword=KEYWORD, sources=_sources())
        manuscript = produce_blog_manuscript(self.store, project_id='p1', task_id='t1',
                                             keyword=KEYWORD, dossier=dossier)
        prepared = write_publish_draft(self.store, project_id='p1', task_id='t1',
                                       workspace_root=self.work, manuscript=manuscript)
        self.assertEqual(prepared['status'], 'DRAFT_NOT_PUBLISHED')
        self.assertTrue(prepared['requires_human_approval'])
        self.assertTrue((self.work / prepared['json_path']).is_file())
        preview = (self.work / prepared['preview_path']).read_text(encoding='utf-8')
        self.assertIn('disabled', preview)
        self.assertIn('게시 (승인 필요)', preview)
        draft = json.loads((self.work / prepared['json_path']).read_text(encoding='utf-8'))
        self.assertFalse(draft['requires_human_approval'] is False)
        self.assertEqual(draft['publish_control'], 'disabled')


class SharedMemoryAndTeamGrowthTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_every_team_growth_propose_review_restore(self):
        agents = {'HQ': 'HQ-0', 'T1': 'T1-2', 'T2': 'T2-2', 'T3': 'T3-3',
                  'T4': 'T4-1', 'T5': 'T5-1', 'T6': 'T6-1'}
        self.assertEqual(set(agents), set(TEAMS))
        for team_id, agent_id in agents.items():
            with self.subTest(team=team_id):
                row = propose_growth(self.store, team_id=team_id, agent_id=agent_id,
                                     kind='knowledge', name='검증된 팀 학습',
                                     content='실패 기록에서 추출한 재현 절차', source='test:all-teams')
                reviewed = review_growth(self.store, row['id'], approved=True,
                                         qa_evidence=f'{team_id} 독립 검증 PASS')
                self.assertEqual(reviewed['status'], 'APPROVED')
                restored = restore_growth(self.store, row['id'], qa_evidence='복원 회귀 PASS')
                self.assertEqual(restored['version'], 2)
                self.assertEqual(restored['restored_from'], row['id'])
                self.assertEqual(len(list_growth(self.store, team_id=team_id)), 2)

    def test_shared_memory_is_visible_across_scopes_and_persists(self):
        share_memory(self.store, scope='company', name='원칙',
                     value={'rule': '출처 없는 주장 금지'}, source='test', confidence=1)
        share_memory(self.store, scope='project', name='p1',
                     value={'status': 'DRAFT_NOT_PUBLISHED'}, source='test', confidence=1)
        share_memory(self.store, scope='team:T3', name='post',
                     value={'topic': KEYWORD}, source='test', confidence=1)
        self.assertEqual(read_shared_memory(self.store, scope='company', name='원칙')['value'],
                         {'rule': '출처 없는 주장 금지'})
        self.assertEqual(read_shared_memory(self.store, scope='project', name='p1')['value']['status'],
                         'DRAFT_NOT_PUBLISHED')
        root = self.store.root
        self.store.close()
        self.store = Store(root)
        self.assertEqual(read_shared_memory(self.store, scope='team:T3', name='post')['value'],
                         {'topic': KEYWORD})

    def test_shared_memory_refuses_credentials(self):
        for value in ({'api_key': 'abcd1234'},
                      'sk-abcdef1234567890',
                      {'note': 'Authorization: Bearer abcdef123456'},
                      ['token=supersecretvalue']):
            with self.assertRaises(Blocked):
                share_memory(self.store, scope='project', name='자격증명',
                             value=value, source='test')
        self.assertIsNone(read_shared_memory(self.store, scope='project',
                                            name='자격증명'))
        self.assertEqual(share_memory(
            self.store, scope='project', name='허용', value={'rule': '출처 표기'},
            source='test')['name'], '허용')

    def test_invalid_scope_and_value_are_rejected(self):
        with self.assertRaises(Blocked):
            share_memory(self.store, scope='team:T9', name='x', value='y', source='test')
        with self.assertRaises(Blocked):
            share_memory(self.store, scope='company', name='x', value=1, source='test')
        with self.assertRaises(Blocked):
            share_memory(self.store, scope='company', name='x', value='y', source='test', confidence=2)


@unittest.skipUnless(os.environ.get('NEXUS_CONTAINER_TESTS') == '1',
                     'explicit local Docker integration')
class BlogWorkflowBrowserTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.work = Path(self.temp.name) / 'work'
        self.work.mkdir()

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_full_blog_workflow_stops_before_publish(self):
        result = run_blog_workflow(self.store, project_id='p1', task_id='t1',
                                   keyword=KEYWORD, sources=_sources(),
                                   workspace_root=self.work)
        self.assertEqual(result['status'], 'DRAFT_READY_FOR_HUMAN_APPROVAL')
        self.assertFalse(result['publish_started'])
        self.assertTrue(result['requires_human_approval'])
        browser = result['browser_preflight']
        self.assertTrue(browser['publish_disabled'])
        self.assertFalse(browser['publish_clicked'])
        self.assertTrue(Path(browser['screenshot']['path']).is_file())
        self.assertGreater(browser['screenshot']['bytes'], 0)
        self.assertEqual([row['from_team'] for row in result['handoffs'].values() if isinstance(row, dict)],
                         ['T3', 'T5'])
        self.assertEqual(list_growth(self.store, team_id='T3')[0]['status'], 'CANDIDATE')
        self.assertEqual(read_shared_memory(self.store, scope='project', name='blog:p1')['value']['status'],
                         'DRAFT_NOT_PUBLISHED')


if __name__ == '__main__':
    unittest.main()
