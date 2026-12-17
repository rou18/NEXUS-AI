"""SPRINT 34: real Discord server setup, gateway routing and safe delivery."""
import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path

from nexus.discord_bot import (AccessPolicy, Bot, Relay, slash_text)
from nexus.discord_gateway import DEFAULT_INTENTS, Gateway, GatewayError
from nexus.discord_ops import DiscordOps, MockTransport
from nexus.discord_setup import (LAYOUT, category_map, layout_channel_names,
                                 provision)
from nexus.organization import ensure_schema
from nexus.state import Blocked, Store
from nexus.task_board import Board


class FakeRest:
    """In-memory stand-in for the REST client used by provision()."""

    def __init__(self):
        self.guild_row = {'id': 'g1', 'name': '인간님의 서버',
                          'owner_id': '42', 'approximate_member_count': 6}
        self.rows = [
            {'id': 'c1', 'type': 4, 'name': '채팅 채널', 'parent_id': None, 'position': 0},
            {'id': 'c2', 'type': 4, 'name': '음성 채널', 'parent_id': None, 'position': 1},
            {'id': 'c3', 'type': 4, 'name': 'AI 작업실', 'parent_id': None, 'position': 2},
            {'id': 'c4', 'type': 0, 'name': '공지', 'parent_id': 'c3', 'topic': ''},
            {'id': 'c5', 'type': 0, 'name': '🎂', 'parent_id': None, 'topic': ''},
        ]
        self.next_id = 1000
        self.calls = []

    def guild(self, guild_id):
        return dict(self.guild_row)

    def me(self):
        return {'id': '999', 'username': 'NEXUS 대표'}

    def channels(self, guild_id):
        return [dict(row) for row in self.rows]

    def roles(self, guild_id):
        return [{'id': 'g1', 'name': '@everyone', 'permissions': '0'}]

    def edit_guild(self, guild_id, payload, reason=None):
        self.guild_row.update(payload)
        self.calls.append(('edit_guild', dict(payload)))
        return dict(self.guild_row)

    def create_channel(self, guild_id, payload, reason=None):
        row = {'id': str(self.next_id), 'type': payload['type'],
               'name': payload['name'], 'parent_id': payload.get('parent_id'),
               'topic': payload.get('topic', ''),
               'permission_overwrites': payload.get('permission_overwrites') or []}
        self.next_id += 1
        self.rows.append(row)
        self.calls.append(('create', dict(row)))
        return dict(row)

    def edit_channel(self, channel_id, payload, reason=None):
        for row in self.rows:
            if row['id'] == channel_id:
                row.update(payload)
        self.calls.append(('edit', channel_id, dict(payload)))
        return {'id': channel_id}

    def delete_channel(self, channel_id, reason=None):
        self.rows = [row for row in self.rows if row['id'] != channel_id]
        self.calls.append(('delete', channel_id))
        return None


class ProvisionTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.config = Path(self.temp.name) / 'discord.json'

    def test_layout_is_renamed_created_and_private(self):
        rest = FakeRest()
        report = provision(rest, 'g1', managers=['777'], config_path=self.config,
                           logger=lambda _text: None)
        self.assertEqual(rest.guild_row['name'], 'NEXUS COMPANY')
        self.assertTrue(report['guild']['renamed'])
        names = [row['name'] for row in rest.rows]
        for block in LAYOUT:
            self.assertIn(block['name'], names)
        for name in layout_channel_names():
            self.assertEqual(names.count(name), 1, name)
        self.assertEqual(len([row for row in rest.rows if row['type'] == 0
                              and row['parent_id'] not in ('c3', None)]),
                         len(layout_channel_names()))
        created = next(row for row in rest.rows if row['name'] == '대표-업무지시')
        self.assertTrue(created['topic'])
        denies = {row['id'] for row in created['permission_overwrites']
                  if row['type'] == 0 and int(row['deny']) & 1024}
        allows = {row['id'] for row in created['permission_overwrites']
                  if row['type'] == 1 and int(row['allow']) & 1024}
        self.assertEqual(denies, {'g1'})
        self.assertIn('999', allows)
        self.assertIn('42', allows)
        self.assertIn('777', allows)

    def test_existing_channels_are_kept_and_empty_categories_cleaned(self):
        rest = FakeRest()
        provision(rest, 'g1', config_path=self.config, logger=lambda _text: None)
        names = [row['name'] for row in rest.rows]
        self.assertNotIn('채팅 채널', names)
        self.assertNotIn('음성 채널', names)
        self.assertIn('AI 작업실', names)      # still holds a channel
        self.assertIn('공지', names)           # existing channel untouched
        self.assertIn('🎂', names)             # top-level channel untouched
        self.assertNotIn(('delete', 'c3'), rest.calls)

    def test_second_run_creates_no_duplicates(self):
        rest = FakeRest()
        provision(rest, 'g1', config_path=self.config, logger=lambda _text: None)
        before = len(rest.rows)
        again = provision(rest, 'g1', config_path=self.config,
                          logger=lambda _text: None)
        self.assertEqual(again['categories']['created'], [])
        self.assertEqual(again['channels']['created'], [])
        self.assertFalse(again['guild']['renamed'])
        self.assertEqual(len(rest.rows), before)

    def test_dry_run_changes_nothing_but_reports_plan(self):
        rest = FakeRest()
        report = provision(rest, 'g1', apply=False, config_path=self.config)
        self.assertEqual(rest.guild_row['name'], '인간님의 서버')
        self.assertEqual(rest.calls, [])
        self.assertEqual(len(report['categories']['created']), len(LAYOUT))
        self.assertEqual(len(report['channels']['created']),
                         len(layout_channel_names()))
        self.assertFalse(self.config.exists())


class ScriptSocket:
    def __init__(self, frames):
        self.frames = list(frames)
        self.sent = []
        self.closed = False

    def recv_json(self):
        return self.frames.pop(0) if self.frames else None

    def send_json(self, payload):
        self.sent.append(payload)

    def close(self):
        self.closed = True


HELLO = {'op': 10, 'd': {'heartbeat_interval': 41250}}
READY = {'op': 0, 't': 'READY', 's': 1,
         'd': {'session_id': 'sess-1', 'resume_gateway_url': 'wss://resume.example',
               'user': {'username': 'NEXUS 대표'}}}
INTERACTION = {'op': 0, 't': 'INTERACTION_CREATE', 's': 2,
               'd': {'id': 'i1', 'token': 'tok',
                     'data': {'name': '진행현황', 'options': []}}}


class GatewayTest(unittest.TestCase):
    def _gateway(self, frames):
        socket = ScriptSocket(frames)
        events = []
        gateway = Gateway(token='test-token', connect=lambda url: socket,
                          on_event=lambda name, data: events.append(name))
        return gateway, socket, events

    def test_identify_ready_dispatch_and_session_memory(self):
        gateway, socket, events = self._gateway([HELLO, READY, INTERACTION])
        dispatched = gateway.pump(max_events=2)
        self.assertEqual(dispatched, 2)
        self.assertEqual(events, ['READY', 'INTERACTION_CREATE'])
        self.assertEqual(socket.sent[0]['op'], 2)
        self.assertEqual(socket.sent[0]['d']['intents'], DEFAULT_INTENTS)
        self.assertEqual(gateway._session, 'sess-1')
        self.assertEqual(gateway._resume_url,
                         'wss://resume.example/?v=10&encoding=json')

    def test_resume_is_used_when_a_session_exists(self):
        gateway, socket, _events = self._gateway([HELLO, READY])
        gateway._session, gateway._seq = 'sess-1', 7
        gateway.pump()
        self.assertEqual(socket.sent[0]['op'], 6)
        self.assertEqual(socket.sent[0]['d']['session_id'], 'sess-1')
        self.assertEqual(socket.sent[0]['d']['seq'], 7)

    def test_invalid_session_identifies_again(self):
        gateway, socket, _events = self._gateway(
            [HELLO, READY, {'op': 9, 'd': False}])
        gateway.pump()
        self.assertIsNone(gateway._session)
        self.assertEqual(socket.sent[-1]['op'], 2)

    def test_reconnect_request_raises_for_the_runner(self):
        gateway, _socket, _events = self._gateway([HELLO, {'op': 7}])
        with self.assertRaises(GatewayError):
            gateway.pump()


