"""Engine regressions only; generated application code is never imported here."""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from nexus.delivery_assets import check_expense_app as checker
from nexus import ai_dev, delivery, board_delivery
from nexus.state import Store, Blocked


class ReadinessTests(unittest.TestCase):
    def test_http_500_preserves_response_and_stops_repeating_same_failure(self):
        proc=SimpleNamespace(poll=lambda:None)
        with patch.object(checker,'call',return_value=(500,b'{"error":"name Path is not defined"}')) as call, \
                patch.object(checker.time,'time',side_effect=[0,0,31]),patch.object(checker.time,'sleep'):
            self.assertFalse(checker.wait(proc,1234))
        self.assertEqual(call.call_count,1)
        self.assertEqual(getattr(proc,'startup_response',{}).get('status'),500)
        self.assertIn('Path',proc.startup_response['body'])

    def test_missing_app_has_failure_exit_and_structured_check(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(checker,'PROJECT',Path(temp)),contextlib.redirect_stdout(io.StringIO()) as output:
            code=checker.main()
        result=json.loads(output.getvalue().split(checker.PREFIX)[1])
        self.assertNotEqual(code,0)
        self.assertFalse(result['passed'])
        self.assertEqual(result['checks'][0]['stage'],'preflight')
        self.assertEqual(result['checks'][0]['error_type'],'FileNotFoundError')

    def test_list_probe_http_error_is_not_mislabeled_server_not_started(self):
        proc=SimpleNamespace(poll=lambda:None, startup_response={'status':500,'body':'{"error":"name Path is not defined"}'})
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp);(root/'app.py').write_text('# never executed',encoding='utf-8')
            with patch.object(checker,'PROJECT',root),patch.object(checker,'start',return_value=proc), \
                 patch.object(checker,'wait',return_value=False),patch.object(checker,'stop'), \
                 patch.object(checker,'drain',return_value='GET /api/expenses 500'),contextlib.redirect_stdout(io.StringIO()) as output:
                code=checker.main()
        result=json.loads(output.getvalue().split(checker.PREFIX)[1])
        self.assertEqual(code,1)
        self.assertIn('Path',result['reason'])
        self.assertEqual(result['checks'][0]['error_type'],'HTTPError')
        self.assertEqual(result['checks'][0]['stage'],'readiness')


class FailureEvidenceTests(unittest.TestCase):
    def test_readiness_failure_maps_to_approved_requirements(self):
        failed={'checks':[{'name':'server_start','ok':False,'detail':'HTTP500: Path is not defined'}]}
        groups=delivery.failure_targets(delivery.CONTRACTS['expense-app'],failed)
        self.assertEqual(set(groups['app.py'][0]['requirements']),set(delivery.CONTRACTS['expense-app']['mapping']))

    def test_failed_report_exposes_checks_before_qa_exists(self):
        with tempfile.TemporaryDirectory() as temp:
            report={'slug':'failure-probe','kind':'expense-app','status':'FAILED','reason':'repair stopped',
                    'attempts':[{'attempt':1,'acceptance':{'passed':False,'checks':[{'name':'server_start','ok':False,'detail':'HTTP500: Path is not defined','stage':'readiness','error_type':'HTTPError'}]}}]}
            path=Path(temp)/'report.json';delivery._write_report(path,report)
            saved=json.loads(path.read_text(encoding='utf-8'))
        self.assertEqual(saved.get('validation',{}).get('checks_total'),1)
        self.assertEqual(saved['validation']['checks_failed'],1)
        error=saved['failures'][0]
        for key in ['task_id','requirement_ids','stage','error_type','message','related_files','retryable','final_block_reason']:
            self.assertIn(key,error)
        self.assertIn('Path',error['message'])
        self.assertEqual(error['task_id'],'deliver:failure-probe')

    def test_generation_failure_is_not_a_zero_check_success(self):
        with tempfile.TemporaryDirectory() as temp:
            report={'slug':'not-run-probe','kind':'expense-app','status':'FAILED','reason':'코드 생성 실패: model unavailable','attempts':[]}
            delivery._write_report(Path(temp)/'report.json',report)
        self.assertEqual(report.get('validation',{}).get('status'),'NOT RUN')
        self.assertEqual(report['failures'][0]['stage'],'generation')


