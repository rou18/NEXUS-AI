"""T3 성장 루프: 실제 실패 원인 → 후보 → 동일 조건 실측 → 적용/복원 테스트.

측정 함수만 고정 응답으로 바꾸고, 승인 게이트·중복 방지·적용 기록·복원은 실제
`nexus.growth` 경로를 그대로 통과시킨다. 실제 로컬 LLM 측정은 E2E에서 별도 실행한다.
"""
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from nexus import blog_growth, growth
from nexus.organization import active_growth, review_growth
from nexus.state import Blocked, Store


def _dossier(store_root):
    root = Path(store_root) / 'work'
    root.mkdir(parents=True, exist_ok=True)
    sources = []
    for number, text in ((1, '첫 번째 출처 원문은 충분히 긴 본문을 가지고 있습니다. 2025년 통계입니다.'),
                         (2, '두 번째 출처 원문도 충분히 긴 본문을 가지고 있습니다. 시장 규모 자료입니다.')):
        sources.append({'citation': number, 'title': f'출처 {number}',
                        'url': f'https://example{number}.com/report',
                        'snippet': text, 'content': text * 4,
                        'content_sha256': hashlib.sha256((text * 4).encode()).hexdigest(),
                        'archive_sha256': hashlib.sha256((text * 4).encode()).hexdigest(),
                        'fetched_at': time.time()})
    dossier = {'id': 'dossier-eval', 'project_id': 'p', 'task_id': 't1',
               'topic': '재택근무 생산성', 'keyword': '재택근무 생산성',
               'status': 'RESEARCH_VERIFIED', 'origin': 'live_web',
               'sources': sources, 'source_count': len(sources)}
    relative = 'research/dossier-eval.json'
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(dossier, ensure_ascii=False), encoding='utf-8')
    return dossier, root, relative


def _measure_factory(*_args, **_kwargs):
    def measure(content, workspace):
        data = content.encode('utf-8')
        target = Path(workspace) / 'manuscript.md'
        target.write_bytes(data)
        quality = 95.0 if '추가 수칙' in content else 60.0
        return {'metrics': {'success': True, 'quality': quality, 'errors': 0,
                            'rework': 0, 'duration_ms': 10},
                'path': 'manuscript.md',
                'sha256': hashlib.sha256(data).hexdigest(),
                'review': {'passed': True, 'sha256': hashlib.sha256(data).hexdigest()},
                'audit': {'checks': {}}}
    return measure


def _qa_factory(*_args, **_kwargs):
    def qa(_content, result, _workspace):
        passed = result['metrics']['quality'] >= 90
        return {'passed': passed, 'evidence': '독립 QA 재측정: ' + ('통과' if passed else '반려')}
    return qa


class BlogGrowthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / 'state')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.store.close)
        self.dossier, self.work, self.dossier_path = _dossier(self.temp.name)

    def _evaluate(self, task='t1', reasons=('[2] 검증 근거가 없습니다',)):
        with mock.patch('nexus.blog_growth._measure_factory', side_effect=_measure_factory), \
                mock.patch('nexus.blog_growth._qa_factory', side_effect=_qa_factory):
            return blog_growth.evaluate(
                self.store, dossier=self.dossier, task_id=task, reasons=reasons)

    def test_real_rejection_reasons_map_to_concrete_rules(self):
        codes = blog_growth.classify(
            'T4 사실 검수 반려: 5번 문단의 수치가 인용 출처에 없습니다: 30%; '
            '본문에 출처 인용이 없습니다')
        self.assertIn('unsupported_number', codes)
        self.assertIn('citation_missing', codes)
        rules = blog_growth.candidate_rules(codes)
        self.assertIn('수치', rules)
        self.assertIn('출처 번호', rules)
        self.assertEqual(blog_growth.classify('알 수 없는 사유'), [])

    def test_candidate_is_deterministic_and_deduplicated(self):
        first = blog_growth.propose_from_failures(
            self.store, task_id='t1', reasons=['분량 부족 (300/600단어)'])
        second = blog_growth.propose_from_failures(
            self.store, task_id='t1', reasons=['분량 부족 (300/600단어)'])
        self.assertFalse(first['skipped'])
        self.assertIn('length', first['codes'])
        self.assertEqual(first['content_sha256'], blog_growth.content_sha256(
            blog_growth.candidate_rules(['length'])))
        # Nothing was registered yet, so the duplicate is still not a version.
        self.assertTrue(second['skipped'] or second['content_sha256'] == first['content_sha256'])

    def test_measured_gain_is_approved_and_applied_to_the_next_manuscript(self):
        self.assertEqual(blog_growth.current_skill(self.store)['version_id'], None)
        result = self._evaluate()
        self.assertEqual(result['status'], 'APPROVED')
        self.assertGreater(result['experiment']['candidate']['quality'],
                           result['experiment']['baseline']['quality'])
        skill = blog_growth.current_skill(self.store)
        self.assertEqual(skill['version_id'], result['experiment']['version_id'])
        self.assertIn('추가 수칙', skill['content'])
        usage = blog_growth.record_applied(
            self.store, skill=skill, task_id='t2',
            manuscript={'sha256': 'a' * 64}, review={'id': 'r1', 'passed': True})
        self.assertTrue(usage['recorded'])
        event = self.store.db.execute(
            "SELECT data FROM events WHERE kind='growth_version_applied'").fetchone()
        data = json.loads(event['data'])
        self.assertEqual(data['version_id'], skill['version_id'])
        self.assertEqual(data['content_sha256'], skill['sha256'])

    def test_front_matter_and_reference_ids_are_not_fact_claims(self):
        # The 6th-pass manuscript scored 83.33 because its YAML front matter
        # (`dossier: 21cfe13517…`) was parsed as an uncited claim paragraph.
        content = ('---\ntitle: "중소기업 AI"\nkeyword: "AI 도입"\n'
                   'dossier: 21cfe13517e74b779f59e1ded2e64615\nstatus: DRAFT_NOT_PUBLISHED\n---\n\n'
                   '# 제목\n\n> 요약\n\n2025년 통계에 따르면 시장이 성장했습니다 [1].\n\n'
                   '## 참고 자료\n\n[1] 출처 — https://example1.com/news/202612011850047677\n')
        sources = [{'citation': 1, 'title': '출처 1', 'url': 'https://example1.com/report',
                    'content': '2025년 통계에 따르면 시장이 성장했습니다. ' * 3}]
        results, failures = blog_growth._grounding(content, sources)
        self.assertEqual(failures, [])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]['citations'], [1])

    def test_fabricated_number_in_the_body_is_still_rejected(self):
        content = ('---\ndossier: 21cfe13517e74b779f59e1ded2e64615\n---\n\n'
                   '2025년 통계에 따르면 시장 규모는 37% 성장했습니다 [1].')
        sources = [{'citation': 1, 'title': '출처 1', 'url': 'https://example1.com/report',
                    'content': '2025년 통계에 따르면 시장 규모가 성장했습니다. ' * 3}]
        _results, failures = blog_growth._grounding(content, sources)
        self.assertTrue(any('37%' in item for item in failures), failures)

    def test_length_failure_candidate_carries_a_real_sectioned_method(self):
        from nexus import blog_live
        rules = blog_growth.candidate_rules(['length'])
        self.assertIn('[분할 집필]', rules)
        self.assertEqual(blog_live._section_plan(rules), 12)
        self.assertEqual(blog_live._section_plan(blog_growth.DEFAULT_SKILL), 1)

    def test_cooldown_blocks_the_same_candidate_not_a_new_method(self):
        self._evaluate()
        with mock.patch('nexus.blog_growth.candidate_rules',
                        return_value=blog_growth.DEFAULT_SKILL + '\n[새 방법] 섹션별 검증'):
            fresh = blog_growth.propose_from_failures(
                self.store, task_id='t2', reasons=['[2] 검증 근거가 없습니다'])
        self.assertFalse(fresh['skipped'])

    def test_a_round_without_any_artifact_is_not_counted_as_measured(self):
        self.assertFalse(blog_growth._valid_measurement({
            'baseline': {'quality': 0, 'success': False},
            'candidate': {'quality': 0, 'success': False}}))
        self.assertFalse(blog_growth._valid_measurement({
            'infra': True, 'baseline': {'quality': 90, 'success': True},
            'candidate': {'quality': 90, 'success': True}}))
        self.assertTrue(blog_growth._valid_measurement({
            'baseline': {'quality': 83.33, 'success': True},
            'candidate': {'quality': 100, 'success': True}}))

    def test_same_failure_is_not_registered_twice(self):
        self._evaluate()
        again = self._evaluate(task='t2')
        self.assertEqual(again['status'], 'DUPLICATE')
        self.assertEqual(again['proposal']['reason'],
                         '동일 개선 후보가 이미 등록되어 있습니다')

    def test_repeated_real_failures_roll_back_to_the_previous_rule(self):
        approved = self._evaluate()
        skill = blog_growth.current_skill(self.store)
        first = blog_growth.record_failure(
            self.store, skill=skill, task_id='t9', error='T4 반려')
        self.assertFalse(first['restored'])
        second = blog_growth.record_failure(
            self.store, skill=skill, task_id='t10', error='T4 반려')
        self.assertTrue(second['restored'])
        restored = active_growth(self.store, team_id='T3', agent_id='T3-3',
                                 kind='skill', name=blog_growth.SKILL_NAME)
        self.assertEqual(restored['content'], blog_growth.DEFAULT_SKILL)
        self.assertEqual(restored['restored_from'], approved['experiment']['baseline_version_id'])

    def test_repeated_failure_without_an_earlier_rule_keeps_the_real_error(self):
        # The real sprint-8 runs died with '복원할 이전 승인 버전이 없습니다' because
        # the operating default was the only approved rule; the T4 rejection that
        # caused it was lost. The failure must be recorded, not replaced.
        flat = {'metrics': {'success': True, 'quality': 80.0, 'errors': 0,
                            'rework': 0, 'duration_ms': 10}}

        def measure(content, workspace):
            data = content.encode('utf-8')
            target = Path(workspace) / 'manuscript.md'
            target.write_bytes(data)
            return dict(flat, path='manuscript.md',
                        sha256=hashlib.sha256(data).hexdigest(),
                        review={'passed': True, 'sha256': hashlib.sha256(data).hexdigest()},
                        audit={'checks': {}})

        def qa(_content, _result, _workspace):
            return {'passed': True, 'evidence': '독립 QA 재측정: 동일 품질'}

        with mock.patch('nexus.blog_growth._measure_factory',
                        side_effect=lambda *a, **k: measure), \
                mock.patch('nexus.blog_growth._qa_factory',
                           side_effect=lambda *a, **k: qa):
            rejected = blog_growth.evaluate(
                self.store, dossier=self.dossier, task_id='t1',
                reasons=('[2] 검증 근거가 없습니다',))
        self.assertEqual(rejected['status'], 'REJECTED')
        skill = blog_growth.current_skill(self.store)
        self.assertEqual(skill['source'], 'operating_default')
        first = blog_growth.record_failure(self.store, skill=skill, task_id='t9',
                                           error='T4 반려')
        self.assertFalse(first['restored'])
        second = blog_growth.record_failure(self.store, skill=skill, task_id='t10',
                                            error='T4 사실 검수 반려: 인용 불일치')
        self.assertTrue(second['recorded'])
        self.assertFalse(second['restored'])
        self.assertEqual(second['failures'], 2)
        self.assertIn('복원할 이전 승인 버전이 없습니다', second['reason'])
        failures = self.store.db.execute(
            "SELECT COUNT(*) FROM growth_usage WHERE outcome='failure'").fetchone()[0]
        self.assertEqual(failures, 2)

    def test_repeated_failure_classes_are_reported_from_real_rejections(self):
        def reject(task, reason):
            self.store.event(task, 't4_blog_factcheck_rejected', {'reasons': [reason]})

        reject('t1', '5번 문단이 인용 출처와 내용상 연결되지 않습니다')
        reject('t2', '7번 문단이 인용 출처와 내용상 연결되지 않습니다')
        reject('t3', '분량 부족 400/600단어')
        report = blog_growth.failure_report(self.store)
        self.assertEqual(report['rejections'], 3)
        codes = [entry['code'] for entry in report['classes']]
        self.assertEqual(codes[0], 'source_mismatch')
        mismatch = report['classes'][0]
        self.assertEqual(mismatch['rejections'], 2)
        self.assertEqual(sorted(mismatch['tasks']), ['t1', 't2'])
        self.assertTrue(mismatch['recurring'])
        self.assertIn('source_mismatch', report['recurring'])
        length = [entry for entry in report['classes'] if entry['code'] == 'length'][0]
        self.assertFalse(length['recurring'])
        # The status view exposes the same stored evidence, not a new score.
        self.assertEqual(blog_growth.status(self.store)['failures'], report)

    def test_only_one_experiment_per_task(self):
        self._evaluate()
        with self.assertRaises(Blocked):
            self._evaluate(task='t1', reasons=('분량 부족 (300/600단어)',))

    def test_infrastructure_failure_can_be_retried_with_the_dossier_identity(self):
        seen = {}

        def broken(*_args, **kwargs):
            seen.update(kwargs)

            def measure(_content, _workspace):
                raise Blocked('로컬 모델 실행 실패')
            return measure

        with mock.patch('nexus.blog_growth._measure_factory', side_effect=broken), \
                mock.patch('nexus.blog_growth._qa_factory', side_effect=_qa_factory):
            failed = blog_growth.evaluate(
                self.store, dossier=self.dossier, task_id='t1',
                reasons=('분량 부족 (300/600단어)',))
        self.assertEqual(failed['status'], 'REJECTED')
        self.assertEqual(seen['project_id'], self.dossier['project_id'])
        # 측정이 성립하지 않은 실험은 한도·중복 판정을 소모하지 않는다.
        with mock.patch('nexus.blog_growth._measure_factory', side_effect=_measure_factory), \
                mock.patch('nexus.blog_growth._qa_factory', side_effect=_qa_factory):
            retried = blog_growth.evaluate(
                self.store, dossier=self.dossier, task_id='t1',
                reasons=('분량 부족 (300/600단어)',))
        self.assertEqual(retried['status'], 'APPROVED')

    def test_archived_dossier_integrity_is_enforced(self):
        dossier = blog_growth.load_dossier(self.work, self.dossier_path)
        self.assertEqual(dossier['source_count'], 2)
        target = self.work / self.dossier_path
        value = json.loads(target.read_text(encoding='utf-8'))
        value['sources'][0]['content'] = '변조된 원문'
        target.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
        with self.assertRaises(Blocked) as caught:
            blog_growth.load_dossier(self.work, self.dossier_path)
        self.assertIn('원문', str(caught.exception))

    def test_failure_reasons_come_from_recorded_events(self):
        self.store.event('t7', 't4_blog_factcheck_rejected',
                         {'reasons': ['본문에 출처 인용이 없습니다']})
        self.assertEqual(blog_growth.task_failure_reasons(self.store, 't7'),
                         ['본문에 출처 인용이 없습니다'])
        self.assertEqual(blog_growth.task_failure_reasons(self.store, 'nope'), [])

    def test_growth_status_reports_unverified_until_real_use(self):
        before = blog_growth.status(self.store)
        self.assertFalse(before['verified'])
        self._evaluate()
        skill = blog_growth.current_skill(self.store)
        blog_growth.record_applied(
            self.store, skill=skill, task_id='t2',
            manuscript={'sha256': 'b' * 64}, review={'passed': True})
        after = blog_growth.status(self.store)
        self.assertTrue(after['verified'])
        self.assertEqual(after['active']['version_id'], skill['version_id'])


if __name__ == '__main__':
    unittest.main()
