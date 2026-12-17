"""SPRINT 45 P0-02: one verdict per artifact, and it needs real evidence.

SPRINT 44 reported T2 data/web FAIL from the container while PROJECT A said
PASS. The project had used a model verdict that never ran the code. These
tests fix the rule: a stage passes only with a review, matching hashes and the
runtime validation its kind requires; a failing child blocks the parent.
"""
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from nexus import delivery


GOOD_STAGE = {'review': True, 'artifact_sha': 'a' * 64,
              'reviewed_sha': 'a' * 64, 'execution_required': True,
              'execution': True, 'execution_sha': 'a' * 64}


class StageVerdictTests(unittest.TestCase):
    def test_a_fully_verified_stage_passes(self):
        self.assertEqual(delivery.stage_verdict(dict(GOOD_STAGE))['verdict'],
                         'PASS')

    def test_an_unreviewed_deliverable_never_passes(self):
        stage = dict(GOOD_STAGE, review=False)
        value = delivery.stage_verdict(stage)
        self.assertEqual(value['verdict'], 'FAIL')
        self.assertIn('검수하지 않은 결과물입니다', value['reasons'])

    def test_a_hash_mismatch_is_a_failure(self):
        stage = dict(GOOD_STAGE, reviewed_sha='b' * 64)
        self.assertEqual(delivery.stage_verdict(stage)['verdict'], 'FAIL')

    def test_missing_container_execution_is_blocked_not_passed(self):
        stage = dict(GOOD_STAGE, execution=None,
                     execution_reason='Docker 사용 불가')
        value = delivery.stage_verdict(stage)
        self.assertEqual(value['verdict'], 'BLOCKED')
        self.assertTrue(any('Docker' in row for row in value['reasons']))

    def test_failed_container_execution_is_a_failure(self):
        stage = dict(GOOD_STAGE, execution=False)
        self.assertEqual(delivery.stage_verdict(stage)['verdict'], 'FAIL')

    def test_a_pass_from_an_earlier_revision_is_not_reused(self):
        stage = dict(GOOD_STAGE, execution_sha='c' * 64)
        value = delivery.stage_verdict(stage)
        self.assertEqual(value['verdict'], 'FAIL')
        self.assertTrue(any('이전 리비전' in row for row in value['reasons']))

    def test_a_stage_without_execution_requirement_needs_no_container(self):
        stage = {'review': True, 'artifact_sha': 'a' * 64,
                 'reviewed_sha': 'a' * 64}
        self.assertEqual(delivery.stage_verdict(stage)['verdict'], 'PASS')

    def test_missing_stage_information_fails(self):
        self.assertEqual(delivery.stage_verdict(None)['verdict'], 'FAIL')


class ProjectVerdictTests(unittest.TestCase):
    def test_an_empty_project_is_blocked(self):
        self.assertEqual(delivery.project_verdict({})['verdict'], 'BLOCKED')

    def test_a_failed_child_blocks_the_parent(self):
        value = delivery.project_verdict({
            'dev': dict(GOOD_STAGE, execution=False),
            'qa': dict(GOOD_STAGE),
        })
        self.assertEqual(value['verdict'], 'FAIL')
        self.assertEqual(value['stages']['dev']['verdict'], 'FAIL')
        self.assertEqual(value['stages']['qa']['verdict'], 'PASS')

    def test_a_blocked_child_blocks_the_parent(self):
        value = delivery.project_verdict({
            'dev': dict(GOOD_STAGE, execution=None),
            'qa': dict(GOOD_STAGE),
        })
        self.assertEqual(value['verdict'], 'BLOCKED')

    def test_a_real_defect_is_not_hidden_behind_a_blocked_sibling(self):
        value = delivery.project_verdict({
            'dev': dict(GOOD_STAGE, execution=False),
            'manual': dict(GOOD_STAGE, execution=None),
        })
        self.assertEqual(value['verdict'], 'FAIL')

    def test_all_children_passing_makes_the_project_pass(self):
        value = delivery.project_verdict({'dev': dict(GOOD_STAGE),
                                          'qa': dict(GOOD_STAGE)})
        self.assertEqual(value['verdict'], 'PASS')


