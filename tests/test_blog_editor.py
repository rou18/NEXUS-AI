"""실제 WordPress 편집기 제어·승인 게시 계층 테스트 (드라이버는 고정 응답)."""
import base64
import hashlib
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from nexus import blog_editor
from nexus.state import Blocked, Store

URL = ('https://playground.wordpress.net/'
       '?url=/wp-admin/post-new.php&mode=seamless&login=yes')
CONFIG = {'url': URL, 'origin': 'https://playground.wordpress.net',
          'headless': True, 'timeout_ms': 120000,
          'publish_enabled': False, 'chrome': None,
          'expected_site_url': None, 'expected_user': None}
PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 300


BODY = ('## 소제목\n\n첫 번째 문단은 실제 편집기 검증을 위해 작성된 충분히 긴 본문 내용이며 '
        '원격 게시 본문 대조에 사용됩니다. [1]\n\n'
        '두 번째 문단도 승인된 초안과 서버가 렌더링한 본문이 같은지 확인하는 데 사용됩니다. [2]')


def _draft(root, body=BODY,
           title='실제 편집기 검증 글', project='p1', task='t1'):
    value = {'id': 'd1', 'project_id': project, 'task_id': task, 'team': 'T3',
             'agent': 'T3-4', 'platform': 'blog', 'slug': 'post-aaaaaaaaaaaa',
             'title': title, 'meta_description': '검증용 메타 설명입니다.',
             'body': body, 'tags': ['검증', '출처'], 'status': 'DRAFT_NOT_PUBLISHED',
             'requires_human_approval': True, 'publish_control': 'disabled',
             'created_at': 1.0}
    path = root / 'publish/post-aaaaaaaaaaaa.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    return value, 'publish/post-aaaaaaaaaaaa.json'


def _publish_intent(store, task='t1'):
    return [row for row in store.publish_intents(task)
            if row['kind'] == 'blog_publish'][0]


def _observed(draft, action, *, publish=False):
    content = blog_editor._blocks(draft['body'])
    plain = draft['body'].replace('## ', '').replace('\n', ' ')
    value = {
        'stages': ['chrome-ready', 'editor-frame', 'editor-store', 'target-verified',
                   'typing', 'filled'],
        'ok': True, 'action': 'publish' if publish else 'fill', 'editor_url': URL,
        'editor_origin': 'https://playground.wordpress.net',
        'site': {'url': 'https://playground.wordpress.net', 'title': 'Playground'},
        'user': {'id': 1, 'name': 'admin', 'slug': 'admin'},
        'pre_publish_post_id': 11,
        'content_sha256': hashlib.sha256(content.encode()).hexdigest(),
        'filled': {'title': draft['title'], 'content': content, 'blocks': 3,
                   'dirty': True, 'status': 'auto-draft'},
        'publish_clicked': publish,
        'screenshots': {'filled_base64': base64.b64encode(PNG).decode(),
                        'filled_sha256': hashlib.sha256(PNG).hexdigest()},
    }
    if publish:
        value['post'] = {'id': 11, 'status': 'publish',
                         'link': 'https://wpsandbox.wordpress.net/post/1',
                         'title': draft['title']}
        value['front'] = {'url': 'https://wpsandbox.wordpress.net/post/1',
                          'title': draft['title'],
                          'text': draft['title'] + ' 본문 ' + plain}
        value['screenshots']['published_base64'] = base64.b64encode(PNG).decode()
        value['screenshots']['front_base64'] = base64.b64encode(PNG).decode()
    return value


class EditorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / 'state')
        self.work = Path(self.temp.name) / 'work'
        self.work.mkdir()
        self.draft, self.draft_path = _draft(self.work)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_fill_writes_real_editor_and_stops_with_approval_request(self):
        action = blog_editor._action('p1', 't1', self.draft_path, 'a' * 64,
                                     URL, self.draft)
        observed = _observed(self.draft, action)
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver', return_value=observed) as driver:
            evidence = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        self.assertEqual(evidence['status'], 'EDITOR_FILLED_NOT_PUBLISHED')
        self.assertFalse(evidence['publish_clicked'])
        self.assertEqual(driver.call_args.args[2]['kind'], 'blog_publish')
        self.assertFalse(driver.call_args.kwargs['publish'])
        self.assertEqual(evidence['title_readback'], self.draft['title'])
        self.assertTrue(Path(evidence['screenshots'][0]['path']).is_file())
        row = self.store.db.execute('SELECT * FROM approvals WHERE id=?',
                                    (evidence['approval_id'],)).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row['task'], 't1')
        self.assertEqual(row['used'], 0)
        self.assertEqual(len(evidence['approval_hash']), 64)

    def test_publish_requires_and_consumes_exact_human_approval(self):
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)) as driver:
            filled = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        with self.assertRaises(Blocked):
            blog_editor.publish_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path,
                approval_id=filled['approval_id'])
        self.store.approve(filled['approval_id'])
        action = blog_editor._action('p1', 't1', self.draft_path,
                                     hashlib.sha256(
                                         (self.work / self.draft_path).read_bytes()).hexdigest(),
                                     URL, self.draft)
        published = _observed(self.draft, action, publish=True)
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver', return_value=published) as driver:
            evidence = blog_editor.publish_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path,
                approval_id=filled['approval_id'])
        self.assertEqual(evidence['status'], 'PUBLISHED')
        self.assertTrue(evidence['publish_clicked'])
        self.assertEqual(evidence['post']['status'], 'publish')
        self.assertTrue(evidence['post']['link'].startswith('https://'))
        self.assertTrue(evidence['front']['title_seen'])
        self.assertGreaterEqual(len(evidence['screenshots']), 3)
        row = self.store.db.execute('SELECT used FROM approvals WHERE id=?',
                                    (filled['approval_id'],)).fetchone()
        self.assertEqual(row['used'], 1)
        self.assertEqual(driver.call_args.args[2]['kind'], 'blog_publish')
        self.assertTrue(driver.call_args.kwargs['publish'])

    def test_unclear_publish_becomes_unknown_and_blocks_retry(self):
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)):
            filled = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        self.store.approve(filled['approval_id'], ttl=900)
        action = blog_editor._action('p1', 't1', self.draft_path,
                                     hashlib.sha256(
                                         (self.work / self.draft_path).read_bytes()).hexdigest(),
                                     URL, self.draft, config=CONFIG)
        lost = _observed(self.draft, action, publish=True)
        lost['ok'] = False
        lost['error'] = 'connection lost after publish click'
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           side_effect=blog_editor.EditorDriverError('response lost', lost)):
            with self.assertRaises(Blocked) as caught:
                blog_editor.publish_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path,
                    approval_id=filled['approval_id'])
        self.assertIn('UNKNOWN', str(caught.exception))
        intent = _publish_intent(self.store)
        self.assertEqual(intent['status'], 'UNKNOWN')
        self.assertEqual(str(intent['remote_post_id']), '11')
        row = self.store.db.execute('SELECT used, reserved FROM approvals WHERE id=?',
                                    (filled['approval_id'],)).fetchone()
        self.assertEqual((row['used'], row['reserved']), (0, 1))
        # The same approval cannot start a second external publish.
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver') as driver:
            with self.assertRaises(Blocked):
                blog_editor.publish_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path,
                    approval_id=filled['approval_id'])
        driver.assert_not_called()

    def test_recovery_verifies_remote_post_and_consumes_approval(self):
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)):
            filled = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        self.store.approve(filled['approval_id'], ttl=900)
        action = blog_editor._action('p1', 't1', self.draft_path,
                                     hashlib.sha256(
                                         (self.work / self.draft_path).read_bytes()).hexdigest(),
                                     URL, self.draft, config=CONFIG)
        lost = _observed(self.draft, action, publish=True)
        lost['ok'] = False
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           side_effect=blog_editor.EditorDriverError('response lost', lost)):
            with self.assertRaises(Blocked):
                blog_editor.publish_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path,
                    approval_id=filled['approval_id'])
        intent = _publish_intent(self.store)
        with self.assertRaises(Blocked):
            blog_editor.verify_published_intent(
                self.store, intent['id'], verifier=lambda *_: {'verified': False})
        self.assertEqual(self.store.publish_intent(intent['id'])['status'], 'UNKNOWN')
        resolved = blog_editor.verify_published_intent(
            self.store, intent['id'],
            verifier=lambda *_: {'verified': True, 'url': 'https://wpsandbox.wordpress.net/post/1',
                                 'title_seen': True, 'text_chars': 500})
        self.assertEqual(resolved['status'], 'PUBLISHED')
        row = self.store.db.execute('SELECT used, reserved FROM approvals WHERE id=?',
                                    (filled['approval_id'],)).fetchone()
        self.assertEqual((row['used'], row['reserved']), (1, 0))

    def test_concurrent_duplicate_publish_runs_driver_once(self):
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)):
            filled = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        self.store.approve(filled['approval_id'], ttl=900)
        action = blog_editor._action('p1', 't1', self.draft_path,
                                     hashlib.sha256(
                                         (self.work / self.draft_path).read_bytes()).hexdigest(),
                                     URL, self.draft, config=CONFIG)
        published = _observed(self.draft, action, publish=True)
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def driver(*_args, **_kwargs):
            calls.append(1)
            entered.set()
            release.wait(5)
            return published

        other = Store(Path(self.temp.name) / 'state')
        outcomes = []
        def attempt(store):
            try:
                outcomes.append(blog_editor.publish_editor(
                    store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path,
                    approval_id=filled['approval_id']))
            except Blocked as exc:
                outcomes.append(exc)
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver', side_effect=driver):
            first = threading.Thread(target=attempt, args=(self.store,))
            second = threading.Thread(target=attempt, args=(other,))
            first.start()
            self.assertTrue(entered.wait(5))
            second.start()
            second.join(5)
            release.set()
            first.join(5)
        other.close()
        self.assertEqual(len(calls), 1)
        self.assertEqual(sum(isinstance(row, Blocked) for row in outcomes), 1)
        self.assertEqual(sum(isinstance(row, dict) for row in outcomes), 1)

    def test_stop_before_external_publish_does_not_call_driver(self):
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)):
            filled = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        self.store.approve(filled['approval_id'], ttl=900)
        self.store.stop()
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver') as driver:
            with self.assertRaises(Blocked):
                blog_editor.publish_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path,
                    approval_id=filled['approval_id'])
        driver.assert_not_called()
        row = self.store.db.execute('SELECT used FROM approvals WHERE id=?',
                                    (filled['approval_id'],)).fetchone()
        self.assertEqual(row['used'], 0)

    def test_expired_approval_is_rejected(self):
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)):
            filled = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        with self.store.db:
            self.store.db.execute('UPDATE approvals SET expires=? WHERE id=?',
                                  (time.time() - 1, filled['approval_id']))
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver') as driver:
            with self.assertRaises(Blocked):
                blog_editor.publish_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path,
                    approval_id=filled['approval_id'])
        driver.assert_not_called()

    def test_draft_change_after_approval_invalidates_it(self):
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)):
            filled = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        self.store.approve(filled['approval_id'], ttl=900)
        changed = dict(self.draft, body='## 바뀐 본문\n\n승인 후 변경된 내용입니다.')
        (self.work / self.draft_path).write_text(
            json.dumps(changed, ensure_ascii=False), encoding='utf-8')
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver') as driver:
            with self.assertRaises(Blocked):
                blog_editor.publish_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path,
                    approval_id=filled['approval_id'])
        driver.assert_not_called()
        row = self.store.db.execute('SELECT used FROM approvals WHERE id=?',
                                    (filled['approval_id'],)).fetchone()
        self.assertEqual(row['used'], 1)

    def test_external_fill_requires_human_access_approval(self):
        external = dict(CONFIG, url='https://example.com/wp-admin/post-new.php',
                        origin='https://example.com', publish_enabled=True)
        with mock.patch('nexus.blog_editor._editor_config', return_value=external), \
                mock.patch('nexus.blog_editor._run_driver') as driver:
            with self.assertRaises(Blocked):
                blog_editor.fill_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path)
        driver.assert_not_called()
        with mock.patch('nexus.blog_editor._editor_config', return_value=external), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)):
            request = blog_editor.request_fill_access(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        self.store.approve(request['approval_id'], ttl=900)
        observed = _observed(self.draft, None)
        observed['editor_url'] = external['url']
        observed['editor_origin'] = external['origin']
        observed['site'] = {'url': external['origin'], 'title': 'Example'}
        with mock.patch('nexus.blog_editor._editor_config', return_value=external), \
                mock.patch('nexus.blog_editor._run_driver', return_value=observed):
            evidence = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path,
                approval_id=request['approval_id'])
        self.assertEqual(evidence['status'], 'EDITOR_FILLED_NOT_PUBLISHED')
        row = self.store.db.execute('SELECT used FROM approvals WHERE id=?',
                                    (request['approval_id'],)).fetchone()
        self.assertEqual(row['used'], 1)

    def test_publish_rejects_wrong_approval_and_external_default(self):
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)):
            filled = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        with self.assertRaises(Blocked):
            blog_editor.publish_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path,
                approval_id='0' * 32)
        external = dict(CONFIG, url='https://example.com/wp-admin/post-new.php')
        with mock.patch('nexus.blog_editor._editor_config', return_value=external):
            with self.assertRaises(Blocked) as caught:
                blog_editor.publish_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path,
                    approval_id=filled['approval_id'])
        self.assertIn('publish_enabled', str(caught.exception))

    def test_fill_rejects_a_draft_from_another_task(self):
        with self.assertRaises(Blocked):
            blog_editor.fill_editor(
                self.store, project_id='p1', task_id='other',
                workspace_root=self.work, draft_path=self.draft_path)

    def test_fill_rejects_driver_origin_or_account_mismatch(self):
        action = blog_editor._action('p1', 't1', self.draft_path, 'a' * 64,
                                     URL, self.draft, config=CONFIG)
        wrong_origin = _observed(self.draft, action)
        wrong_origin['editor_origin'] = 'https://evil.example'
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver', return_value=wrong_origin):
            with self.assertRaises(Blocked) as caught:
                blog_editor.fill_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path)
        self.assertIn('origin', str(caught.exception))
        # Typing already happened in that fake result, so the intent is UNKNOWN.
        fill_intent = [row for row in self.store.publish_intents('t1')
                       if row['kind'] == 'blog_editor_fill'][0]
        self.assertEqual(fill_intent['status'], 'UNKNOWN')
        other_work = Path(self.temp.name) / 'work2'
        other_work.mkdir()
        _draft(other_work, task='t2', title='다른 계정 검증 글')
        wrong_user = _observed(self.draft, action)
        wrong_user['user'] = {'id': 2, 'name': 'other', 'slug': 'other'}
        expected = dict(CONFIG, expected_user='admin')
        with mock.patch('nexus.blog_editor._editor_config', return_value=expected), \
                mock.patch('nexus.blog_editor._run_driver', return_value=wrong_user):
            with self.assertRaises(Blocked) as caught:
                blog_editor.fill_editor(
                    self.store, project_id='p1', task_id='t2',
                    workspace_root=other_work, draft_path=self.draft_path)
        self.assertIn('계정', str(caught.exception))

    def test_fill_crash_after_typing_is_unknown_and_blocks_reentry(self):
        typed = _observed(self.draft, None)
        typed['ok'] = False
        typed['stages'] = ['target-verified', 'typing', 'filled']
        typed['error'] = 'process killed while autosaving'
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           side_effect=blog_editor.EditorDriverError('killed', typed)):
            with self.assertRaises(Blocked) as caught:
                blog_editor.fill_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path)
        self.assertIn('UNKNOWN', str(caught.exception))
        intent = [row for row in self.store.publish_intents('t1')
                  if row['kind'] == 'blog_editor_fill'][0]
        self.assertEqual(intent['status'], 'UNKNOWN')
        self.assertEqual(str(intent['remote_post_id']), '11')
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver') as driver:
            with self.assertRaises(Blocked):
                blog_editor.fill_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path)
        driver.assert_not_called()

    def test_crash_before_typing_is_failed_and_retryable(self):
        untouched = _observed(self.draft, None)
        untouched['ok'] = False
        untouched['stages'] = ['chrome-ready', 'editor-frame']
        del untouched['filled']
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           side_effect=blog_editor.EditorDriverError('no editor', untouched)):
            with self.assertRaises(Blocked) as caught:
                blog_editor.fill_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path)
        self.assertNotIn('UNKNOWN', str(caught.exception))
        intent = [row for row in self.store.publish_intents('t1')
                  if row['kind'] == 'blog_editor_fill'][0]
        self.assertEqual(intent['status'], 'FAILED')
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)):
            evidence = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        self.assertEqual(evidence['status'], 'EDITOR_FILLED_NOT_PUBLISHED')

    def test_external_fill_holds_its_approval_after_a_typed_unknown(self):
        external = dict(CONFIG, url='https://example.com/wp-admin/post-new.php',
                        origin='https://example.com', publish_enabled=True)
        with mock.patch('nexus.blog_editor._editor_config', return_value=external), \
                mock.patch('nexus.blog_editor._run_driver'):
            request = blog_editor.request_fill_access(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        self.store.approve(request['approval_id'], ttl=900)
        typed = _observed(self.draft, None)
        typed['ok'] = False
        typed['stages'] = ['typing', 'filled']
        with mock.patch('nexus.blog_editor._editor_config', return_value=external), \
                mock.patch('nexus.blog_editor._run_driver',
                           side_effect=blog_editor.EditorDriverError('lost', typed)):
            with self.assertRaises(Blocked):
                blog_editor.fill_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path,
                    approval_id=request['approval_id'])
        row = self.store.db.execute('SELECT used, reserved FROM approvals WHERE id=?',
                                    (request['approval_id'],)).fetchone()
        self.assertEqual((row['used'], row['reserved']), (0, 1))

    def test_publish_panel_open_without_click_is_unknown(self):
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)):
            filled = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        self.store.approve(filled['approval_id'], ttl=900)
        observed = _observed(self.draft, None, publish=True)
        observed['ok'] = False
        observed['publish_clicked'] = False
        observed['stages'] = ['typing', 'filled', 'publish-panel-open']
        del observed['post']
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           side_effect=blog_editor.EditorDriverError('killed', observed)):
            with self.assertRaises(Blocked) as caught:
                blog_editor.publish_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path,
                    approval_id=filled['approval_id'])
        self.assertIn('UNKNOWN', str(caught.exception))
        intent = _publish_intent(self.store)
        self.assertEqual(intent['status'], 'UNKNOWN')
        self.assertEqual(str(intent['remote_post_id']), '11')

    def test_publish_rejects_rendered_body_mismatch(self):
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver',
                           return_value=_observed(self.draft, None)):
            filled = blog_editor.fill_editor(
                self.store, project_id='p1', task_id='t1',
                workspace_root=self.work, draft_path=self.draft_path)
        self.store.approve(filled['approval_id'], ttl=900)
        published = _observed(self.draft, None, publish=True)
        published['front'] = {'url': 'https://wpsandbox.wordpress.net/post/1',
                              'title': self.draft['title'], 'text': self.draft['title']}
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver', return_value=published):
            with self.assertRaises(Blocked) as caught:
                blog_editor.publish_editor(
                    self.store, project_id='p1', task_id='t1',
                    workspace_root=self.work, draft_path=self.draft_path,
                    approval_id=filled['approval_id'])
        self.assertIn('본문', str(caught.exception))
        self.assertEqual(_publish_intent(self.store)['status'], 'UNKNOWN')

    def test_restart_recovers_prepared_and_executing_intents(self):
        action = blog_editor._action('p1', 't1', self.draft_path, 'a' * 64, URL,
                                     self.draft, config=CONFIG)
        fill = blog_editor._fill_action(action)
        first = self.store.reserve_editor_intent('t1', fill)
        self.store.start_publish_intent(first['id'])
        second = self.store.reserve_editor_intent('t1', dict(fill, draft='publish/other.json'))
        progress_dir = self.store.root / 'publish-intents'
        progress_dir.mkdir(exist_ok=True)
        (progress_dir / (second['id'] + '.json')).write_text(
            json.dumps({'pre_publish_post_id': 77}), encoding='utf-8')
        recovered = blog_editor.recover_pending(self.store)
        rows = {row['intent']: row['status'] for row in recovered}
        self.assertEqual(rows[first['id']], 'UNKNOWN')
        self.assertEqual(rows[second['id']], 'UNKNOWN')
        self.assertEqual(str(self.store.publish_intent(second['id'])['remote_post_id']), '77')

    def test_recovery_refuses_an_unapproved_remote_site(self):
        action = blog_editor._action('p1', 't1', self.draft_path, 'a' * 64, URL,
                                     self.draft, config=CONFIG)
        approval = self.store.request_approval('t1', action)
        self.store.approve(approval, ttl=900)
        intent = self.store.reserve_publish_intent('t1', action, approval, min_ttl=60)
        self.store.start_publish_intent(intent['id'])
        self.store.fail_publish_intent(intent['id'], status='UNKNOWN', error='lost')
        with self.store.db:
            self.store.db.execute('UPDATE publish_intents SET remote_link=? WHERE id=?',
                                  ('https://evil.example/post/1', intent['id']))
        with mock.patch('nexus.blog_editor._editor_config', return_value=CONFIG), \
                mock.patch('nexus.blog_editor._run_driver') as driver:
            with self.assertRaises(Blocked) as caught:
                blog_editor.verify_published_intent(self.store, intent['id'])
        self.assertIn('승인된 사이트', str(caught.exception))
        driver.assert_not_called()

    def test_browser_profile_lock_blocks_a_second_browser(self):
        ready = threading.Event()
        release = threading.Event()

        def hold():
            with self.store.lock('browser.lock'):
                ready.set()
                release.wait(5)

        worker = threading.Thread(target=hold)
        worker.start()
        self.assertTrue(ready.wait(5))
        try:
            with mock.patch('nexus.blog_editor._node', return_value='node'), \
                    mock.patch('nexus.blog_editor._chrome', return_value='chrome'):
                with self.assertRaises(Blocked):
                    blog_editor._run_driver(self.store, self.draft, None, CONFIG,
                                            publish=False)
        finally:
            release.set()
            worker.join(5)

    def test_driver_uses_dedicated_profile_and_stop_deadline(self):
        action = blog_editor._action('p1', 't1', self.draft_path, 'a' * 64,
                                     URL, self.draft, config=CONFIG)
        observed_value = _observed(self.draft, action)
        captured = {}

        class Result:
            stdout = 'NEXUS_EDITOR_RESULT ' + json.dumps(observed_value)
            stderr = ''
            returncode = 0

        def fake_run(root, command, **kwargs):
            config_path = command[2]
            captured.update(json.loads(Path(config_path).read_text(encoding='utf-8')))
            self.assertTrue(kwargs.get('check_stop'))
            return Result()

        with mock.patch('nexus.blog_editor._node', return_value='node'), \
                mock.patch('nexus.blog_editor._chrome', return_value='chrome'), \
                mock.patch('nexus.cancel.run', side_effect=fake_run):
            blog_editor._run_driver(self.store, self.draft, action, CONFIG,
                                    publish=True, deadline_ms=123456789)
        self.assertEqual(captured['profile_dir'], str(self.store.root / 'chrome-profile'))
        self.assertTrue((self.store.root / 'chrome-profile').is_dir())
        self.assertEqual(captured['stop_file'], str(self.store.root / 'STOP'))
        self.assertEqual(captured['publish_deadline_ms'], 123456789)

    def test_block_markup_escapes_source_html(self):
        markup = blog_editor._blocks('## 제목\n\n본문 <script>alert(1)</script>\n\n- 하나\n- 둘')
        self.assertIn('<!-- wp:heading -->', markup)
        self.assertIn('&lt;script&gt;', markup)
        self.assertNotIn('<script>', markup)
        self.assertIn('<!-- wp:list -->', markup)
        self.assertEqual(markup.count('<!-- wp:paragraph -->'), 1)


if __name__ == '__main__':
    unittest.main()