class CommandTest(unittest.TestCase):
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
                              probes={'ollama': lambda: True,
                                      'docker': lambda: (True, '29.7.2')})
        self.root.joinpath('work').mkdir(parents=True, exist_ok=True)

    def _accept(self, message_id='m1'):
        return self.ops.handle('업무지시 개발 | 지출 앱 점검 | 실제 실행 후 해시 보고 | 높음',
                               message_id=message_id, channel='#ops')

    def _approval(self):
        self._accept()
        return self.ops.handle('승인요청 1 local_app_delivery')['data']['approval']

    def _file(self, relative, data=b'x'):
        target = self.root / 'work' / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def _reviewed(self, ident, files):
        with self.board.db:
            self.board.db.execute(
                'UPDATE execution SET files=?, hashes=?, engine_status=? WHERE task=?',
                (json.dumps([path for path, _digest in files]),
                 json.dumps(dict(files)), 'REVIEW_REQUIRED', ident))

    def test_work_order_registers_one_real_task(self):
        answer = self._accept()
        self.assertTrue(answer['ok'])
        self.assertIn('접수 #1', answer['text'])
        self.assertEqual(self.board.get(1)['team'], 'dev')
        self.assertEqual(self.board.get(1)['priority'], '높음')
        replay = self._accept()
        self.assertTrue(replay['data']['replayed'])
        self.assertEqual(len(self.board.tasks()), 1)

    def test_approval_requires_matching_id_and_task(self):
        approval = self._approval()
        wrong = self.ops.handle(f'승인 {approval} 2')
        self.assertFalse(wrong['ok'])
        self.assertIn('일치하지 않습니다', wrong['text'])
        row = self.store.db.execute('SELECT used, expires FROM approvals WHERE id=?',
                                    (approval,)).fetchone()
        self.assertEqual(row['used'], 0)
        self.assertEqual(row['expires'], 0)
        right = self.ops.handle(f'승인 {approval} 1')
        self.assertTrue(right['ok'], right['text'])
        row = self.store.db.execute('SELECT used, expires FROM approvals WHERE id=?',
                                    (approval,)).fetchone()
        self.assertGreater(row['expires'], time.time())
        self.assertEqual(row['used'], 0)

    def test_reject_consumes_the_request_and_records_reason(self):
        approval = self._approval()
        answer = self.ops.handle(f'반려 {approval} 출처가 부족합니다')
        self.assertTrue(answer['ok'])
        row = self.store.db.execute('SELECT used FROM approvals WHERE id=?',
                                    (approval,)).fetchone()
        self.assertEqual(row['used'], 1)
        event = self.store.db.execute(
            "SELECT data FROM events WHERE kind='approval_rejected_by_manager' "
            "ORDER BY seq DESC LIMIT 1").fetchone()
        self.assertIn('출처가 부족합니다', event['data'])
        again = self.ops.handle(f'승인 {approval} 1')
        self.assertFalse(again['ok'])

    def test_progress_and_staff_use_stored_records_only(self):
        self._accept()
        progress = self.ops.handle('진행현황')
        self.assertIn('진행 현황', progress['text'])
        staff = self.ops.handle('직원조회')
        self.assertIn('직원 37명', staff['text'])
        one = self.ops.handle('직원조회 T3-3')
        self.assertIn('T3-3', one['text'])
        self.assertNotIn('T3-3', self.ops.handle('직원조회 HQ-0')['text'])

    def test_result_lookup_reports_hash_match_without_writing(self):
        self._accept()
        digest = self._file('app/app.py', b'print(1)\n')
        self._reviewed(1, [('app/app.py', digest)])
        answer = self.ops.handle('결과조회 1')
        self.assertTrue(answer['ok'])
        self.assertIn(digest, answer['text'])
        self.assertIn('검토 해시 일치', answer['text'])
        self.assertFalse((self.root / 'work' / 'reports').exists())

    def test_report_attaches_allowed_files_and_names_skips(self):
        self._accept()
        digest = self._file('app/app.py', b'print(1)\n')
        self._file('app/.env', b'NEXUS_DISCORD_TOKEN=should-not-upload')
        self._file('app/big.txt', b'x' * 200)
        self._reviewed(1, [('app/app.py', digest), ('app/.env', ''), ('app/big.txt', '')])
        self.ops.attach_limit_bytes = 100
        answer = self.ops.handle('결과보고 1')
        sent = self.transport.latest()
        self.assertEqual([Path(row).name for row in sent['attachments']],
                         ['app.py'])
        self.assertIn('첨부 제외 app/.env · 민감한 파일명', answer['text'])
        self.assertIn('용량 초과', answer['text'])
        self.assertEqual(answer['data']['attachments'], ['app.py'])

    def test_system_status_reports_real_probes(self):
        answer = self.ops.handle('시스템상태')
        self.assertTrue(answer['ok'])
        self.assertIn('ollama 정상', answer['text'])
        self.assertIn('docker 정상 (29.7.2)', answer['text'])
        self.assertIn('전송 mock', answer['text'])


