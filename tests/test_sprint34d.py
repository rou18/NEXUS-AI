"""SPRINT 34D: embed cards, channel formats, Korean translation and dedupe."""
import hashlib
import json
import re
import tempfile
import time
import unittest
from pathlib import Path

from nexus import discord_cards as cards
from nexus import translations
from nexus.discord_bot import AccessPolicy, Bot, BufferTransport, Relay
from nexus.discord_ops import DiscordOps, MockTransport
from nexus.organization import ensure_schema
from nexus.state import Store
from nexus.task_board import Board


class CardTest(unittest.TestCase):
    def test_every_state_has_the_approved_colour(self):
        expected = {'대기': 0x95A5A6, '계획': 0x9B59B6, '작업 중': 0x3498DB,
                    '검수': 0x1ABC9C, '승인 대기': 0xE67E22,
                    '차단': 0xE74C3C, '완료': 0x2ECC71}
        for state, color in expected.items():
            self.assertEqual(cards.color_of(state), color)
        self.assertEqual(cards.state_of('계획중'), '계획')
        self.assertEqual(cards.state_of('작업중'), '작업 중')
        self.assertEqual(cards.state_of('검토중'), '검수')
        self.assertEqual(cards.state_of('대기', approval_pending=True), '승인 대기')

    def test_task_card_separates_the_required_fields(self):
        task = {'id': 7, 'title': '블로그 초안', 'team': 'blog',
                'status': '작업중', 'detail': '설명', 'priority': '보통'}
        execution = {'steps': [
            {'id': 'research', 'owner': 'T3-2', 'purpose': '자료 조사',
             'status': 'COMPLETED'},
            {'id': 'write', 'owner': 'T3-3', 'purpose': '원고 작성',
             'status': 'RUNNING'},
            {'id': 'seo', 'owner': 'T3-4', 'purpose': 'SEO 정리',
             'status': 'PENDING'}]}
        embed = cards.task_embed(task, execution, now=time.time())
        names = [row['name'] for row in embed['fields']]
        for name in ('업무 번호', '담당 부서', '담당 직원', '업무 상태',
                     '현재 단계', '다음 단계', '보고 시간'):
            self.assertIn(name, names)
        values = {row['name']: row['value'] for row in embed['fields']}
        self.assertEqual(values['업무 번호'], '#7')
        self.assertEqual(values['담당 부서'], '블로그팀')
        self.assertIn('T3-3', values['담당 직원'])
        self.assertEqual(values['현재 단계'], '원고 작성')
        self.assertEqual(values['다음 단계'], 'SEO 정리')
        self.assertEqual(embed['color'], cards.COLORS['작업 중'])

    def test_missing_records_are_not_invented(self):
        embed = cards.task_embed({'id': 1, 'title': '제목', 'team': 'dev',
                                  'status': '대기'}, {}, now=time.time())
        values = {row['name']: row['value'] for row in embed['fields']}
        self.assertEqual(values['담당 직원'], '기록 없음')
        self.assertEqual(values['현재 단계'], '기록 없음')
        self.assertEqual(values['다음 단계'], '기록 없음')
        self.assertEqual(embed['color'], cards.COLORS['대기'])

    def test_approval_card_has_buttons_and_no_auto_approval(self):
        embed = cards.approval_embed(
            {'id': 'abc12345', 'task': 3},
            {'id': 3, 'title': '점검', 'team': 'dev', 'status': '작업중'},
            {}, kind='blog_publish', now=time.time())
        values = {row['name']: row['value'] for row in embed['fields']}
        self.assertEqual(values['승인 사유'], 'blog_publish')
        self.assertEqual(values['위험 요소'], '저장된 위험 요소 없음')
        self.assertIn('자동 승인', embed['footer']['text'])
        self.assertEqual(embed['color'], cards.COLORS['승인 대기'])
        components = cards.approval_components('abc12345')
        ids = [item['custom_id'] for item in components[0]['components']]
        self.assertEqual(ids, ['nexus:approve:abc12345', 'nexus:reject:abc12345'])

    def test_result_error_and_status_cards(self):
        result = cards.result_embed(
            {'id': 4, 'title': '납품'}, {'qa': {'approved': True}},
            report={'files': [{'path': 'a.py', 'match': True}], 'missing': []},
            translations=[{'source': 'README.md', 'target': 'README.ko.md', 'ok': True}],
            now=time.time())
        values = {row['name']: row['value'] for row in result['fields']}
        self.assertIn('QA 통과', values['QA 결과'])
        self.assertIn('사람 최종 승인 대기', values['검토 상태'])
        self.assertIn('README.ko.md', values['한국어 번역'])

        error = cards.error_embed('t4_youtube_review_rejected',
                                  {'reasons': ['scene too short']},
                                  task={'id': 2}, note='장면 길이 미달',
                                  now=time.time())
        names = [row['name'] for row in error['fields']]
        self.assertIn('오류 원인', names)
        self.assertIn('재개 조건', names)
        self.assertIn('한국어 설명', names)
        self.assertIn('원문 보존', names)

        system = cards.system_embed([('ollama', True, ''), ('docker', False, 'down')],
                                    {'total': 1}, pending=1, transport='discord',
                                    now=time.time())
        text = json.dumps(system, ensure_ascii=False)
        self.assertIn('확인 필요', text)
        self.assertEqual(system['color'], cards.COLORS['차단'])


class OpsCardTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.board.close)
        self.store = Store(self.root / 'state')
        self.addCleanup(self.store.close)
        ensure_schema(self.store)
        self.transport = MockTransport()
        self.ops = DiscordOps(self.board, self.store, self.transport,
                              self.root / 'work',
                              probes={'ollama': lambda: True})

    def test_receipt_reply_carries_an_embed_card(self):
        answer = self.ops.handle('업무지시 blog | 초안 | 설명 | 높음',
                                 message_id='m1', channel='대표-업무지시')
        self.assertTrue(answer['ok'])
        row = self.transport.latest()
        self.assertEqual(len(row['embeds']), 1)
        self.assertIn('업무 접수', row['embeds'][0]['title'])
        fields = {item['name']: item['value'] for item in row['embeds'][0]['fields']}
        self.assertEqual(fields['업무 번호'], '#1')
        self.assertEqual(fields['우선순위'], '높음')

    def test_approval_request_posts_card_with_buttons(self):
        self.ops.handle('업무접수 dev | 점검 | 설명', message_id='m1')
        answer = self.ops.handle('승인요청 1 local_app_delivery')
        approval = answer['data']['approval']
        row = self.transport.latest()
        self.assertEqual(row['embeds'][0]['color'], cards.COLORS['승인 대기'])
        custom = [item['custom_id'] for item in row['components'][0]['components']]
        self.assertIn(f'nexus:approve:{approval}', custom)
        self.assertIn(f'nexus:reject:{approval}', custom)

    def test_query_progress_and_system_replies_use_embeds(self):
        self.ops.handle('업무접수 dev | 점검 | 설명', message_id='m1')
        for command in ('업무조회 1', '진행현황', '시스템상태'):
            answer = self.ops.handle(command)
            self.assertTrue(answer['ok'], command)
            self.assertTrue(self.transport.latest()['embeds'], command)


class RelayCardTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.board.close)
        self.store = Store(self.root / 'state')
        self.addCleanup(self.store.close)
        ensure_schema(self.store)
        self.transport = MockTransport()
        self.ops = DiscordOps(self.board, self.store, self.transport,
                              self.root / 'work')
        self.state_path = self.root / 'relay.json'

    def _relay(self):
        return Relay(self.ops, self.store, self.board, self.transport,
                     state_path=self.state_path)

    def test_state_change_updates_the_same_card(self):
        relay = self._relay()
        relay.poll()
        self.ops.handle('업무접수 dev | 점검 | 설명', message_id='m1')
        relay.poll()
        before = len(self.transport.messages)
        self.board.patch(1, {'status': '검토중'})
        self.assertGreaterEqual(relay.poll(), 1)
        self.assertEqual(len(self.transport.messages), before)
        card = self.transport.latest()
        self.assertEqual(card['channel'], '실시간-업무현황')
        self.assertIn('#1', card['text'])
        self.assertTrue(card.get('updated'))

    def test_command_task_gets_no_second_receipt(self):
        relay = self._relay()
        relay.poll()
        self.ops.handle('업무접수 dev | 점검 | 설명', message_id='m1')
        relay.poll()
        channels = [row['channel'] for row in self.transport.messages]
        self.assertNotIn('대표-업무지시', channels)

    def test_task_created_elsewhere_gets_a_receipt_card(self):
        relay = self._relay()
        relay.poll()
        self.board.register({'title': '웹에서 만든 업무', 'detail': '',
                             'team': 'blog', 'status': '대기', 'priority': '보통'},
                            'web-1', 'web')
        relay.poll()
        channels = [row['channel'] for row in self.transport.messages]
        self.assertIn('대표-업무지시', channels)
        receipt = next(row for row in self.transport.messages
                       if row['channel'] == '대표-업무지시')
        self.assertIn('업무 접수', receipt['embeds'][0]['title'])

    def test_approval_event_posts_one_card_with_buttons(self):
        relay = self._relay()
        relay.poll()
        self.ops.handle('업무접수 dev | 점검 | 설명', message_id='m1')
        approval = self.store.request_approval('1', {'kind': 'blog_publish'})
        relay.poll()
        rows = [row for row in self.transport.messages if row['channel'] == '승인요청']
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]['components'])
        self.store.event('1', 'approval_requested',
                         {'id': approval, 'kind': 'blog_publish'})
        relay.poll()
        rows = [row for row in self.transport.messages if row['channel'] == '승인요청']
        self.assertEqual(len(rows), 1)

    def test_restart_does_not_repost_cards(self):
        relay = self._relay()
        relay.poll()
        self.ops.handle('업무접수 dev | 점검 | 설명', message_id='m1')
        relay.poll()
        count = len(self.transport.messages)
        restarted = self._relay()
        self.assertEqual(restarted.poll(), 0)
        self.assertEqual(len(self.transport.messages), count)


