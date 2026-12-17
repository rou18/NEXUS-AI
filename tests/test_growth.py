"""Measured self-growth: identical baseline/candidate runs, QA, reuse and rollback."""
import tempfile
import unittest
from pathlib import Path

from nexus import growth
from nexus.organization import active_growth, list_growth
from nexus.state import Blocked, InfrastructureError, Store


BASE = {'success': True, 'quality': 100.0, 'errors': 0, 'rework': 0, 'duration_ms': 1000.0}


class EfficiencyPolicyTests(unittest.TestCase):
    """Experimental policy only: it must never approve through the operating rule."""

    def test_equal_quality_and_half_the_time_is_an_efficiency_gain(self):
        improved, reasons, evidence = growth.compare_efficiency(
            BASE, {**BASE, 'duration_ms': 500.0})
        self.assertTrue(improved, reasons)
        self.assertEqual(evidence['duration_ratio'], 0.5)
        self.assertEqual(evidence['policy'], '실험용')

    def test_equal_quality_without_a_real_speedup_is_not_improved(self):
        improved, reasons, _evidence = growth.compare_efficiency(
            BASE, {**BASE, 'duration_ms': 950.0})
        self.assertFalse(improved)
        self.assertTrue(any('실행 시간' in item for item in reasons), reasons)

    def test_a_faster_candidate_that_loses_quality_is_rejected(self):
        improved, reasons, _evidence = growth.compare_efficiency(
            BASE, {**BASE, 'quality': 90.0, 'duration_ms': 200.0})
        self.assertFalse(improved)
        self.assertTrue(any('품질' in item for item in reasons), reasons)

    def test_a_faster_candidate_with_more_errors_is_rejected(self):
        improved, reasons, _evidence = growth.compare_efficiency(
            BASE, {**BASE, 'errors': 1, 'duration_ms': 200.0})
        self.assertFalse(improved)
        self.assertTrue(any('errors' in item for item in reasons), reasons)

    def test_token_efficiency_can_stand_in_for_speed(self):
        improved, _reasons, evidence = growth.compare_efficiency(
            {**BASE, 'tokens': 4000},
            {**BASE, 'duration_ms': 1000.0, 'tokens': 1000},
            min_saved_tokens=2000)
        self.assertTrue(improved)
        self.assertEqual(evidence['saved_tokens'], 3000)

    def test_invalid_speed_ratio_is_rejected(self):
        with self.assertRaises(Blocked):
            growth.compare_efficiency(BASE, BASE, speed_ratio=1.5)


def _measure(content, workspace):
    errors = 2 if 'legacy' in content else 0
    quality = (1.0 if 'v3' in content else 0.9 if 'improved' in content
               else 1 - errors / 10)
    (Path(workspace) / 'result.txt').write_text(content, encoding='utf-8')
    return {'metrics': {'success': True, 'quality': quality,
                        'errors': errors, 'rework': 0, 'duration_ms': 5},
            'content': content}


def _qa(content, result, workspace):
    output = (Path(workspace) / 'result.txt').read_text(encoding='utf-8')
    passed = output == content and 'legacy' not in output
    return {'passed': passed,
            'evidence': ('독립 QA: 출력 파일 재읽기와 금지 패턴 검사, '
                         + ('통과' if passed else '반려'))}


class GrowthTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / 'state')
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.store.close)

    def _experiment(self, content='improved template', baseline='legacy template',
                    team='T2', agent='T2-2', name='코드 템플릿'):
        return growth.measure_experiment(
            self.store, team_id=team, agent_id=agent, kind='skill', name=name,
            content=content, baseline_content=baseline, task_id='task-1',
            measure=_measure, qa=_qa)

    def test_measured_improvement_is_approved_then_reused_and_rolled_back(self):
        result = self._experiment()
        self.assertEqual(result['status'], 'APPROVED')
        self.assertGreater(result['candidate']['quality'], result['baseline']['quality'])
        self.assertEqual(result['runs'][0]['phase'], 'baseline')
        self.assertEqual(result['runs'][1]['phase'], 'candidate')
        used = growth.record_use(
            self.store, team_id='T2', agent_id='T2-2', kind='skill',
            name='코드 템플릿', task_id='task-2', metric=100, outcome='success')
        self.assertEqual(used['version_id'], result['version_id'])
        rolled = growth.revert_if_degraded(
            self.store, team_id='T2', agent_id='T2-2', kind='skill',
            name='코드 템플릿', observed=40, baseline=100,
            qa_evidence='후속 실무에서 품질이 40으로 하락')
        self.assertTrue(rolled['restored'])
        active = active_growth(self.store, team_id='T2', agent_id='T2-2',
                               kind='skill', name='코드 템플릿')
        self.assertEqual(active['content'], 'legacy template')
        self.assertEqual(active['restored_from'], result['baseline_version_id'])

    def test_candidate_without_a_real_gain_is_rejected_and_not_active(self):
        result = self._experiment(content='legacy template',
                                  baseline='legacy template', name='동일 후보')
        self.assertEqual(result['status'], 'REJECTED')
        self.assertTrue(result['reasons'])
        active = active_growth(self.store, team_id='T2', agent_id='T2-2',
                               kind='skill', name='동일 후보')
        self.assertEqual(active['content'], 'legacy template')
        candidates = [row for row in list_growth(self.store, team_id='T2', agent_id='T2-2')
                      if row['name'] == '동일 후보' and row['version'] > 1]
        self.assertEqual([row['status'] for row in candidates], ['REJECTED'])

    def test_independent_qa_can_reject_a_measurable_gain(self):
        def rejecting(_content, _result, _workspace):
            return {'passed': False, 'evidence': '독립 QA: 재현 불가로 반려'}
        result = growth.measure_experiment(
            self.store, team_id='T2', agent_id='T2-2', kind='skill',
            name='QA 반려 후보', content='improved template',
            baseline_content='legacy template', task_id='task-3',
            measure=_measure, qa=rejecting)
        self.assertEqual(result['status'], 'REJECTED')
        self.assertIn('독립 QA', ' '.join(result['reasons']))

    def test_every_team_and_hq_uses_the_same_measured_growth_structure(self):
        targets = [('HQ', 'HQ-0'), ('T1', 'T1-2'), ('T2', 'T2-2'),
                   ('T3', 'T3-2'), ('T4', 'T4-1'), ('T5', 'T5-1'), ('T6', 'T6-1')]
        for team, agent in targets:
            result = self._experiment(team=team, agent=agent,
                                      name=f'{team} 측정 성장')
            self.assertEqual(result['status'], 'APPROVED', msg=team)
        status = {row['team_id']: row for row in growth.team_growth_status(self.store)}
        for team, _agent in targets:
            self.assertEqual(status[team]['status'], 'VERIFIED', msg=team)
        self.assertEqual(status['HQ']['approved_versions'], 2)

    def test_unmeasured_team_is_reported_unverified_not_completed(self):
        status = {row['team_id']: row for row in growth.team_growth_status(self.store)}
        self.assertEqual(status['T4']['status'], 'UNVERIFIED')
        self.assertFalse(list_growth(self.store, team_id='T4'))

    def test_runtime_gate_needs_a_successful_baseline_to_compare(self):
        improved, reasons = growth.compare(
            {'success': False, 'quality': 0, 'errors': 1, 'rework': 0,
             'duration_ms': 1000},
            {'success': True, 'quality': 100, 'errors': 0, 'rework': 0,
             'duration_ms': 9000})
        self.assertTrue(improved, reasons)
        self.assertEqual(reasons, [])
        slow, reasons = growth.compare(
            {'success': True, 'quality': 80, 'errors': 0, 'rework': 0,
             'duration_ms': 1000},
            {'success': True, 'quality': 100, 'errors': 0, 'rework': 0,
             'duration_ms': 5000})
        self.assertFalse(slow)
        self.assertIn('실행 시간', ' '.join(reasons))

    def test_baseline_is_independently_audited_and_labelled(self):
        calls = []

        def qa(content, result, workspace):
            calls.append(content)
            return _qa(content, result, workspace)
        result = growth.measure_experiment(
            self.store, team_id='T2', agent_id='T2-2', kind='skill',
            name='기준선 감사', content='improved template',
            baseline_content='legacy template', task_id='task-5',
            measure=_measure, qa=qa)
        self.assertEqual(len(calls), 2)
        self.assertEqual(set(calls), {'legacy template', 'improved template'})
        self.assertIn('evidence', result['baseline_qa'])
        self.assertIn('evidence', result['qa'])
        self.assertEqual(result['baseline_kind'], 'operating_default')
        self.assertIs(result['infra'], False)

    def test_infrastructure_failure_is_not_a_capability_measurement(self):
        def broken(_content, _workspace):
            raise InfrastructureError('로컬 AI 서버 연결 거부')

        def qa(_content, _result, _workspace):
            raise AssertionError('인프라 실패에는 독립 QA를 실행하지 않아야 합니다')
        result = growth.measure_experiment(
            self.store, team_id='T2', agent_id='T2-2', kind='skill',
            name='인프라 실패', content='improved template',
            baseline_content='legacy template', task_id='task-6',
            measure=broken, qa=qa)
        self.assertEqual(result['status'], 'INFRA_FAILED')
        self.assertTrue(result['infra'])
        rows = list_growth(self.store, team_id='T2', agent_id='T2-2')
        self.assertEqual(rows[-1]['status'], 'CANDIDATE')
        self.assertNotIn('REJECTED', [row['status'] for row in rows])

    def test_store_records_are_durable_and_versioned(self):
        first = self._experiment(name='버전 실험')
        second = growth.measure_experiment(
            self.store, team_id='T2', agent_id='T2-2', kind='skill',
            name='버전 실험', content='improved template v3',
            baseline_content='improved template', task_id='task-4',
            measure=_measure, qa=_qa)
        self.assertGreater(second['version'], first['version'])
        rows = list_growth(self.store, team_id='T2', agent_id='T2-2')
        self.assertEqual(len([row for row in rows if row['status'] == 'APPROVED']), 3)


if __name__ == '__main__':
    unittest.main()
