"""NEXUS 대표 bot service: gateway dispatch, slash commands and event relay.

Only real board and engine records are relayed. Nothing in this module invents
employee dialogue or progress: every message is derived from a stored event row,
a board task row or an execution row. Commands are accepted only from the
configured manager users, in the configured guild, in the governance channels.
"""
import argparse
import hashlib
import json
import os
import threading
import time
from pathlib import Path

from . import discord_cards as cards
from . import translations
from .discord_ops import DiscordOps, MockTransport, TransportError, stage_of
from .discord_setup import TEAM_CHANNEL, BOARD_TEAM, load_config
from .state import Blocked
from .task_board import Board, TEAMS

GOVERNANCE_CHANNELS = ('대표-업무지시', '승인요청', '실시간-업무현황',
                       '최종-결과보고', '오류-차단보고')
AUDIT_CHANNEL = '보안-감사기록'
MAX_MESSAGE = 1900


def _channel_id(config, name):
    row = (config.get('channels') or {}).get(name)
    if isinstance(row, dict):
        return str(row.get('id') or '')
    return str(row or '')


BOT_LOCK = 'discord-bot.json'
BOT_STOP = 'discord-bot.stop'
BOT_LOCK_STALE_SECONDS = 120


def _lock_path(state_dir):
    return Path(state_dir) / BOT_LOCK


def read_service_lock(state_dir):
    """The bot's own heartbeat file; a stale lock is reported, never trusted."""
    path = _lock_path(state_dir)
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    value['alive'] = (time.time() - float(value.get('heartbeat') or 0)
                      < BOT_LOCK_STALE_SECONDS)
    value['path'] = str(path)
    return value