class ContractFindingTests(unittest.TestCase):
    MODULE = ('def parse_csv(text):\n    return text\n\n'
              'def summarize(rows):\n    return rows\n')
    README = ('# 모듈\n\n## 테스트 실행\npython -m unittest -v test_csv_stats\n\n'
              '```python\nimport csv_stats\n'
              'data = csv_stats.read_csv("data.csv")\n```\n')

    def test_a_test_importing_a_missing_name_is_found(self):
        test = ('import unittest\nfrom task_api import add_task\n'
                'class T(unittest.TestCase):\n'
                '    def test_a(self):\n        pass\n')
        findings = delivery.test_contract_findings(
            'def run():\n    pass\n', test, 'task_api.py')
        self.assertTrue(any('add_task' in row for row in findings))

    def test_a_test_using_the_real_api_is_not_flagged(self):
        test = ('import unittest\nfrom csv_stats import summarize\n'
                'class T(unittest.TestCase):\n'
                '    def test_a(self):\n        summarize([])\n')
        self.assertEqual(delivery.test_contract_findings(
            self.MODULE, test, 'csv_stats.py'), [])

    def test_the_sprint44_readme_names_a_function_that_does_not_exist(self):
        findings = delivery.readme_findings(
            self.MODULE, module_name='csv_stats.py',
            test_name='test_csv_stats.py', readme=self.README)
        self.assertTrue(any('read_csv' in row for row in findings))

    def test_a_readme_with_the_wrong_test_file_is_found(self):
        readme = ('## 테스트 실행\npython -m unittest -v other_test\n'
                  'python csv_stats.py\n')
        findings = delivery.readme_findings(
            self.MODULE, module_name='csv_stats.py',
            test_name='test_csv_stats.py', readme=readme)
        self.assertTrue(any('test_csv_stats' in row for row in findings))


class PackageEvidenceTests(unittest.TestCase):
    FILES = {'csv_stats.py': 'def summarize(rows):\n    return {}\n',
             'test_csv_stats.py': ('import unittest\n'
                                   'from csv_stats import summarize\n')}

    def test_an_unavailable_engine_is_blocked_not_passed(self):
        with patch.object(delivery.devtools, 'docker_available',
                          return_value=False):
            value = delivery.package_test_evidence(
                self.FILES, test_path='test_csv_stats.py',
                store=None, task='t')
        self.assertEqual(value['status'], 'BLOCKED')
        self.assertFalse(value['passed'])

    def test_a_missing_test_file_is_blocked(self):
        value = delivery.package_test_evidence(
            {'csv_stats.py': 'x = 1\n'}, test_path='test_csv_stats.py',
            store=None, task='t')
        self.assertEqual(value['status'], 'BLOCKED')

    def test_the_revision_binds_the_submitted_bytes(self):
        with patch.object(delivery.devtools, 'docker_available',
                          return_value=False):
            first = delivery.package_test_evidence(
                self.FILES, test_path='test_csv_stats.py', store=None, task='t')
            second = delivery.package_test_evidence(
                dict(self.FILES, **{'csv_stats.py': 'def summarize(r):\n    return 0\n'}),
                test_path='test_csv_stats.py', store=None, task='t')
        self.assertNotEqual(first['revision'], second['revision'])


class PackageZipTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def make(self, files):
        archive = self.root / 'pkg.zip'
        with zipfile.ZipFile(archive, 'w') as bundle:
            for name, text in files.items():
                bundle.writestr(name, text)
        return archive

    def test_a_changed_member_fails_before_any_container_run(self):
        archive = self.make({'csv_stats.py': 'x = 1\n',
                             'test_csv_stats.py': 'import unittest\n'})
        value = delivery.verify_package_zip(
            archive, test_path='test_csv_stats.py', store=None, task='t',
            expected={'csv_stats.py': '0' * 64})
        self.assertFalse(value['passed'])
        self.assertIn('검수본과 다릅니다', value['reason'])

    def test_a_path_traversal_member_is_rejected(self):
        archive = self.make({'../escape.py': 'x = 1\n',
                             'test_csv_stats.py': 'import unittest\n'})
        value = delivery.verify_package_zip(
            archive, test_path='test_csv_stats.py', store=None, task='t',
            expected={})
        self.assertFalse(value['passed'])
        self.assertIn('안전하지 않습니다', value['reason'])

    def test_a_missing_archive_is_reported(self):
        value = delivery.verify_package_zip(
            self.root / 'none.zip', test_path='test_csv_stats.py',
            store=None, task='t', expected={})
        self.assertFalse(value['passed'])
        self.assertIn('없습니다', value['reason'])


if __name__ == '__main__':
    unittest.main()