class AccessTest(unittest.TestCase):
    def test_manager_guild_and_channel_are_all_enforced(self):
        policy = AccessPolicy('g1', ['7'], ['100'])
        self.assertTrue(policy.check(guild_id='g1', user_id='7', channel_id='100'))
        with self.assertRaises(Blocked):
            policy.check(guild_id='other', user_id='7', channel_id='100')
        with self.assertRaises(Blocked):
            policy.check(guild_id='g1', user_id='8', channel_id='100')
        with self.assertRaises(Blocked):
            policy.check(guild_id='g1', user_id='7', channel_id='101')


class BotTest(unittest.TestCase):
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
                       'channels': {'대표-업무지시': {'id': '100'},
                                    '보안-감사기록': {'id': '999'}}}
        self.rest = self.FakeBotRest()
        self.ops = DiscordOps(self.board, self.store, MockTransport(),
                              self.root / 'work')
        self.policy = AccessPolicy('g1', ['7'], ['100'])
        self.bot = Bot(self.ops, self.rest, self.config, policy=self.policy,
                       logger=lambda _text: None)

    class FakeBotRest:
        def __init__(self):
            self.responses = []
            self.messages = []

        def interaction_response(self, interaction_id, token, payload):
            self.responses.append(payload)

        def send_message(self, channel_id, content, files=None, **kwargs):
            self.messages.append((channel_id, content, files))

    def _interaction(self, user='7', channel='100', name='업무지시',
                     options=None):
        return {'id': 'i1', 'token': 'tok', 'guild_id': 'g1',
                'channel_id': channel, 'member': {'user': {'id': user}},
                'data': {'name': name, 'options': options or []}}

    def test_manager_slash_command_registers_a_real_task(self):
        answer = self.bot.handle_interaction(self._interaction(options=[
            {'name': 'team', 'value': 'dev'}, {'name': 'title', 'value': '지출 앱'},
            {'name': 'detail', 'value': '점검'}, {'name': 'priority', 'value': '높음'}]))
        self.assertTrue(answer['ok'], answer)
        self.assertEqual(len(self.board.tasks()), 1)
        self.assertTrue(self.rest.responses[0]['data']['content'].startswith('접수 #1'))

    def test_other_user_is_refused_and_audited(self):
        answer = self.bot.handle_interaction(self._interaction(user='8'))
        self.assertFalse(answer['ok'])
        self.assertEqual(self.rest.responses[0]['data']['flags'], 64)
        self.assertEqual(self.rest.messages[0][0], '999')
        self.assertIn('매니저로 등록되지 않은', self.rest.messages[0][1])
        self.assertEqual(len(self.board.tasks()), 0)

    def test_non_governance_channel_is_refused(self):
        answer = self.bot.handle_interaction(self._interaction(channel='101'))
        self.assertFalse(answer['ok'])
        self.assertIn('허용 채널', answer['reason'])

    def test_message_ignored_when_body_empty_or_from_bot(self):
        self.assertIsNone(self.bot.handle_message(
            {'author': {'id': '7', 'bot': False}, 'content': '', 'guild_id': 'g1'}))
        self.assertIsNone(self.bot.handle_message(
            {'author': {'id': '9', 'bot': True}, 'content': '업무조회',
             'guild_id': 'g1'}))

    def test_slash_text_maps_every_command(self):
        self.assertEqual(slash_text('진행현황', {}), '진행현황')
        self.assertEqual(slash_text('업무조회', {'id': 4}), '업무조회 4')
        self.assertEqual(slash_text('승인', {'approval': 'abc', 'task': 2}),
                         '승인 abc 2')
        self.assertEqual(slash_text('반려', {'approval': 'abc', 'reason': '부족'}),
                         '반려 abc 부족')
        self.assertEqual(slash_text('결과조회', {'id': 3}), '결과조회 3')
        self.assertEqual(slash_text('직원조회', {'query': 'T3'}),
                         '직원조회 T3')
        self.assertIn('|', slash_text('업무지시', {
            'team': 'blog', 'title': '초안', 'detail': '', 'priority': '보통'}))


