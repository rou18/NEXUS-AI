import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nexus.models import Router, MockModel
from nexus.state import Store, Blocked


class LocalTests(unittest.TestCase):
    def test_office_html_guidance_cannot_add_dependencies_to_unrelated_or_initial_steps(self):
        from nexus.local import call
        answer=dict(self.answer,message={'content':json.dumps({'text':'<h1>Page</h1>'})})
        for step in (None,'office_layout','office_scene','office_verification'):
            ident=self.store.create('HTML');task=self.store.task(ident);task['step_id']=step;self.store.save(task)
            content={'file_focus':'office/index.html','accepted_contract':{'paths':['office/index.html'],
                'checks':[{'kind':'web_build','path':'office/index.html'}]}}
            with patch('nexus.local.request',side_effect=[self.meta,answer]) as post:
                call(self.store,{},'worker',content,ident)
            system=post.call_args.args[1]['messages'][0]['content']
            self.assertEqual('src="./scene.mjs"' in system,step in ('office_scene','office_verification'))
            self.assertEqual('src="./metrics.mjs"' in system,step=='office_verification')

    def test_python_test_focused_prompt_requires_imports_and_omits_node_rules(self):
        from nexus.local import call
        content={'file_focus':'test_file_sorter.py','accepted_contract':{'paths':['test_file_sorter.py'],
            'checks':[{'kind':'python_test','path':'test_file_sorter.py'}]}}
        answer=dict(self.answer,message={'content':json.dumps(
            {'text':'import unittest\nimport os\nimport tempfile\n'})})
        with patch('nexus.local.request',side_effect=[self.meta,answer]) as post:
            call(self.store,{},'worker',content,'py-test')
        system=post.call_args.args[1]['messages'][0]['content']
        self.assertIn('import unittest\nimport os\nimport tempfile',system)
        self.assertNotIn('node:test',system)
        self.assertNotIn('PIXI',system)

    def test_repetition_abort_is_reported_without_echoing_server_body(self):
        from nexus.local import request
        with patch('nexus.local.http.client.HTTPConnection') as connection:
            conn=connection.return_value;conn.sock=None
            conn.getresponse.return_value.status=500
            conn.getresponse.return_value.read.return_value=b'{"error":"prediction aborted, token repeat limit reached","private":"never print"}'
            with self.assertRaisesRegex(Blocked,'반복 출력') as raised:request('/api/chat',{},self.store)
        self.assertNotIn('never print',str(raised.exception))

    def test_coder_worker_enables_repetition_penalty(self):
        from nexus.local import call
        with patch('nexus.local.request',side_effect=[self.meta,self.answer]) as post:
            call(self.store,{'local_worker_model':'qwen2.5-coder:14b'},'worker',{},'repeat')
        self.assertEqual(post.call_args.args[1]['options']['repeat_penalty'],1.1)
        self.assertEqual(post.call_args.args[1]['options']['repeat_last_n'],64)

    def test_running_server_http_error_is_not_reported_as_stopped_server(self):
        from nexus.local import request
        with patch('nexus.local.http.client.HTTPConnection') as connection:
            conn=connection.return_value;conn.sock=None
            conn.getresponse.return_value.status=500;conn.getresponse.return_value.read.return_value=b'{}'
            with self.assertRaisesRegex(Blocked,'상태 500'):request('/api/chat',{},self.store)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name))
        self.addCleanup(self.store.close)
        self.router = Router(self.store, {'mode': 'local', 'local_model': 'qwen3:8b'})
        self.meta = {'details': {'format': 'gguf'}, 'capabilities': ['completion']}
        self.answer = {'done': True, 'done_reason': 'stop', 'message': {
            'content': json.dumps(MockModel().worker('x', 'x'))}, 'eval_count': 20}

    def test_local_worker_works_without_cloud_consent_or_key(self):
        with patch('nexus.local.request', side_effect=[self.meta, self.answer]) as post, \
             patch('nexus.models.http_post') as cloud, patch('nexus.models.get_key') as key:
            result = self.router.worker('goal', 't')
        self.assertEqual(result['actions'][0]['path'], 'add.py')
        self.assertEqual(post.call_args.args[1]['stream'], False)
        cloud.assert_not_called()
        key.assert_not_called()
        self.assertEqual(self.store.db.execute('SELECT count(*) FROM calls').fetchone()[0], 0)

    def test_remote_model_metadata_is_rejected_before_task_transmission(self):
        for meta in ({'remote_model': 'x', **self.meta}, {'remote_host': 'https://x', **self.meta},
                     {'details': {'format': ''}}, {}):
            with patch('nexus.local.request', return_value=meta) as post:
                with self.assertRaises(Blocked): self.router.worker('private task', 't')
                self.assertEqual(post.call_count, 1)
                self.assertNotIn('private task', json.dumps(post.call_args.args[1]))

    def test_cloud_named_model_rejected_without_request(self):
        for model in ('qwen3.5:cloud', 'x-cloud', 'https://x', 'llama3:latest'):
            with patch('nexus.local.request') as post:
                with self.assertRaises(Blocked):
                    Router(self.store, {'mode': 'local', 'local_model': model}).worker('x', 't')
                post.assert_not_called()

    def test_coder_selection_is_explicit_per_role_and_never_accepts_cloud_names(self):
        from nexus.local import call
        config={'local_model':'qwen3:8b','local_worker_model':'qwen2.5-coder:14b','local_critic_model':'qwen2.5-coder:14b'}
        for role,expected in [('worker','qwen2.5-coder:14b'),('critic','qwen2.5-coder:14b'),('planner','qwen3:8b')]:
            with patch('nexus.local.request',side_effect=[self.meta,self.answer]) as post:
                call(self.store,config,role,{},role)
            self.assertEqual(post.call_args.args[1]['model'],expected)
            self.assertEqual(post.call_args_list[0].args[1]['model'],expected)
            if role!='planner':self.assertNotIn('think',post.call_args.args[1])
        for model in ('qwen3.5:cloud','llama3:latest','qwen2.5-coder:32b'):
            with patch('nexus.local.request') as post:
                with self.assertRaises(Blocked):call(self.store,dict(config,local_worker_model=model),'worker',{},'bad')
                post.assert_not_called()

    def test_bad_or_truncated_output_never_falls_back(self):
        for result in ({}, dict(self.answer, done_reason='length'),
                       dict(self.answer, message={'content': 'not json'})):
            with patch('nexus.local.request', side_effect=[self.meta, result]), \
                 patch('nexus.models.http_post') as cloud:
                with self.assertRaises(Blocked): self.router.worker('x', 't')
                cloud.assert_not_called()

    def test_stop_blocks_request(self):
        self.store.stop()
        with patch('nexus.local.request') as post:
            with self.assertRaises(Blocked): self.router.worker('x', 't')
            post.assert_not_called()

    def test_local_resource_budget_is_persisted(self):
        for _ in range(4): self.store.event('t', 'local_start', {})
        with patch('nexus.local.request') as post:
            with self.assertRaises(Blocked): self.router.worker('x', 't')
            post.assert_not_called()

    def test_truncated_multifile_recovery_has_bounded_room_for_one_test_repair(self):
        from nexus.local import call
        ident=self.store.create('two file project')
        task=self.store.task(ident);task['contract']={'paths':['a.mjs','a.test.mjs']};self.store.save(task)
        self.store.event(ident,'local_result',{'role':'worker','done_reason':'length'})
        self.store.event(ident,'input_split',{'bytes':9000})
        for _ in range(6):self.store.event(ident,'local_start',{})
        with patch('nexus.local.request',side_effect=[self.meta,self.answer]):
            call(self.store,{},'critic',{},ident)
        with patch('nexus.local.request') as post:
            with self.assertRaisesRegex(Blocked,'7회'):call(self.store,{},'critic',{},ident)
            post.assert_not_called()

    def test_qwen_non_thinking_avoids_greedy_repetition(self):
        with patch('nexus.local.request',side_effect=[self.meta,self.answer]) as post:
            self.router.worker('goal','t')
        payload=post.call_args.args[1]
        self.assertFalse(payload['think'])
        self.assertEqual({k:payload['options'].get(k) for k in ('temperature','top_p','top_k','min_p')},
                         {'temperature':0.7,'top_p':0.8,'top_k':20,'min_p':0})

    def test_planner_requests_structured_steps_and_criteria(self):
        with patch('nexus.local.request',side_effect=[self.meta,self.answer]) as post:
            self.router.planner('project',{'chapter':None}, {}, 't')
        schema=post.call_args.args[1]['format']
        self.assertIsInstance(schema,dict)
        self.assertEqual(schema['properties']['requirements']['items']['type'],'object')
        self.assertEqual(schema['properties']['steps']['maxItems'],6)

    def test_larger_worker_limit_does_not_expand_critic_or_planner(self):
        from nexus.local import call
        config={'mode':'local','max_output_tokens':2048,'worker_output_tokens':4096}
        for role,expected in [('worker',4096),('critic',2048),('planner',2048)]:
            with patch('nexus.local.request',side_effect=[self.meta,self.answer]) as post:
                call(self.store,config,role,{'goal':'x'},role)
            self.assertEqual(post.call_args.args[1]['options']['num_predict'],expected)

    def test_worker_limit_is_bounded_before_transmission(self):
        from nexus.local import call
        for value in (True,127,4097):
            with patch('nexus.local.request') as post:
                with self.assertRaises(Blocked):call(self.store,{'worker_output_tokens':value},'worker',{},'t')
                post.assert_not_called()

    def test_truncation_reports_limit_and_never_accepts_parseable_partial_answer(self):
        from nexus.local import call
        with patch('nexus.local.request',side_effect=[self.meta,dict(self.answer,done_reason='length')]):
            with self.assertRaisesRegex(Blocked,'4096.*잘렸'):
                call(self.store,{'worker_output_tokens':4096},'worker',{},'t')

    def test_larger_critic_packet_keeps_other_role_input_limits(self):
        from nexus.local import call
        packet={'code':'x'*9000}
        with patch('nexus.local.request',side_effect=[self.meta,self.answer]) as post:
            call(self.store,{},'critic',packet,'c')
        self.assertEqual(post.call_count,2)
        for role in ('worker','planner'):
            with patch('nexus.local.request') as post:
                with self.assertRaises(Blocked):call(self.store,{},role,packet,role)
                post.assert_not_called()
        focused={'file_focus':'a.mjs','accepted_contract':{'paths':['a.mjs'],'checks':[]},'previous_source':'x'*9000}
        answer=dict(self.answer,message={'content':'{"text":"export {};"}'})
        with patch('nexus.local.request',side_effect=[self.meta,answer]):
            call(self.store,{},'worker',focused,'focused')
        with patch('nexus.local.request') as post:
            with self.assertRaises(Blocked):call(self.store,{},'worker',dict(focused,previous_source='x'*17000),'large')
            post.assert_not_called()
        with patch('nexus.local.request') as post:
            with self.assertRaises(Blocked):call(self.store,{},'critic',{'code':'x'*33000},'c2')
            post.assert_not_called()

    def test_critic_accepts_complete_24k_packet_without_expanding_worker(self):
        from nexus.local import call
        with patch('nexus.local.request',side_effect=[self.meta,self.answer]) as post:
            call(self.store,{},'critic',{'code':'x'*24000},'larger-review')
        self.assertEqual(post.call_args.args[1]['options']['num_ctx'],16384)
        self.assertEqual(len(json.loads(post.call_args.args[1]['messages'][1]['content'])['code']),24000)

    def test_conversation_is_local_structured_and_cannot_grant_approval(self):
        answer=dict(self.answer,message={'content':json.dumps({'intent':'chat','reply':'검사 결과를 설명합니다.'})})
        with patch('nexus.local.request',side_effect=[self.meta,answer]) as post,patch('nexus.models.http_post') as cloud:
            result=self.router.conversation('왜 멈췄어?',[],{'status':'BLOCKED'},'dialogue')
        self.assertEqual(result['intent'],'chat');cloud.assert_not_called()
        self.assertEqual(post.call_args.args[1]['model'],'qwen3:8b')
        intents = post.call_args.args[1]['format']['properties']['intent']['enum']
        self.assertEqual(set(intents), {'chat','status','resume','task','capability','team_review',
                                        'review_current','blog','editor'})
        with patch.object(self.router,'call',return_value={'intent':'approve','reply':'승인'}):
            with self.assertRaises(Blocked):self.router.conversation('마음에 드는 것 같은데',[],{},'bad-intent')

    def test_short_agreement_never_claims_progress_or_calls_a_model(self):
        with patch.object(self.router,'call') as call:
            answer=self.router.conversation('응 좋아',[],{'status':'BLOCKED'},'ack')
        call.assert_not_called();self.assertEqual(answer['intent'],'chat')
        self.assertIn('바꾸지 않았습니다',answer['reply'])

    def test_conversation_keeps_latest_user_and_current_state_when_history_grows(self):
        from nexus.state import canonical
        history=[{'role':'assistant','text':str(i)+'한'*300} for i in range(6)]
        current={'next_action':'중'*600,'goal':'목'*400};question='무엇을 해야 하는지 설명해줘'
        with patch.object(self.router,'call',return_value={'intent':'chat','reply':'설명'}) as call:
            self.router.conversation(question,history,current,'history')
        packet=call.call_args.args[1]
        self.assertLessEqual(len(canonical(packet).encode()),8192)
        self.assertEqual(packet['user'],question);self.assertEqual(packet['current_task'],current)
        self.assertLess(len(packet['conversation']),6)
        self.assertTrue(packet['conversation'][-1]['text'].startswith('5'))

    def test_truncated_project_retry_generates_files_separately_before_validation(self):
        ident=self.store.create('api.mjs 및 api.test.mjs 작성')
        checks=[{'kind':'node_syntax','path':'api.mjs'},{'kind':'node_test','path':'api.test.mjs'}]
        contract={'paths':['api.mjs','api.test.mjs'],'checks':checks,'requirements':[{'id':'r1','text':'inject fetch'}]}
        task=self.store.task(ident);task['contract']=contract
        task['draft_plan']={'actions':[{'kind':'write','path':'api.mjs','text':'previous implementation'},
                                       {'kind':'write','path':'api.test.mjs','text':'previous tests'}]}
        self.store.save(task)
        self.store.event(ident,'local_result',{'role':'worker','done_reason':'length'})
        def draft(role,content,task_id):
            name=content.get('file_focus','api.mjs')
            return {'summary':'one file','actions':[{'kind':'write','path':name,'text':'export const value=1;'}],
                    'checks':content['accepted_contract']['checks']}
        with patch.object(self.router,'call',side_effect=draft) as call:
            result=self.router.worker(task['goal'],ident)
        self.assertEqual(call.call_count,2)
        self.assertEqual(call.call_args_list[0].args[1]['project']['files']['api.mjs'],'previous implementation')
        self.assertNotIn('api.test.mjs',call.call_args_list[0].args[1]['project']['files'])
        self.assertEqual(call.call_args_list[1].args[1]['project']['files']['api.test.mjs'],'previous tests')
        self.assertEqual([a['path'] for a in result['actions']],contract['paths'])
        self.assertEqual(result['checks'],checks)
        self.assertEqual(call.call_args_list[1].args[1]['project']['files']['api.mjs'],'export const value=1;')
        self.assertEqual(self.store.task(ident)['contract'],contract)

    def test_file_retry_cannot_return_actions_for_another_file(self):
        ident=self.store.create('two files')
        task=self.store.task(ident);task['contract']={'paths':['a.txt','b.txt'],
            'checks':[{'kind':'text_equals','path':p,'expected':'x'} for p in ['a.txt','b.txt']],'requirements':[]}
        self.store.save(task);self.store.event(ident,'local_result',{'role':'worker','done_reason':'length'})
        response={'summary':'wrong','actions':[{'kind':'write','path':'b.txt','text':'x'}],'checks':[]}
        with patch.object(self.router,'call',return_value=response):
            with self.assertRaises(Blocked):self.router.worker('two files',ident)

    def test_focused_generation_wraps_only_complete_source_in_approved_action(self):
        from nexus.local import call
        contract={'paths':['api.mjs'],'checks':[{'kind':'node_syntax','path':'api.mjs'}],'requirements':[]}
        content={'goal':'client and tests','file_focus':'api.mjs','accepted_contract':contract}
        answer=dict(self.answer,message={'content':json.dumps({'text':'export const value=1;'})})
        with patch('nexus.local.request',side_effect=[self.meta,answer]) as post:
            result=call(self.store,{},'worker',content,'t')
        self.assertEqual(result['actions'],[{'kind':'write','path':'api.mjs','text':'export const value=1;'}])
        self.assertEqual(result['checks'],contract['checks'])
        self.assertEqual(post.call_args.args[1]['format'],{'type':'object',
            'properties':{'text':{'type':'string'}},'required':['text'],'additionalProperties':False})
        self.assertIn('Target file: "api.mjs"',post.call_args.args[1]['messages'][0]['content'])
        for invalid in ({'text':None},{'text':'x','actions':[]},{'text':'x','path':'other.mjs'}):
            with patch('nexus.local.request',side_effect=[self.meta,dict(answer,message={'content':json.dumps(invalid)})]):
                with self.assertRaises(Blocked):call(self.store,{},'worker',content,'invalid'+str(invalid))

    def test_complete_code_fence_is_presentation_only_but_exact_text_is_preserved(self):
        from nexus.local import call
        source="```javascript\nexport const value=1;\n```"
        answer=dict(self.answer,message={'content':json.dumps({'text':source})})
        for kind,expected in [('node_syntax','export const value=1;\n'),('text_equals',source)]:
            content={'file_focus':'api.mjs','accepted_contract':{'paths':['api.mjs'],
                'checks':[{'kind':kind,'path':'api.mjs'}]}}
            with patch('nexus.local.request',side_effect=[self.meta,answer]):
                result=call(self.store,{},'worker',content,kind)
            self.assertEqual(result['actions'][0]['text'],expected)

    def test_office_retry_keeps_trusted_api_reference_and_approved_contract(self):
        ident=self.store.create('office api')
        task=self.store.task(ident)
        task['contract']={'paths':['api.mjs','api.test.mjs'],
            'checks':[{'kind':'node_syntax','path':'api.mjs'},{'kind':'node_test','path':'api.test.mjs'}],
            'requirements':[{'id':'CH02-05','text':'actual API'}]}
        self.store.save(task);self.store.event(ident,'local_result',{'role':'worker','done_reason':'length'})
        def draft(role,content,task_id):
            return {'actions':[{'kind':'write','path':content['file_focus'],'text':'export {};'}]}
        with patch.object(self.router,'call',side_effect=draft) as call:
            result=self.router.worker(task['goal'],ident)
        from nexus.state import digest
        for invocation in call.call_args_list:
            ref=invocation.args[1]['development_reference']
            self.assertEqual(ref['sha256'],digest(ref['text']))
            self.assertIn('GET /v1/events?after=0&limit=100',ref['text'])
            self.assertIn('next_cursor',ref['text'])
        self.assertEqual(result['checks'],task['contract']['checks'])
        self.assertEqual(self.store.task(ident)['contract'],task['contract'])
        with patch.object(self.router,'call',return_value={'status':'PASS','reason':'fixture'}) as review:
            self.router.critic({'accepted_requirements':task['contract']['requirements']},ident)
        self.assertEqual(review.call_args.args[1]['development_reference'],ref)


    def test_large_project_input_splits_before_request_and_keeps_sibling_dependencies(self):
        from nexus.state import canonical
        ident=self.store.create('office/index.html, office/scene.mjs, office/checks.mjs 작성')
        task=self.store.task(ident)
        paths=['office/checks.mjs','office/index.html','office/scene.mjs']
        checks=[{'kind':'node_test','path':paths[0]},{'kind':'web_build','path':paths[1]},
                {'kind':'node_syntax','path':paths[2]}]
        task['contract']={'paths':paths,'checks':checks,'requirements':[]};self.store.save(task)
        self.router.context_reader=lambda goal:{'files':{'office/api.mjs':'x'*9000,'office/state.mjs':'state',
                                                         'unrelated.txt':'omit'}}
        def draft(role,content,task_id):
            self.assertIn('file_focus',content)
            self.assertLessEqual(len(canonical(content).encode()),16384)
            if content['file_focus']=='office/scene.mjs':
                self.assertIn('office/api.mjs',content['project']['files'])
                self.assertIn('office/state.mjs',content['project']['files'])
            if content['file_focus']=='office/checks.mjs':
                self.assertIn('office/scene.mjs',content['project']['files'])
                self.assertNotIn('office/index.html',content['project']['files'])
            self.assertNotIn('unrelated.txt',content['project']['files'])
            return {'actions':[{'kind':'write','path':content['file_focus'],'text':'source'}]}
        with patch.object(self.router,'call',side_effect=draft) as call:
            result=self.router.worker(task['goal'],ident)
        self.assertEqual(call.call_count,3)
        self.assertEqual(result['checks'],checks)
        self.assertEqual(result['actions'][-1]['path'],'office/checks.mjs')
        self.assertEqual(self.store.task(ident)['contract'],task['contract'])

    def test_python_test_contract_uses_per_file_focused_generation(self):
        ident=self.store.create('file_sorter.py, test_file_sorter.py 작성')
        task=self.store.task(ident)
        paths=['file_sorter.py','test_file_sorter.py']
        checks=[{'kind':'python_syntax','path':'file_sorter.py'},
                {'kind':'python_test','path':'test_file_sorter.py'}]
        task['contract']={'paths':paths,'checks':checks,'requirements':[]};self.store.save(task)
        order=[]
        def draft(role,content,task_id):
            self.assertEqual(role,'worker')
            self.assertIn('file_focus',content)
            order.append(content['file_focus'])
            if content['file_focus']=='test_file_sorter.py':
                self.assertIn('file_sorter.py',content['project']['files'])
                self.assertEqual(content['accepted_contract']['checks'],
                                 [{'kind':'python_test','path':'test_file_sorter.py'}])
            else:
                self.assertNotIn('test_file_sorter.py',content['project']['files'])
            return {'actions':[{'kind':'write','path':content['file_focus'],'text':'source'}]}
        with patch.object(self.router,'call',side_effect=draft) as call:
            result=self.router.worker(task['goal'],ident)
        self.assertEqual(order,paths)
        self.assertEqual(call.call_count,2)
        self.assertEqual(result['checks'],checks)
        self.assertEqual([a['path'] for a in result['actions']],paths)
        from nexus.local import call_limit
        self.assertEqual(call_limit(self.store,ident),6)

    def test_markdown_fence_is_stripped_from_generated_source_only(self):
        from nexus.models import _normalize_plan, _strip_worker_fence
        fenced='```python\nimport unittest\n```\n'
        self.assertEqual(_strip_worker_fence('test_x.py',fenced),'import unittest\n')
        self.assertEqual(_strip_worker_fence('notes.md',fenced),fenced)
        plan={'actions':[{'kind':'write','path':'a.mjs','text':'```js\nexport const a=1;\n```'}]}
        self.assertEqual(_normalize_plan(plan)['actions'][0]['text'],'export const a=1;\n')

    def test_input_split_budget_is_persisted_and_bounded(self):
        from nexus.local import call,call_limit
        ident=self.store.create('three files');task=self.store.task(ident)
        task['contract']={'paths':['a','b','c']};self.store.save(task)
        self.assertEqual(call_limit(self.store,ident),4)
        self.store.event(ident,'input_split',{'bytes':9000})
        self.assertEqual(call_limit(self.store,ident),8)
        for _ in range(8):self.store.event(ident,'local_start',{})
        with patch('nexus.local.request') as post:
            with self.assertRaisesRegex(Blocked,'8회'):call(self.store,{},'worker',{},ident)
            post.assert_not_called()

    def test_registered_office_ui_recovery_has_hard_twelve_call_limit(self):
        from nexus.local import call,call_limit
        ident=self.store.create('scene');task=self.store.task(ident)
        task.update(step_id='office_scene',contract={'paths':['office/scene.mjs','office/index.html','office/scene.test.mjs']})
        self.store.save(task);self.store.event(ident,'input_split',{'reason':'multi_file_ui'})
        self.assertEqual(call_limit(self.store,ident),12)
        for _ in range(12):self.store.event(ident,'local_start',{})
        with patch('nexus.local.request') as post:
            with self.assertRaisesRegex(Blocked,'12회'):call(self.store,{},'worker',{},ident)
            post.assert_not_called()

    def test_api_client_reference_does_not_override_other_office_steps(self):
        ident=self.store.create('office scene')
        task=self.store.task(ident)
        task['contract']={'paths':['office/scene.mjs'],'checks':[],
            'requirements':[{'id':'CH02-03','text':'pixel office'}, {'id':'CH02-06','text':'selection'}]}
        self.store.save(task)
        with patch.object(self.router,'call',return_value={}) as call:
            self.router.worker(task['goal'],ident)
        self.assertNotIn('development_reference',call.call_args.args[1])
        with patch.object(self.router,'call',return_value={}) as call:
            self.router.critic({'accepted_requirements':task['contract']['requirements']},ident)
        self.assertNotIn('development_reference',call.call_args.args[1])

    def test_small_repair_includes_actual_failed_source(self):
        ident=self.store.create('repair scene')
        task=self.store.task(ident)
        task['draft_plan']={'actions':[{'kind':'write','path':'scene.mjs','text':'failed implementation'},
                                      {'kind':'write','path':'scene.test.mjs','text':'unregistered tests'}]}
        self.store.save(task)
        self.router.context_reader=lambda goal:{'files':{'scene.mjs':'old workspace version'}}
        with patch.object(self.router,'call',return_value={}) as call:
            self.router.worker(task['goal'],ident)
        self.assertEqual(call.call_args.args[1]['project']['files']['scene.mjs'],'failed implementation')
        self.assertEqual(call.call_args.args[1]['project']['files']['scene.test.mjs'],'unregistered tests')


if __name__ == '__main__': unittest.main()
