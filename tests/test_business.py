"""P1-3 기반: T1~T6 팀별 전문 업무 기능 성공 및 실패 경로 단위 테스트."""
import tempfile
import unittest
from pathlib import Path

from nexus import devtools
from nexus.business import (
    produce_youtube_draft, produce_dev_spec, produce_blog_post,
    inspect_quality, run_execution_test, run_quant_backtest,
)
from nexus.state import Blocked, Store


class TeamBusinessFunctionTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.work = Path(self.temp.name) / 'work'
        self.work.mkdir()

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_t1_youtube_draft_success_and_unverified(self):
        res1 = produce_youtube_draft(self.store, project_id='p1', task_id='t1', topic='인공지능')
        self.assertEqual(res1['status'], 'UNVERIFIED_DRAFT_NO_EXTERNAL_RESEARCH')
        res2 = produce_youtube_draft(self.store, project_id='p1', task_id='t1', topic='인공지능', source_notes='공식 리포트')
        self.assertEqual(res2['status'], 'RESEARCHED_FROM_SOURCE')

    def test_t2_dev_spec(self):
        res = produce_dev_spec(self.store, project_id='p1', task_id='t1', goal='API 구현', paths=['api.py'])
        self.assertEqual(res['team'], 'T2')
        self.assertEqual(res['paths'], ['api.py'])

    def test_t3_blog_post_requires_references(self):
        with self.assertRaises(Blocked):
            produce_blog_post(self.store, project_id='p1', task_id='t1', keyword='퀀트 투자')
        res = produce_blog_post(self.store, project_id='p1', task_id='t1', keyword='퀀트 투자', references=['참고자료 1'])
        self.assertEqual(res['status'], 'VERIFIED_SOURCE_POST')

    def test_t4_qa_inspection_failure_and_success(self):
        target = self.work / 'app.py'
        target.write_text('print("hello")')
        evidence = [{'kind': 'python_syntax', 'path': 'app.py', 'passed': True}]
        # Success path
        res = inspect_quality(self.store, project_id='p1', task_id='t1', artifact_paths=['app.py'],
                              criteria='파일 존재', workspace_root=self.work, evidence=evidence)
        self.assertTrue(res['passed'])
        # Failure path (missing file)
        with self.assertRaises(Blocked):
            inspect_quality(self.store, project_id='p1', task_id='t1', artifact_paths=['missing.py'],
                            criteria='파일 존재', workspace_root=self.work, evidence=evidence)

    def test_t4_qa_requires_workspace_and_real_evidence(self):
        target = self.work / 'app.py'
        target.write_text('print("hello")')
        with self.assertRaises(Blocked):
            inspect_quality(self.store, project_id='p1', task_id='t1', artifact_paths=['app.py'],
                            criteria='파일 존재')
        with self.assertRaises(Blocked):
            inspect_quality(self.store, project_id='p1', task_id='t1', artifact_paths=['app.py'],
                            criteria='파일 존재', workspace_root=self.work)
        with self.assertRaises(Blocked):
            inspect_quality(self.store, project_id='p1', task_id='t1', artifact_paths=['app.py'],
                            criteria='파일 존재', workspace_root=self.work,
                            evidence=[{'kind': 'python_syntax', 'path': 'app.py', 'passed': False}])

    def test_t4_rejects_empty_files(self):
        target = self.work / 'empty.py'
        target.write_text('')
        with self.assertRaises(Blocked):
            inspect_quality(self.store, project_id='p1', task_id='t1', artifact_paths=['empty.py'],
                            criteria='내용 있음', workspace_root=self.work,
                            evidence=[{'kind': 'python_syntax', 'path': 'empty.py', 'passed': True}])

    def test_t5_execution_test_success_and_failure(self):
        script = self.work / 'ok.py'
        script.write_text('print(1)\n')
        failing = self.work / 'bad.py'
        failing.write_text('import sys\nsys.exit(3)\n')
        # Success path
        res = run_execution_test(self.store, project_id='p1', task_id='t1',
                                 test_command=['python', 'ok.py'], workdir=str(self.work),
                                 workspace_root=str(self.work))
        self.assertTrue(res['passed'])
        self.assertEqual(res['exit_code'], 0)
        # Failure path
        with self.assertRaises(Blocked):
            run_execution_test(self.store, project_id='p1', task_id='t1',
                               test_command=['python', 'bad.py'], workdir=str(self.work),
                               workspace_root=str(self.work))

    def test_t5_requires_workspace_and_rejects_inline_code(self):
        script = self.work / 'ok.py'
        script.write_text('print(1)\n')
        with self.assertRaises(Blocked):
            run_execution_test(self.store, project_id='p1', task_id='t1',
                               test_command=['python', 'ok.py'])
        with self.assertRaises(Blocked):
            run_execution_test(self.store, project_id='p1', task_id='t1',
                               test_command=['python', '-c', 'print(1)'], workdir=str(self.work),
                               workspace_root=str(self.work))
        with self.assertRaises(Blocked):
            run_execution_test(self.store, project_id='p1', task_id='t1',
                               test_command=['python', '../escape.py'], workdir=str(self.work),
                               workspace_root=str(self.work))
        other = Path(self.temp.name) / 'other'
        other.mkdir()
        with self.assertRaises(Blocked):
            run_execution_test(self.store, project_id='p1', task_id='t1',
                               test_command=['python', 'ok.py'], workdir=str(self.work),
                               workspace_root=str(other))

    def test_t6_quant_backtest_insufficient_data_and_success(self):
        # Failure path (insufficient data points < 5)
        with self.assertRaises(Blocked):
            run_quant_backtest(self.store, project_id='p1', task_id='t1', asset_symbol='BTC', price_series=[100, 101], strategy_params={})
        # Success path
        res = run_quant_backtest(self.store, project_id='p1', task_id='t1', asset_symbol='BTC', price_series=[100, 102, 101, 105, 108, 107], strategy_params={'window': 3})
        self.assertEqual(res['team'], 'T6')
        self.assertIn('total_return_pct', res['backtest_summary'])

    def test_wrong_team_agent_raises_blocked(self):
        with self.assertRaises(Blocked):
            produce_youtube_draft(self.store, project_id='p1', task_id='t1', topic='x', agent_id='T2-1')

    def test_t5_blocks_unauthorized_executables(self):
        with self.assertRaises(Blocked):
            run_execution_test(self.store, project_id='p1', task_id='t1', test_command='cmd.exe /c echo hello')
        with self.assertRaises(Blocked):
            run_execution_test(self.store, project_id='p1', task_id='t1', test_command='powershell -Command Get-Process')
        with self.assertRaises(Blocked):
            run_execution_test(self.store, project_id='p1', task_id='t1', test_command='npm run build')

    def test_t5_isolated_check_runner(self):
        if not devtools.docker_available():
            self.skipTest('Docker 엔진이 없는 격리 환경: 컨테이너 검사는 BLOCKED로 남습니다')
        target = self.work / 'script.js'
        target.write_text('console.log("hello");')
        res = run_execution_test(self.store, project_id='p1', task_id='t1', check_kind='node_syntax', check_path='script.js', workdir=self.work)
        self.assertTrue(res['passed'])

    def test_t5_isolated_check_runner_accepts_a_korean_workspace(self):
        if not devtools.docker_available():
            self.skipTest('Docker 엔진이 없는 격리 환경: 컨테이너 검사는 BLOCKED로 남습니다')
        work = self.work / '한글 작업'
        work.mkdir()
        (work / '스크립트.js').write_text('console.log("한글");', encoding='utf-8')
        res = run_execution_test(
            self.store, project_id='p1', task_id='t1',
            check_kind='node_syntax', check_path='스크립트.js', workdir=work)
        self.assertTrue(res['passed'])

    def test_blocks_sensitive_path_access(self):
        with self.assertRaises(Blocked):
            inspect_quality(self.store, project_id='p1', task_id='t1', artifact_paths=['credentials'], criteria='공격', workspace_root=self.work)
        with self.assertRaises(Blocked):
            run_execution_test(self.store, project_id='p1', task_id='t1', test_command='python -c "print(1)"', workdir=str(self.work / '.env'))

    def test_stop_blocks_business_execution(self):
        (Path(self.temp.name) / 'STOP').touch()
        with self.assertRaises(Blocked):
            produce_dev_spec(self.store, project_id='p1', task_id='t1', goal='x', paths=['a.py'])

    def test_stop_during_execution_interrupts(self):
        self.store.stop()
        with self.assertRaises(Blocked):
            run_execution_test(self.store, project_id='p1', task_id='t1', test_command=['python', 'ok.py'])


if __name__ == '__main__':
    unittest.main()