class RelayTest(unittest.TestCase):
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

    def test_priming_then_one_message_per_real_change(self):
        relay = Relay(self.ops, self.store, self.board, self.transport,
                      state_path=self.state_path)
        self.ops.handle('업무접수 개발 | 점검 | 설명', message_id='m1')
        self.assertEqual(relay.poll(), 0)  # existing rows are not replayed
        self.board.patch(1, {'status': '검토중'})
        self.assertGreaterEqual(relay.poll(), 1)
        message = self.transport.latest()
        self.assertEqual(message['channel'], '실시간-업무현황')
        self.assertIn('#1', message['text'])
        before = len(self.transport.messages)
        self.assertEqual(relay.poll(), 0)
        self.assertEqual(len(self.transport.messages), before)

    def test_restart_does_not_resend_and_events_are_once(self):
        relay = Relay(self.ops, self.store, self.board, self.transport,
                      state_path=self.state_path)
        relay.poll()
        self.store.event('1', 'approval_requested',
                         {'id': 'a' * 10, 'kind': 'blog_publish'})
        self.assertGreaterEqual(relay.poll(), 1)
        self.assertIn('승인요청', [row['channel'] for row in self.transport.messages])
        count = len(self.transport.messages)
        restarted = Relay(self.ops, self.store, self.board, self.transport,
                          state_path=self.state_path)
        self.assertEqual(restarted.poll(), 0)
        self.assertEqual(len(self.transport.messages), count)

    def test_command_created_approval_is_not_relayed_twice(self):
        relay = Relay(self.ops, self.store, self.board, self.transport,
                      state_path=self.state_path)
        relay.poll()
        self.ops.handle('업무접수 개발 | 점검 | 설명', message_id='m1')
        self.ops.handle('승인요청 1 local_app_delivery')
        relay.poll()
        relayed = [row for row in self.transport.messages
                   if row['channel'] == '승인요청' and '승인 요청' in row['text']]
        self.assertEqual(relayed, [])

    def test_team_events_route_to_the_department_channel(self):
        relay = Relay(self.ops, self.store, self.board, self.transport,
                      state_path=self.state_path)
        relay.poll()
        self.store.event('T3', 'team_activity',
                         {'agent_id': 'T3-3', 'status': 'RUNNING',
                          'detail': '원고 작성'})
        relay.poll()
        self.assertEqual(self.transport.latest()['channel'], '3f-블로그팀')


if __name__ == '__main__':
    unittest.main()