class FakeRest:
    def __init__(self):
        self.responses = []
        self.messages = []
        self.edits = []
        self.results = []

    def interaction_response(self, interaction_id, token, payload):
        self.responses.append(payload)

    def edit_interaction_response(self, application_id, token, payload):
        self.results.append({'application_id': application_id,
                             'token': token, 'payload': payload})

    def send_message(self, channel_id, content, files=None, **kwargs):
        self.messages.append((channel_id, content, files))

    def edit_message(self, channel_id, message_id, content=None, *, embeds=None,
                     components=None):
        self.edits.append({'channel': channel_id, 'id': message_id,
                           'embeds': embeds, 'components': components})


class ButtonTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.board.close)
        self.store = Store(self.root / 'state')
        self.addCleanup(self.store.close)
        ensure_schema(self.store)
        self.config = {'guild_id': 'g1', 'manager_ids': ['7'],
                       'channels': {'승인요청': {'id': '100'},
                                    '대표-업무지시': {'id': '101'},
                                    '보안-감사기록': {'id': '999'}}}
        self.rest = FakeRest()
        self.ops = DiscordOps(self.board, self.store, MockTransport(),
                              self.root / 'work')
        self.bot = Bot(self.ops, self.rest, self.config,
                       policy=AccessPolicy('g1', ['7'], ['100', '101']),
                       logger=lambda _text: None)
        self.ops.handle('업무접수 dev | 점검 | 설명', message_id='m1')
        self.approval = self.ops.handle('승인요청 1 blog_publish')['data']['approval']

    def _component(self, kind='approve', user='7', channel='100'):
        return {'id': 'i9', 'token': 'tok', 'guild_id': 'g1',
                'application_id': 'app1',
                'channel_id': channel, 'member': {'user': {'id': user}},
                'data': {'component_type': 2,
                         'custom_id': f'nexus:{kind}:{self.approval}',
                         'message': {'id': 'm-1',
                                     'embeds': [{'title': '승인 요청',
                                                 'fields': []}]}}}

    def test_manager_button_approves_one_request_and_updates_card(self):
        answer = self.bot.handle_component(self._component(), self._component()['data'])
        self.assertTrue(answer['ok'], answer)
        row = self.store.db.execute('SELECT used, expires FROM approvals WHERE id=?',
                                    (self.approval,)).fetchone()
        self.assertGreater(row['expires'], time.time())
        self.assertEqual(row['used'], 0)
        self.assertEqual(self.rest.responses[0]['type'], 5)
        self.assertEqual(self.rest.responses[0]['data']['flags'], 64)
        self.assertNotIn('components', self.rest.results[0]['payload'])
        self.assertIn('승인 완료', self.rest.results[0]['payload']['content'])
        self.assertEqual(self.rest.edits[0]['components'], [])
        self.assertIn('처리 결과',
                      [field['name'] for field in self.rest.edits[0]['embeds'][0]['fields']])

    def test_other_user_button_is_refused_and_audited(self):
        data = self._component(user='8')['data']
        answer = self.bot.handle_component(self._component(user='8'), data)
        self.assertFalse(answer['ok'])
        row = self.store.db.execute('SELECT expires FROM approvals WHERE id=?',
                                    (self.approval,)).fetchone()
        self.assertEqual(row['expires'], 0)
        self.assertEqual(self.rest.messages[0][0], '999')

    def test_used_approval_button_is_refused(self):
        self.bot.handle_component(self._component(), self._component()['data'])
        self.ops.handle(f'승인 {self.approval} 1')
        again = self.bot.handle_component(self._component(), self._component()['data'])
        self.assertFalse(again['ok'])
        self.assertIn('이미 처리', self.rest.results[-1]['payload']['content'])

    def test_reject_button_consumes_the_request(self):
        data = self._component(kind='reject')['data']
        answer = self.bot.handle_component(self._component(kind='reject'), data)
        self.assertTrue(answer['ok'], answer)
        row = self.store.db.execute('SELECT used FROM approvals WHERE id=?',
                                    (self.approval,)).fetchone()
        self.assertEqual(row['used'], 1)