class RepairPromptTests(unittest.TestCase):
    def test_small_edits_preserve_unrelated_source_and_reject_ambiguous_targets(self):
        source='import os\n\ndef broken():\n    return missing\n\ndef stable():\n    return 42\n'
        fixed=ai_dev.apply_edits(source,{'edits':[{'old':'    return missing','new':'    return 1'}]})
        self.assertIn('def stable():\n    return 42',fixed)
        # An empty anchor is no longer ambiguous: it is the documented
        # "insert at the very top" form, asserted separately below.
        for edits in ([{'old':'absent','new':'1'}],[{'old':'return','new':'yield'}],
                      [{'old':'    return missing','new':'    return 1'},{'old':'missing','new':'other'}]):
            with self.assertRaises(Blocked):ai_dev.apply_edits(source,{'edits':edits})

    def test_missing_import_is_inserted_at_the_top_and_ambiguous_inserts_are_refused(self):
        source='import os\n\ndef broken():\n    return Path("x")\n'
        fixed=ai_dev.apply_edits(source,{'edits':[{'old':'','new':'from pathlib import Path\n'}]})
        self.assertTrue(fixed.startswith('from pathlib import Path\nimport os'))
        self.assertIn('def broken():',fixed)
        for edits in ([{'old':'','new':''}],
                      [{'old':'','new':'a\n'},{'old':'','new':'b\n'}],
                      [{'old':'','new':'x'*12001}]):
            with self.assertRaises(Blocked):ai_dev.apply_edits(source,{'edits':edits})

    def test_qa_reviews_every_complete_file_within_input_budget(self):
        files={'app.py':'# app\n'+('x = 1\n'*4000),'tests/test_app.py':'# tests\n'+('assert True\n'*650),'README.md':'run instructions'}
        contract={'files':{p:'Check real source' for p in files},'required':list(files),'features':['Preserve API contract']}
        seen=[]
        def review(*args,**kw):
            self.assertLessEqual(len(kw['user'].encode('utf8')),32000)
            seen.extend(p for p,s in files.items() if s in kw['user'])
            return {'approved':True,'findings':[],'rejection_reasons':[]}
        with tempfile.TemporaryDirectory() as temp,contextlib.closing(Store(temp)) as store:
            result=ai_dev.review_code(store,task_id='qa-budget',request='Review the project against its API contract',contract=contract,files=files,evidence={'acceptance':[{'name':'http','ok':True,'detail':'log '*6000}]},model_fn=review)
        self.assertTrue(result['approved'])
        self.assertEqual(set(seen),set(files))

    def test_large_repair_keeps_full_source_and_contract_without_duplicate_feedback(self):
        contract={'files':{'app.py':'Preserve the fixed API and fix the reported failure.','README.md':'Run instructions'},'required':['app.py','README.md'],'features':['Do not change the API.']}
        source='def main():\n    return 1\n'+('# unchanged code\n'*1300)
        prior={'app.py':source,'README.md':'KEEP THIS FILE'}
        feedback='수정 대상 파일: app.py\n'+'실제 오류 설명을 보존합니다. '*350
        analysis={'functional':[{'id':'R1','statement':'Do not change the API.','evidence':'real HTTP'}]}
        calls=[]
        def model(store,**kw):
            calls.append(kw['user'])
            self.assertLessEqual(len(kw['user'].encode('utf-8')),32000)
            self.assertIn(source,kw['user'])
            self.assertIn('Preserve the fixed API',kw['user'])
            return source.replace('return 1','return 2')
        with tempfile.TemporaryDirectory() as temp,contextlib.closing(Store(temp)) as store:
            got=ai_dev.generate_code(store,task_id='repair-probe',request='Repair only the failing implementation file.',contract=contract,analysis=analysis,prior=prior,feedback=feedback,text_fn=model)
        self.assertEqual(len(calls),1)
        self.assertEqual(got['README.md'],prior['README.md'])