class ServiceLock:
    """One bot process per token: a second start refuses instead of duplicating."""

    def __init__(self, state_dir, token):
        self.path = _lock_path(state_dir)
        self.token_fingerprint = hashlib.sha256(
            (token or '').encode('utf-8')).hexdigest()[:12]
        self.pid = os.getpid()
        self.started_at = time.time()
        self._stop = threading.Event()
        self._thread = None

    def acquire(self):
        current = read_service_lock(self.path.parent)
        if (current and current.get('alive')
                and current.get('token_fingerprint') == self.token_fingerprint):
            raise Blocked('같은 토큰으로 실행 중인 봇 프로세스가 있습니다: PID '
                          + str(current.get('pid')))
        self._write()
        self._thread = threading.Thread(target=self._beat, daemon=True)
        self._thread.start()
        return self

    def _write(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({
            'pid': self.pid, 'started_at': self.started_at,
            'heartbeat': time.time(),
            'token_fingerprint': self.token_fingerprint}, ensure_ascii=False),
            encoding='utf-8')

    def _beat(self):
        while not self._stop.wait(30):
            try:
                self._write()
            except OSError:
                return

    def release(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        try:
            if self.path.exists():
                self.path.unlink()
        except OSError:
            pass


class DiscordTransport:
    """Real delivery: channel names resolve through the saved setup config."""

    name = 'discord'

    def __init__(self, rest, config, *, max_files=10, max_bytes=25 * 1024 * 1024):
        self.rest = rest
        self.config = config or {}
        self.max_files = max_files
        self.max_bytes = max_bytes

    def resolve(self, channel):
        value = str(channel or '').strip()
        if value.isdigit():
            return value
        channel_id = _channel_id(self.config, value)
        if channel_id:
            return channel_id
        raise TransportError('Discord 채널을 알 수 없습니다: ' + (value or '(없음)'))

    def send(self, text, *, channel=None, data=None, attachments=None,
             embeds=None, components=None):
        channel_id = self.resolve(channel)
        files = []
        for index, item in enumerate(list(attachments or [])[:self.max_files]):
            path = Path(item)
            try:
                content = path.read_bytes()
            except OSError as exc:
                raise TransportError('첨부 파일을 읽을 수 없습니다: '
                                     + path.name) from exc
            if len(content) > self.max_bytes:
                raise TransportError('첨부 파일이 Discord 용량 제한을 넘습니다: '
                                     + path.name)
            files.append((f'files[{index}]', path.name, content,
                          'application/octet-stream'))
        return self.rest.send_message(channel_id, str(text)[:2000],
                                      files=files or None, embeds=embeds,
                                      components=components)

    def update(self, channel=None, message_id=None, *, text=None, embeds=None,
               components=None):
        channel_id = self.resolve(channel)
        return self.rest.edit_message(channel_id, message_id, text,
                                      embeds=embeds, components=components)


class BufferTransport:
    """Capture one command reply so an interaction can answer exactly once."""

    name = 'buffer'

    def __init__(self):
        self.text = ''
        self.attachments = []
        self.embeds = []
        self.components = []

    def send(self, text, *, channel=None, data=None, attachments=None,
             embeds=None, components=None):
        self.text = str(text)
        self.attachments = list(attachments or [])
        self.embeds = [dict(embed) for embed in embeds or []][:10]
        self.components = list(components or [])[:5]
        return {'channel': channel, 'text': self.text,
                'embeds': self.embeds, 'components': self.components}


class AccessPolicy:
    """Fail-closed manager, guild and channel check for every command."""

    def __init__(self, guild_id, manager_ids, allowed_channels):
        self.guild_id = str(guild_id or '')
        self.managers = {str(row) for row in manager_ids or ()}
        self.allowed = {str(row) for row in allowed_channels or () if row}

    def check(self, *, guild_id, user_id, channel_id):
        if not self.guild_id:
            raise Blocked('허용 서버가 설정되지 않았습니다 (discord-setup 필요)')
        if str(guild_id or '') != self.guild_id:
            raise Blocked('허용되지 않은 서버입니다')
        if str(user_id or '') not in self.managers:
            raise Blocked('매니저로 등록되지 않은 사용자입니다')
        if str(channel_id or '') not in self.allowed:
            raise Blocked('명령 허용 채널이 아닙니다')
        return True


def slash_text(name, options):
    """Build the same command line the text router already understands."""
    get = lambda key: (options.get(key) or '').strip() if isinstance(
        options.get(key), str) else options.get(key)
    if name == '업무지시':
        team = options.get('team') or ''
        title = get('title') or ''
        detail = get('detail') or ''
        priority = options.get('priority') or '보통'
        return f'업무지시 {team} | {title} | {detail} | {priority}'
    if name == '업무조회':
        ident = options.get('id')
        return '업무조회' + (f' {ident}' if ident else '')
    if name == '직원조회':
        query = get('query') or ''
        return '직원조회' + (f' {query}' if query else '')
    if name == '승인':
        return f"승인 {options.get('approval') or ''} {options.get('task') or ''}"
    if name == '반려':
        return f"반려 {options.get('approval') or ''} {get('reason') or ''}"
    if name == '결과조회':
        return f"결과조회 {options.get('id') or ''}"
    return name


class Relay:
    """Forward stored events and real stage changes once, to the right channel."""

    def __init__(self, ops, store, board, transport, *, state_path=None, marker=''):
        self.ops = ops
        self.store = store
        self.board = board
        self.transport = transport
        self.state_path = Path(state_path) if state_path else None
        self.marker = marker
        self._state = self._load()
        self._primed = bool(self._state.get('tasks'))

    def _load(self):
        data = {}
        if self.state_path:
            try:
                value = json.loads(self.state_path.read_text(encoding='utf-8'))
                if isinstance(value, dict):
                    data = value
            except (OSError, ValueError):
                data = {}
        return {'seq': int(data.get('seq') or 0),
                'tasks': dict(data.get('tasks') or {}),
                'cards': dict(data.get('cards') or {}),
                'approvals': dict(data.get('approvals') or {})}

    def _save(self):
        if not self.state_path:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(
            json.dumps(self._state, ensure_ascii=False), encoding='utf-8')

    def _task_team(self, ident):
        try:
            team = self.board.get(int(ident))['team']
        except (KeyError, ValueError, TypeError):
            return None
        return BOARD_TEAM.get(team)

    def _route(self, kind, data, task):
        if kind == 'approval_requested':
            return '승인요청'
        if kind in ('org_handoff_created', 'org_handoff_accepted',
                    'org_handoff_completed'):
            return '업무-인계기록'
        if kind.endswith('_rejected') or kind in (
                'workforce_run_interrupted', 'publish_intent_failed'):
            return '오류-차단보고'
        agent = str(data.get('agent_id') or data.get('role') or '')
        team = self._task_team(task)
        if not team and agent[:2] in TEAM_CHANNEL:
            team = agent[:2]
        return TEAM_CHANNEL.get(team, '실시간-업무현황')

    def _office_rows(self):
        try:
            from .office_data import snapshot
            view = snapshot(self.store)
        except Exception:
            return {}
        rows = {str(row.get('id')): row for row in view.get('tasks') or []}
        mapping = {}
        for task in self.board.tasks():
            execution = self.board.execution(task['id']) or {}
            nexus = execution.get('nexus_id')
            if nexus and str(nexus) in rows:
                mapping[str(task['id'])] = rows[str(nexus)]
        return mapping

    def _mark(self, embed, text):
        if not self.marker:
            return embed, text
        embed = dict(embed)
        footer = dict(embed.get('footer') or {})
        footer['text'] = (footer.get('text', '') + ' · ' + self.marker).strip(' ·')
        embed['footer'] = footer
        return embed, (f'[{self.marker}] ' + text).strip()

    def _send_card(self, bucket, key, channel, embed, *, components=None,
                   text=''):
        """Update the task's existing card when possible; else post one."""
        embed, text = self._mark(embed, text)
        record = self._state[bucket].get(str(key))
        if record and record.get('channel') == channel:
            try:
                self.transport.update(record['channel'], record['id'],
                                      embeds=[embed],
                                      components=components or [])
                return 'updated'
            except Exception:
                pass
        sent = self.transport.send(text, channel=channel, embeds=[embed],
                                   components=components or [],
                                   data={'card': key})
        message_id = (sent or {}).get('id') if isinstance(sent, dict) else None
        if message_id:
            self._state[bucket][str(key)] = {'channel': channel,
                                             'id': str(message_id)}
        return 'sent'

    def _approval_card(self, data, task_hint=None):
        approval_id = str(data.get('id') or '')
        if not approval_id:
            return False
        row = self.store.db.execute('SELECT * FROM approvals WHERE id=?',
                                    (approval_id,)).fetchone()
        task_ident = row['task'] if row else (task_hint or data.get('task'))
        try:
            task = self.board.get(int(task_ident))
        except (KeyError, ValueError, TypeError):
            task = {'id': task_ident, 'title': '(보드에 기록 없음)',
                    'team': '', 'status': '대기'}
        try:
            execution = self.board.execution(task_ident) or {} if task_ident else {}
        except (KeyError, ValueError, TypeError):
            execution = {}
        try:
            action = json.loads(row['action']) if row else {}
        except (TypeError, ValueError):
            action = {}
        embed = cards.approval_embed(
            {'id': approval_id}, task, execution,
            office_row=self._office_rows().get(str(task_ident)),
            kind=(action or {}).get('kind') or data.get('kind'), now=time.time())
        self._send_card(
            'approvals', approval_id, '승인요청', embed,
            components=(cards.approval_components(approval_id) if row else []),
            text=f"승인 요청 · {task.get('title')} · #{task_ident}")
        return True

    def _event_text(self, kind, data, task):
        agent = data.get('role') or data.get('agent_id') or '미확인'
        if kind == 'team_activity':
            return f"업무 진행 · {agent} · {data.get('status') or '상태 미확인'} · #{task}"
        if kind == 'workforce_reassigned':
            return f"담당자 변경 · {data.get('from') or '미확인'} → {data.get('to') or '미확인'}"
        if kind.startswith('org_handoff_'):
            return (f"부서 인계 · {data.get('from_team') or '미확인'} → "
                    f"{data.get('to_team') or '미확인'} · #{task}")
        if kind == 'approval_requested':
            return f"승인 요청 · {data.get('kind') or '미확인'} · #{task}"
        return f"오류·차단 · {kind} · #{task}"

    def poll(self):
        sent = 0
        office = self._office_rows()
        rows = self.store.db.execute(
            'SELECT seq, task, kind, data FROM events WHERE seq>? ORDER BY seq',
            (self._state['seq'],)).fetchall()
        for row in rows:
            self._state['seq'] = int(row['seq'])
            try:
                data = json.loads(row['data'])
            except (TypeError, ValueError):
                data = {}
            kind = str(row['kind'] or '')
            if (kind == 'approval_requested'
                    and str(data.get('id')) in getattr(self.ops, 'announced', set())):
                # The command reply already posted this exact request.
                continue
            try:
                if kind == 'approval_requested':
                    if self._approval_card(data, row['task']):
                        sent += 1
                    continue
                if kind.startswith('org_handoff_'):
                    embed = cards.handoff_embed(dict(data, kind=kind),
                                                row['task'], now=time.time())
                    channel = '업무-인계기록'
                elif kind.endswith('_rejected') or kind in (
                        'workforce_run_interrupted', 'publish_intent_failed'):
                    execution, office_row = {}, None
                    try:
                        execution = self.board.execution(int(row['task'])) or {}
                        office_row = office.get(str(row['task']))
                    except (ValueError, TypeError):
                        pass
                    note = translations.error_note(
                        data.get('reasons') or data.get('reason')
                        or data.get('error'))
                    embed = cards.error_embed(kind, data, task={'id': row['task']},
                                              execution=execution,
                                              office_row=office_row, note=note,
                                              now=time.time())
                    channel = '오류-차단보고'
                else:
                    agent = data.get('role') or data.get('agent_id')
                    embed = cards.department_embed(
                        agent, status=data.get('status'), detail=data.get('detail'),
                        task=row['task'], now=time.time())
                    channel = self._route(kind, data, row['task'])
                text = self._event_text(kind, data, row['task'])
                embed, text = self._mark(embed, text)
                self.transport.send(text, channel=channel, embeds=[embed],
                                    data={'kind': kind, 'task': row['task']})
                sent += 1
            except TransportError:
                continue
        for task in self.board.tasks():
            execution = self.board.execution(task['id']) or {}
            stage = stage_of(task, execution)
            key = '|'.join(str(part) for part in (
                task['status'], stage, execution.get('engine_status') or '',
                json.dumps(execution.get('progress') or {}, sort_keys=True)))
            ident = str(task['id'])
            previous = self._state['tasks'].get(ident)
            self._state['tasks'][ident] = key
            if previous == key:
                continue
            if not self._primed:
                continue
            office_row = office.get(ident)
            pending = bool((office_row or {}).get('approvals'))
            channel = '실시간-업무현황'
            if task['status'] == '차단' or stage == '차단':
                channel = '오류-차단보고'
            elif stage == '완료':
                channel = '최종-결과보고'
            text = f"[#{task['id']}] {task['title']} · {task['status']} · {stage}"
            if previous is None and ident not in getattr(self.ops, 'announced_tasks', set()):
                receipt = cards.receipt_embed(task, execution, now=time.time())
                self._send_card('cards', 'receipt-' + ident, '대표-업무지시',
                                receipt, text=text)
                sent += 1
            self._send_card('cards', ident, channel,
                            cards.task_embed(task, execution, office_row=office_row,
                                             approval_pending=pending,
                                             now=time.time()),
                            text=text)
            sent += 1
        self._primed = True
        if rows or sent:
            self._save()
        return sent


class Bot:
    """Gateway event handler for one configured guild."""

    def __init__(self, ops, rest, config, *, policy, logger=print):
        self.ops = ops
        self.rest = rest
        self.config = config
        self.policy = policy
        self.log = logger

    def _audit(self, text):
        channel = _channel_id(self.config, AUDIT_CHANNEL)
        if not channel:
            return
        try:
            self.rest.send_message(channel, text[:1900])
        except Exception:
            pass

    def _respond(self, interaction, text, *, ephemeral=False, embeds=None,
                 components=None):
        body = {'type': 4, 'data': {'content': str(text)[:1900]}}
        if embeds:
            body['data']['embeds'] = embeds[:10]
        if components:
            body['data']['components'] = components[:5]
        if ephemeral:
            body['data']['flags'] = 64
        try:
            self.rest.interaction_response(interaction['id'],
                                           interaction['token'], body)
        except Exception as exc:
            self.log('상호작용 응답 실패: ' + type(exc).__name__)

    def _ack(self, interaction):
        """Deferred ephemeral ACK inside Discord's 3 second interaction budget."""
        started = time.monotonic()
        try:
            self.rest.interaction_response(
                interaction['id'], interaction['token'],
                {'type': 5, 'data': {'flags': 64}})
            ok, error = True, None
        except Exception as exc:
            ok, error = False, type(exc).__name__
            self.log('상호작용 접수 실패: ' + error)
        return {'ack_ok': ok, 'ack_error': error,
                'ack_ms': int((time.monotonic() - started) * 1000)}

    def _finish(self, interaction, text, *, embeds=None, components=None):
        """Edit the deferred original response; the ACK already answered."""
        body = {'content': str(text)[:1900]}
        if embeds:
            body['embeds'] = embeds[:10]
        if components:
            body['components'] = components[:5]
        application_id = str(interaction.get('application_id')
                             or self.config.get('bot_id') or '')
        if not application_id:
            self.log('상호작용 결과 전송 실패: application_id 없음')
            return False
        try:
            self.rest.edit_interaction_response(application_id,
                                               interaction['token'], body)
            return True
        except Exception as exc:
            self.log('상호작용 결과 전송 실패: ' + type(exc).__name__)
            return False

    def handle_component(self, interaction, data):
        """승인/반려 버튼: ACK first, then the same verification as /승인."""
        ticket = self._ack(interaction)
        result, text = self._component_work(interaction, data)
        result['delivered'] = self._finish(interaction, text)
        result.update(ticket)
        return result

    def _component_work(self, interaction, data):
        custom = str(data.get('custom_id') or '')
        parts = custom.split(':')
        if (len(parts) != 3 or parts[0] != 'nexus'
                or parts[1] not in ('approve', 'reject')):
            return {'ok': False, 'reason': 'unknown component'}, '알 수 없는 버튼입니다.'
        approval_id = parts[2]
        guild_id = str(interaction.get('guild_id') or '')
        channel_id = str(interaction.get('channel_id') or '')
        user = ((interaction.get('member') or {}).get('user')
                or interaction.get('user') or {})
        user_id = str(user.get('id') or '')
        try:
            self.policy.check(guild_id=guild_id, user_id=user_id,
                              channel_id=channel_id)
        except Blocked as exc:
            self._audit(f'버튼 거부 · 사용자 {user_id or "미확인"} · 채널 {channel_id} '
                        f'· 사유 {exc}')
            return {'ok': False, 'reason': str(exc)}, f'거부했습니다: {exc}'
        row = self.ops.store.db.execute('SELECT * FROM approvals WHERE id=?',
                                        (approval_id,)).fetchone()
        if not row:
            return ({'ok': False, 'reason': 'unknown approval'},
                    '승인 요청을 찾을 수 없습니다. /승인목록으로 확인하세요.')
        if int(row['used'] or 0) or float(row['expires'] or 0):
            return {'ok': False, 'reason': 'used'}, '이미 처리된 승인입니다.'
        if parts[1] == 'approve':
            line = f'승인 {approval_id} {row["task"]}'
            label = '승인'
        else:
            line = f'반려 {approval_id} 매니저 버튼 반려'
            label = '반려'
        buffer = BufferTransport()
        ops = DiscordOps(self.ops.board, self.ops.store, buffer,
                         self.ops.workspace, self.ops.clock,
                         probes=self.ops.probes,
                         translator=self.ops.translator,
                         translate_model=self.ops.translate_model)
        result = ops.handle(line, message_id='component-' + str(interaction.get('id')),
                            channel=None)
        message = data.get('message') or {}
        message_id = message.get('id')
        embeds = [dict(embed) for embed in message.get('embeds') or []][:1]
        if message_id and embeds:
            embeds[0].setdefault('fields', []).append({
                'name': '처리 결과',
                'value': f'{label} · {user_id or "미확인"} · {cards.stamp()}'[:1024],
                'inline': False})
            try:
                self.rest.edit_message(channel_id, message_id, embeds=embeds,
                                       components=[])
            except Exception as exc:
                self.log('카드 갱신 실패: ' + type(exc).__name__)
        return result, buffer.text or result['text']

    def handle_interaction(self, interaction):
        data = interaction.get('data') or {}
        # A button component is type 2, a select menu type 3. The presence of a
        # custom_id is the reliable marker for a component interaction.
        if data.get('custom_id') or data.get('component_type') in (2, 3):
            return self.handle_component(interaction, data)
        name = str(data.get('name') or '')
        guild_id = str(interaction.get('guild_id') or '')
        channel_id = str(interaction.get('channel_id') or '')
        user = ((interaction.get('member') or {}).get('user')
                or interaction.get('user') or {})
        user_id = str(user.get('id') or '')
        try:
            self.policy.check(guild_id=guild_id, user_id=user_id,
                              channel_id=channel_id)
        except Blocked as exc:
            self._audit(f'명령 거부 · 사용자 {user_id or "미확인"} · 채널 {channel_id} '
                        f'· 명령 /{name} · 사유 {exc}')
            self._respond(interaction, f'거부했습니다: {exc}', ephemeral=True)
            return {'ok': False, 'reason': str(exc)}
        options = {row.get('name'): row.get('value')
                   for row in data.get('options') or []}
        line = slash_text(name, options)
        buffer = BufferTransport()
        ops = DiscordOps(self.ops.board, self.ops.store, buffer,
                         self.ops.workspace, self.ops.clock,
                         probes=self.ops.probes,
                         translator=self.ops.translator,
                         translate_model=self.ops.translate_model)
        result = ops.handle(line, message_id='interaction-' + str(interaction.get('id')),
                            channel=None)
        text = buffer.text or result['text']
        if len(text) <= MAX_MESSAGE:
            self._respond(interaction, text, embeds=buffer.embeds,
                          components=buffer.components)
        else:
            self._respond(interaction, text[:MAX_MESSAGE] + '\n… (전체는 실행로그)',
                          embeds=buffer.embeds, components=buffer.components)
            self._send_long(channel_id, text)
        if buffer.attachments:
            try:
                self.rest.send_message(channel_id, '결과 파일 첨부',
                                       files=[(f'files[{i}]', Path(p).name,
                                               Path(p).read_bytes(),
                                               'application/octet-stream')
                                              for i, p in enumerate(buffer.attachments)])
            except Exception as exc:
                self.log('첨부 전송 실패: ' + type(exc).__name__)
        return result

    def _send_long(self, channel_id, text):
        for index in range(0, len(text), MAX_MESSAGE):
            try:
                self.rest.send_message(channel_id, text[index:index + MAX_MESSAGE])
            except Exception:
                return

    def handle_message(self, message):
        author = message.get('author') or {}
        if author.get('bot'):
            return None
        content = str(message.get('content') or '').strip()
        if not content:
            # The application has no message-content intent: slash commands are
            # the supported path, an empty body is not an error.
            return None
        guild_id = str(message.get('guild_id') or '')
        channel_id = str(message.get('channel_id') or '')
        user_id = str(author.get('id') or '')
        try:
            self.policy.check(guild_id=guild_id, user_id=user_id,
                              channel_id=channel_id)
        except Blocked as exc:
            self._audit(f'명령 거부 · 사용자 {user_id or "미확인"} · 채널 {channel_id} '
                        f'· 사유 {exc}')
            return {'ok': False, 'reason': str(exc)}
        return self.ops.handle(content, message_id=message.get('id'),
                               channel=channel_id)


def _policy_from_config(config):
    channels = config.get('channels') or {}
    allowed = [_channel_id(config, name) for name in GOVERNANCE_CHANNELS]
    if not any(allowed):
        raise Blocked('Discord 설정에 명령 허용 채널이 없습니다: discord-setup을 먼저 실행하세요')
    managers = list(config.get('manager_ids') or [])
    for item in (os.environ.get('NEXUS_DISCORD_MANAGER_IDS') or '').split(','):
        if item.strip():
            managers.append(item.strip())
    return AccessPolicy(config.get('guild_id'), managers,
                        [row for row in allowed if row])


def build(*, config_path='config/discord.json', board_path=None, state_dir=None,
          workspace=None, logger=print):
    from .discord_rest import Rest
    from .installation import ROOT, defaults
    from .organization import ensure_schema
    from .state import Store

    config = load_config(config_path)
    if not config or not config.get('guild_id'):
        raise Blocked('Discord 설정이 없습니다: python -m nexus.discord_setup --apply')
    paths = defaults()
    board_path = Path(board_path or ROOT / '.nexus' / 'task-board' / 'board.db')
    state_dir = Path(state_dir or ROOT / paths['state'])
    workspace = Path(workspace or ROOT / paths['workspace'])
    board = Board(board_path)
    store = Store(state_dir)
    ensure_schema(store)
    rest = Rest()
    transport = DiscordTransport(rest, config)
    ops = DiscordOps(board, store, transport, workspace)
    policy = _policy_from_config(config)
    bot = Bot(ops, rest, config, policy=policy, logger=logger)
    relay = Relay(ops, store, board, transport,
                  state_path=workspace / 'reports' / 'discord' / 'relay.json')
    return {'bot': bot, 'ops': ops, 'relay': relay, 'board': board,
            'store': store, 'config': config, 'transport': transport,
            'state_dir': state_dir}


def run_bot(*, config_path='config/discord.json', board_path=None, state_dir=None,
            workspace=None, stop=None, logger=print):
    from .discord_gateway import Gateway

    parts = build(config_path=config_path, board_path=board_path,
                  state_dir=state_dir, workspace=workspace, logger=logger)
    bot, relay = parts['bot'], parts['relay']
    lock = ServiceLock(parts['state_dir'],
                       os.environ.get('NEXUS_DISCORD_TOKEN')).acquire()
    running = threading.Event()
    running.set()

    stop_path = Path(parts['state_dir']) / BOT_STOP

    def halting():
        return ((not running.is_set()) or stop_path.exists()
                or bool(stop and stop()))

    def loop():
        while not halting():
            try:
                relay.poll()
            except Exception as exc:
                logger('이벤트 전달 오류: ' + type(exc).__name__)
            time.sleep(3)

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()

    def dispatch(name, data):
        if name == 'INTERACTION_CREATE':
            bot.handle_interaction(data)
        elif name == 'MESSAGE_CREATE':
            bot.handle_message(data)

    gateway = Gateway(on_event=dispatch, logger=logger)
    logger('NEXUS 대표 봇 시작 · 서버 ' + str(parts['config'].get('guild_id')))
    try:
        gateway.run(stop=halting)
    finally:
        running.clear()
        lock.release()
        try:
            stop_path.unlink()
        except OSError:
            pass
        parts['board'].close()
        parts['store'].close()
    return {'stopped': True}


def status(config_path='config/discord.json'):
    config = load_config(config_path) or {}
    channels = config.get('channels') or {}
    row = {
        'config': str(Path(config_path).resolve()) if Path(config_path).exists() else None,
        'guild_id': config.get('guild_id'),
        'bot_id': config.get('bot_id'),
        'managers': config.get('manager_ids') or [],
        'channels': len(channels),
        'layout_complete': sum(1 for name in ('대표-업무지시', '승인요청',
                                              '실시간-업무현황', '최종-결과보고',
                                              '오류-차단보고')
                               if _channel_id(config, name)),
        'token_present': bool(os.environ.get('NEXUS_DISCORD_TOKEN')),
    }
    try:
        from .installation import ROOT, defaults
        row['bot_process'] = read_service_lock(Path(ROOT / defaults()['state']))
    except Exception:
        row['bot_process'] = None
    if row['token_present'] and config.get('guild_id'):
        try:
            from .discord_rest import Rest
            rest = Rest()
            guild = rest.guild(config['guild_id'])
            row['guild_name'] = guild.get('name')
            row['guild_members'] = guild.get('approximate_member_count')
            row['reachable'] = True
        except Exception as exc:
            row['reachable'] = False
            row['error'] = type(exc).__name__
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description='NEXUS 대표 Discord 봇')
    parser.add_argument('--config', default='config/discord.json')
    parser.add_argument('--board', default=None)
    parser.add_argument('--state', default=None)
    parser.add_argument('--workspace', default=None)
    parser.add_argument('--status', action='store_true')
    parser.add_argument('--stop', action='store_true',
                        help='실행 중인 봇에 정상 종료를 요청합니다')
    args = parser.parse_args(argv)
    if args.status:
        print(json.dumps(status(args.config), ensure_ascii=False, indent=2))
        return 0
    if args.stop:
        from .installation import ROOT, defaults
        state_dir = Path(args.state or ROOT / defaults()['state'])
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / BOT_STOP).write_text(str(time.time()), encoding='utf-8')
        print(json.dumps({'stop_requested': str(state_dir / BOT_STOP),
                          'process': read_service_lock(state_dir)},
                         ensure_ascii=False, indent=2))
        return 0
    try:
        run_bot(config_path=args.config, board_path=args.board,
                state_dir=args.state, workspace=args.workspace)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