EN_SOURCE = """# Analyzer

Run `python analyzer.py PATH` on any folder. Exit code 2 means a bad path.

```bash
python analyzer.py . --format json
```

It reports 12 fields per extension.
"""

KO_REPLY = """# 분석기

`python analyzer.py PATH` 를 폴더에 실행하세요. 종료 코드 2는 잘못된 경로입니다.

```bash
python analyzer.py . --format json
```

확장자마다 12개 필드를 보고합니다.
"""


def fake_chat(prompt, *, model):
    """Keep the protected tokens where the prompt placed them."""
    tokens = re.findall(r'⟦[A-Z]+\d+⟧', prompt)
    return KO_REPLY + '\n' + ' '.join(tokens)


class TranslationTest(unittest.TestCase):
    def test_english_detection(self):
        self.assertTrue(translations.looks_english(EN_SOURCE))
        self.assertFalse(translations.looks_english('# 제목\n\n한국어 본문입니다.'))

    def test_structural_qa_catches_missing_code_and_numbers(self):
        self.assertTrue(translations.qa_translation(EN_SOURCE, KO_REPLY)['ok'])
        broken = KO_REPLY.replace('```bash\npython analyzer.py . --format json\n```', '')
        qa = translations.qa_translation(EN_SOURCE, broken)
        self.assertFalse(qa['ok'])
        self.assertTrue(any('코드 블록' in issue for issue in qa['issues']))
        missing = translations.qa_translation(EN_SOURCE, KO_REPLY.replace('12', '열'))
        self.assertFalse(missing['ok'])
        self.assertTrue(any('수치' in issue for issue in missing['issues']))

    def test_translate_document_writes_korean_copy_and_hashes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'README.md'
            path.write_text(EN_SOURCE, encoding='utf-8')
            record = translations.translate_document(path, chat=fake_chat)
            target = Path(folder) / 'README.ko.md'
            self.assertTrue(target.is_file())
            self.assertTrue(record['ok'])
            self.assertEqual(record['target'], 'README.ko.md')
            self.assertEqual(record['source_sha256'],
                             hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(record['target_sha256'],
                             hashlib.sha256(target.read_bytes()).hexdigest())
            self.assertTrue(record['qa']['ok'])

    def test_existing_korean_copy_is_reused_without_calling_the_model(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'README.md'
            path.write_text(EN_SOURCE, encoding='utf-8')
            first = translations.translate_document(path, chat=fake_chat)

            def explode(prompt, model):
                raise AssertionError('model must not be called again')

            second = translations.translate_document(path, chat=explode)
            self.assertTrue(second['reused'])
            self.assertEqual(first['target_sha256'], second['target_sha256'])

    def test_failed_translation_is_reported_not_written(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'README.md'
            path.write_text(EN_SOURCE, encoding='utf-8')
            with self.assertRaises(translations.TranslationError):
                translations.translate_document(
                    path, chat=lambda prompt, model: '# 분석기\n\n번역만 하였습니다.\n')
            self.assertFalse((Path(folder) / 'README.ko.md').exists())

    def test_outer_markdown_fence_is_kept_and_inner_prose_translated(self):
        wrapped = '```markdown\n' + EN_SOURCE + '```'
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'README.md'
            path.write_text(wrapped, encoding='utf-8')
            record = translations.translate_document(path, chat=fake_chat)
            self.assertTrue(record['ok'], record)
            target = (Path(folder) / 'README.ko.md').read_text(encoding='utf-8')
            self.assertTrue(target.startswith('```markdown'))
            self.assertIn('분석기', target)
            self.assertIn('python analyzer.py . --format json', target)

    def test_korean_source_is_skipped(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'README.md'
            path.write_text('# 제목\n\n한국어 문서입니다.\n', encoding='utf-8')
            record = translations.translate_document(path)
            self.assertTrue(record['skipped'])
            self.assertFalse((Path(folder) / 'README.ko.md').exists())

    def test_english_error_note_is_added_without_changing_original(self):
        self.assertIn('차단', translations.error_note('BLOCKED'))
        self.assertEqual(translations.error_note('자유 문장'), '')


class ReportTranslationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.board = Board(self.root / 'board.db')
        self.addCleanup(self.board.close)
        self.store = Store(self.root / 'state')
        self.addCleanup(self.store.close)
        ensure_schema(self.store)
        self.workspace = self.root / 'work'
        (self.workspace / 'proj').mkdir(parents=True)
        (self.workspace / 'proj' / 'README.md').write_text(EN_SOURCE, encoding='utf-8')
        self.digest = hashlib.sha256(
            (self.workspace / 'proj' / 'README.md').read_bytes()).hexdigest()
        self.transport = MockTransport()
        self.board.register({'title': '납품', 'detail': '', 'team': 'dev',
                             'status': '대기', 'priority': '보통'}, 'k1', 'f1')
        with self.board.db:
            self.board.db.execute(
                'UPDATE execution SET files=?, hashes=?, engine_status=?, qa=? WHERE task=?',
                (json.dumps(['proj/README.md']),
                 json.dumps({'proj/README.md': self.digest}),
                 'REVIEW_REQUIRED', json.dumps({'approved': True}), 1))

    def _translator(self, path, **_kwargs):
        target = path.with_name('README.ko.md')
        target.write_text(KO_REPLY, encoding='utf-8')
        return {'source': path.name, 'target': 'README.ko.md',
                'target_path': str(target.resolve()),
                'source_sha256': self.digest,
                'target_sha256': hashlib.sha256(KO_REPLY.encode()).hexdigest(),
                'ok': True, 'qa': {'ok': True, 'issues': []}}

    def test_report_attaches_korean_copy_and_reports_hashes(self):
        ops = DiscordOps(self.board, self.store, self.transport,
                         self.workspace, translator=self._translator)
        answer = ops.handle('결과보고 1', channel='최종-결과보고')
        self.assertTrue(answer['ok'], answer['text'])
        self.assertIn('번역 proj/README.md → proj/README.ko.md', answer['text'])
        names = [Path(item).name for item in self.transport.latest()['attachments']]
        self.assertIn('README.ko.md', names)
        embed = self.transport.latest()['embeds'][0]
        values = {row['name']: row['value'] for row in embed['fields']}
        self.assertIn('README.ko.md', values['한국어 번역'])

    def test_translation_failure_marks_the_report_failed(self):
        def broken(path, **_kwargs):
            raise translations.TranslationError('로컬 번역 응답이 비어 있습니다')
        ops = DiscordOps(self.board, self.store, self.transport,
                         self.workspace, translator=broken)
        answer = ops.handle('결과보고 1')
        self.assertFalse(answer['ok'])
        self.assertIn('번역 실패', answer['text'])
        self.assertTrue(answer['data']['translation_failed'])

    def test_translated_copy_is_not_attached_twice(self):
        ko = self.workspace / 'proj' / 'README.ko.md'
        ko.write_text(KO_REPLY, encoding='utf-8')
        with self.board.db:
            self.board.db.execute(
                'UPDATE execution SET files=? WHERE task=?',
                (json.dumps(['proj/README.md', 'proj/README.ko.md']), 1))
        ops = DiscordOps(self.board, self.store, self.transport,
                         self.workspace, translator=self._translator)
        answer = ops.handle('결과보고 1')
        names = [Path(item).name for item in self.transport.latest()['attachments']]
        self.assertEqual(names.count('README.ko.md'), 1, names)
        self.assertEqual(sorted(names), ['README.ko.md', 'README.md'])
        self.assertTrue(answer['ok'], answer['text'])

    def test_identical_report_does_not_duplicate_attachments(self):
        ops = DiscordOps(self.board, self.store, self.transport,
                         self.workspace, translator=self._translator)
        ops.handle('결과보고 1')
        first = len(self.transport.latest()['attachments'])
        ops.handle('결과보고 1')
        self.assertGreater(first, 0)
        self.assertEqual(self.transport.latest()['attachments'], [])
        self.assertIn('첨부를 생략', self.transport.latest()['text'])


if __name__ == '__main__':
    unittest.main()