class OrchestrationTests(unittest.TestCase):
    def test_cli_preflight_block_is_nonzero_and_has_no_success_artifact(self):
        with tempfile.TemporaryDirectory() as temp:
            result=subprocess.run([sys.executable,'-X','utf8','-m','nexus','--state',str(Path(temp)/'state'),
                '--workspace',str(Path(temp)/'work'),'deliver','--slug','cli-block','--kind','paper-plugin',
                '--request','Build a Minecraft plugin with the approved isolated toolchain'],capture_output=True,text=True,encoding='utf8',timeout=20)
            self.assertEqual(result.returncode,2,result.stdout+result.stderr)
            self.assertEqual(json.loads(result.stdout)['status'],'BLOCKED')
            report=json.loads(next((Path(temp)/'state/artifacts').glob('cli-block-blocked-*.json')).read_text(encoding='utf8'))
            self.assertEqual(report['validation']['status'],'NOT RUN')
            self.assertEqual(report['failures'][0]['stage'],'preflight')
            self.assertFalse(list(Path(temp).rglob('*.zip')))

    def test_board_does_not_count_workflow_steps_as_unrun_acceptance(self):
        from nexus.board_engine import Bridge
        bridge=object.__new__(Bridge);bridge.state_dir=Path('.');bridge.config={}
        task={'delivery':{'validation':{'status':'NOT RUN','checks':[]},'reason':'generation failed'},
              'workforce':{'steps':[{'id':'plan','status':'COMPLETED'}]}}
        result=bridge._progress(task)
        self.assertEqual(result['qa']['checks'],0)
        self.assertEqual(result['qa']['validation_status'],'NOT RUN')
        self.assertEqual(result['qa']['critic'],'NOT RUN')

    def test_repeated_failure_is_bounded_and_primary_checks_are_not_duplicated(self):
        from tests.test_delivery import ANALYSIS, ANALYZER, responses
        with tempfile.TemporaryDirectory() as temp,contextlib.closing(Store(Path(temp)/'state')) as store:
            workspace=Path(temp)/'work';workspace.mkdir()
            acceptance={'passed':False,'checks':[{'name':'server_start','ok':False,'detail':'same root cause'}],'reason':'same root cause'}
            builds=[{'passed':False,'step':'container-acceptance','output':'','sha256':str(i),'acceptance':acceptance} for i in range(3)]
            variants=[responses(ANALYZER+'\n# revision '+str(i)+'\n')[0] for i in range(3)]
            with patch.object(delivery,'_require_isolation'),patch.object(ai_dev,'analyze_requirements',return_value=ANALYSIS), \
                 patch.object(ai_dev,'generate_code',side_effect=variants) as generate,patch.object(delivery,'_build',side_effect=builds) as build,patch.object(delivery,'_acceptance') as qa:
                with self.assertRaisesRegex(Blocked,'동일 원인 반복'):
                    delivery.develop(store,slug='repeat-probe',kind='cli-app',request='Build a tested command line project',workspace=str(workspace),max_attempts=4)
            self.assertEqual(build.call_count,3)
            self.assertEqual(generate.call_count,3)
            qa.assert_not_called()

    def test_blocked_board_retains_primary_failure_and_clears_stale_result(self):
        from nexus.broker import Broker
        with tempfile.TemporaryDirectory() as temp,contextlib.closing(Store(Path(temp)/'state')) as store:
            broker=Broker(Path(temp)/'work',store)
            ident=store.create('Expense app')
            task=store.task(ident)
            task.update(delivery_kind='expense-app',project_plan={'requirements':[]},plan_hash='approved',accepted_plan='approved',result_hash='stale')
            coord=SimpleNamespace(store=store,broker=broker,broker_for=lambda task:broker)
            report={'slug':broker.root.name,'kind':'expense-app','status':'FAILED','reason':'repair failed','attempts':[{'attempt':1,'acceptance':{'passed':False,'checks':[{'name':'server_start','ok':False,'detail':'HTTP500 Path','stage':'readiness','error_type':'HTTPError'}]}}]}
            def fail(*args,**kw):
                delivery._write_report(store.root/'artifacts'/(broker.root.name+'-report.json'),report)
                raise Blocked('repair failed')
            with patch.object(board_delivery,'validate_plan'),patch.object(delivery,'develop',side_effect=fail):
                result=board_delivery.run(coord,task)
            self.assertEqual(result['status'],'BLOCKED')
            self.assertIsNone(result['result_hash'])
            self.assertEqual(result['delivery']['validation']['checks_total'],1)
            self.assertFalse(result['evidence']['project_checks'][0]['passed'])
            self.assertEqual(result['delivery']['failures'][0]['engine_task_id'],ident)
