"""Discord operations bridge for the NEXUS task board.

There is no Discord client in this repository yet, so this module is the single
integration seam. It reads and writes the same SQLite board and state records as
the web office, which is what keeps both surfaces showing one real status.

The default transport is an in-memory mock. Sending to a real Discord server is
refused until the target guild/permissions are checked and
`NEXUS_DISCORD_ALLOW_NETWORK=1` is set explicitly -- no upload happens here.

Commands (a leading `!` or `/` is optional):
  업무지시|업무접수 <팀> | <제목> | <설명> [| 높음|보통|낮음]
  업무조회 [업무번호]
  진행현황
  직원조회 [직원ID·역할·팀]
  승인요청 <업무번호> <종류>
  승인목록
  승인 <승인ID> <업무번호>
  반려 <승인ID> <사유>
  결과조회 <업무번호>
  결과보고 <업무번호>
  시스템상태
  도움말

The bot only ever creates approval requests; `승인` is executed on behalf of a
manager who typed it, and only when the approval id and task id both match.
"""
import hashlib
import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

from . import discord_cards as cards
from .state import Blocked


class TransportError(RuntimeError):
    """The message could not be delivered; the command result is still kept."""


def _sha(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for block in iter(lambda: handle.read(65536), b''):
            digest.update(block)
    return digest.hexdigest()


ATTACH_LIMIT_BYTES = 25 * 1024 * 1024
ATTACH_LIMIT_FILES = 10
SENSITIVE_NAME = re.compile(
    r'(?i)(^\.env($|\.)|\.key$|\.pem$|^id_rsa|credential|secret|password|'
    r'token|\.db$|\.db-|\.sqlite3?$|\.log$)')


def _http_ok(url, timeout=2.0):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return 200 <= int(getattr(response, 'status', 0)) < 300
    except Exception:
        return False


def _docker_probe():
    try:
        done = subprocess.run(['docker', 'info', '--format', '{{.ServerVersion}}'],
                              capture_output=True, text=True, timeout=6)
        return done.returncode == 0, (done.stdout or '').strip()[:40]
    except Exception as exc:
        return False, type(exc).__name__


def default_probes():
    """Read-only checks; none of them changes the machine."""
    return {'ollama': lambda: _http_ok('http://127.0.0.1:11435/api/tags'),
            'worker': lambda: _http_ok('http://127.0.0.1:11436/api/tags'),
            'docker': _docker_probe}


def _has_secret(path):
    """Refuse to upload a file that carries the bot token or auth headers."""
    try:
        head = Path(path).read_bytes()[:8192]
    except OSError:
        return True
    token = (os.environ.get('NEXUS_DISCORD_TOKEN') or '').strip()
    if token and token.encode('utf-8') in head:
        return True
    text = head.decode('utf-8', 'ignore')
    return 'NEXUS_DISCORD_TOKEN=' in text or 'Authorization: Bot ' in text


class MockTransport:
    """In-memory Discord stand-in used by every automated test."""

    name = 'mock'

    def __init__(self):
        self.messages = []

    def send(self, text, *, channel=None, data=None, attachments=None,
             embeds=None, components=None):
        row = {'channel': channel, 'text': str(text), 'data': data,
               'attachments': list(attachments or []),
               'embeds': [dict(embed) for embed in embeds or []],
               'components': list(components or []),
               'id': f'mock-{len(self.messages) + 1}', 'at': time.time()}
        self.messages.append(row)
        return row

    def update(self, channel=None, message_id=None, *, text=None, embeds=None,
               components=None):
        for row in self.messages:
            if row['id'] == message_id:
                if text is not None:
                    row['text'] = str(text)
                if embeds is not None:
                    row['embeds'] = [dict(embed) for embed in embeds]
                if components is not None:
                    row['components'] = list(components)
                row['updated'] = True
                return row
        raise TransportError('수정할 카드가 없습니다: ' + str(message_id))

    def latest(self):
        return self.messages[-1] if self.messages else None


class WebhookTransport:
    """Real webhook delivery, disabled unless explicitly allowed.

    Phase 2 deliberately stops at the boundary: the target server, channel and
    bot permissions are unverified, so this class refuses to post by default.
    """

    name = 'webhook'

    def __init__(self, url=None, allow=None):
        self.url = url or os.environ.get('NEXUS_DISCORD_WEBHOOK', '')
        self.allow = (os.environ.get('NEXUS_DISCORD_ALLOW_NETWORK') == '1'
                      if allow is None else bool(allow))

    def send(self, text, *, channel=None, data=None, attachments=None,
             embeds=None, components=None):
        if attachments:
            # A webhook message cannot carry the review files; refuse rather
            # than silently dropping them.
            raise TransportError('웹훅 전송은 결과 파일 첨부를 지원하지 않습니다 '
                                 '(Discord Transport를 사용하세요)')
        if not self.allow or not self.url:
            raise TransportError('실제 Discord 연결은 대상 서버·권한 확인 전까지 '
                                 '보류합니다 (모의 전송만 사용)')
        payload = json.dumps({'content': str(text)[:1900]},
                             ensure_ascii=False).encode('utf-8')
        request = urllib.request.Request(
            self.url, data=payload,
            headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(request, timeout=10) as response:
            return {'channel': channel, 'text': str(text),
                    'status': getattr(response, 'status', None)}


TEAM_ALIASES = {
    'head': ('head', '총괄', '대표', '본사', 'hq'),
    'blog': ('blog', '블로그', '블로그팀'),
    'youtube': ('youtube', '유튜브', '유튜브팀'),
    'dev': ('dev', '개발', '개발팀'),
    'qa': ('qa', '품질', 'qa팀', '검수'),
    'invest': ('invest', '투자', '투자팀'),
    'test': ('test', '테스트', '내부테스트'),
}
PRIORITIES = ('높음', '보통', '낮음')
VERBS = {('업무', '접수'), ('업무', '조회'), ('승인', '요청'),
         ('승인', '목록'), ('결과', '보고')}
KIND = re.compile(r'[A-Za-z0-9_.:-]{2,64}\Z')


def parse(text):
    """Split one chat line into a command token and its arguments."""
    raw = str(text or '').strip()
    while raw.startswith(('!', '/')):
        raw = raw[1:].lstrip()
    parts = raw.split()
    if not parts:
        return '', ''
    if len(parts) >= 2 and (parts[0], parts[1]) in VERBS:
        return parts[0] + parts[1], ' '.join(parts[2:]).strip()
    return parts[0], ' '.join(parts[1:]).strip()


def stage_of(task, execution=None):
    """The same 대기/진행/검수/차단/완료 split the web office shows."""
    status = str((task or {}).get('status') or '')
    engine = str((execution or {}).get('engine_status') or '')
    if status == '차단' or engine in ('BLOCKED', 'FAILED'):
        return '차단'
    if status == '완료':
        return '완료'
    if status in ('검토중', '수정중') or engine in (
            'REVIEW_REQUIRED', 'APPROVAL_REQUIRED', 'PLAN_REVIEW',
            'REQUEST_REVIEW'):
        return '검수'
    if status in ('계획중', '작업중') or engine in ('RUNNING', 'QUEUED'):
        return '진행'
    return '대기'


class DiscordOps:
    """Command router over the existing board, state store and result files."""

    def __init__(self, board, store=None, transport=None, workspace=None,
                 clock=time.time, probes=None, translator=None,
                 translate_model=None, marker=''):
        self.board = board
        self.store = store
        self.transport = transport or MockTransport()
        self.workspace = Path(workspace) if workspace else None
        self.clock = clock
        self.probes = default_probes() if probes is None else probes
        self.attach_limit_bytes = ATTACH_LIMIT_BYTES
        self.attach_limit_files = ATTACH_LIMIT_FILES
        # Approval ids already announced by a command reply; the event relay
        # must not post the same request a second time.
        self.announced = set()
        # Board tasks already announced by a command reply; the relay must not
        # post a second receipt card for them.
        self.announced_tasks = set()
        # A callable(path) -> translation record; None uses local Ollama.
        self.translator = translator
        self.translate_model = translate_model
        self.marker = marker

    # -- helpers ---------------------------------------------------------
    def _team(self, raw):
        value = str(raw or '').strip().lower()
        from .task_board import TEAMS
        for team_id, aliases in TEAM_ALIASES.items():
            if value in aliases and team_id in TEAMS:
                return team_id
        if value in TEAMS:
            return value
        raise Blocked('팀을 알 수 없습니다: ' + str(raw or '(없음)'))

    def _ident(self, raw):
        text = str(raw or '').strip()
        if not re.fullmatch(r'[1-9][0-9]{0,18}', text):
            raise Blocked('업무번호가 필요합니다: ' + (text or '(없음)'))
        return int(text)

    def _task_view(self, ident):
        task = self.board.get(ident)
        execution = self.board.execution(ident) or {}
        return {
            'id': task['id'], 'title': task['title'], 'team': task['team'],
            'status': task['status'], 'priority': task['priority'],
            'detail': task.get('detail') or '',
            'stage': stage_of(task, execution),
            'engine_status': execution.get('engine_status'),
            'files': execution.get('files') or [],
            'hashes': execution.get('hashes') or {},
            'qa': execution.get('qa'),
            'progress': execution.get('progress') or {},
            'result_hash': execution.get('result_hash'),
        }

    def _reply(self, text, *, command, data=None, channel=None, ok=True,
               attachments=None, embeds=None, components=None):
        delivered = True
        error = None
        if self.marker:
            text = f'[{self.marker}] ' + str(text)
            marked = []
            for embed in embeds or []:
                item = dict(embed)
                footer = dict(item.get('footer') or {})
                footer['text'] = ((footer.get('text') or '') + ' · '
                                  + self.marker).strip(' ·')
                item['footer'] = footer
                marked.append(item)
            embeds = marked
        try:
            self.transport.send(text, channel=channel, data=data,
                                attachments=attachments, embeds=embeds,
                                components=components)
        except TransportError as exc:
            # The command result still exists; only the delivery failed.
            delivered, error, ok = False, str(exc), False
            text = f'{text}\n전송 실패: {error}'
        return {'command': command, 'ok': ok, 'text': text, 'data': data or {},
                'delivered': delivered, 'delivery_error': error}

    # -- commands --------------------------------------------------------
    def handle(self, text, *, message_id=None, channel=None):
        command, rest = parse(text)
        handlers = {
            '업무접수': self._accept, '업무지시': self._accept,
            '업무조회': self._query, '진행현황': self._progress,
            '직원조회': self._staff, '승인요청': self._request_approval,
            '승인목록': self._approvals, '승인': self._approve,
            '반려': self._reject, '결과조회': self._result,
            '결과보고': self._report, '시스템상태': self._system,
            '도움말': self._help,
        }
        handler = handlers.get(command)
        if handler is None:
            return self._reply('알 수 없는 명령입니다. `도움말`을 입력하세요.',
                               command=command or '(빈 명령)', ok=False,
                               channel=channel, data={'known': False})
        try:
            return handler(rest, message_id=message_id, channel=channel)
        except Blocked as exc:
            return self._reply(str(exc), command=command, ok=False,
                               channel=channel, data={'blocked': True})
        except KeyError as exc:
            return self._reply(str(exc), command=command, ok=False,
                               channel=channel, data={'missing': True})
        except TransportError as exc:
            return self._reply(str(exc), command=command, ok=False,
                               channel=channel, data={'transport': True})

    def _help(self, _rest, **_kwargs):
        text = ('사용 가능한 명령\n'
                '`/업무지시 개발 | 제목 | 설명 | 보통`\n'
                '`/업무조회 12` · `/진행현황` · `/직원조회 T3-3`\n'
                '`/승인목록` · `/승인 <승인ID> <업무번호>` · `/반려 <승인ID> <사유>`\n'
                '`/결과조회 12` · `/결과보고 12` · `/시스템상태`\n'
                '승인은 매니저가 직접 실행하며, 봇은 승인 요청만 만듭니다.')
        return self._reply(text, command='도움말', channel=_kwargs.get('channel'))

    def _progress(self, _rest, **_kwargs):
        try:
            from .office_data import snapshot as office_snapshot
            view = office_snapshot(self.store)
        except Exception as exc:
            raise Blocked('업무 현황 기록을 읽을 수 없습니다: ' + type(exc).__name__)
        stages = view.get('stages') or {}
        order = ('대기', '진행', '검수', '차단', '완료')
        lines = ['진행 현황 · ' + ' · '.join(
            f'{key} {stages.get(key, 0)}' for key in order)]
        queue = view.get('queue') or []
        for item in queue[:5]:
            line = f"· #{item.get('id')} {item.get('title')} · {item.get('stage')}"
            if item.get('owner'):
                line += f" · 담당 {item['owner']}"
            if item.get('start_hint'):
                line += f" · {item['start_hint']}"
            lines.append(line)
        if not queue:
            lines.append('· 대기 중인 업무 없음')
        for row in (view.get('tasks') or [])[:5]:
            if row.get('stage') in ('검수', '차단'):
                lines.append(f"· #{row.get('id')} {row.get('title')} · {row.get('stage')}"
                             + (f" · {row['blocked_reason']}"
                                if row.get('blocked_reason') else ''))
        summary = self.board.snapshot()['summary']
        summary['approvals'] = self.store.db.execute(
            'SELECT count(*) FROM approvals WHERE used=0').fetchone()[0]
        embed = cards.summary_embed(summary, stages, queue, now=self.clock())
        return self._reply('\n'.join(lines), command='진행현황',
                           data={'stages': stages, 'queue': queue},
                           channel=_kwargs.get('channel'), embeds=[embed])

    def _staff(self, rest, **_kwargs):
        query = (rest.split()[0] if rest else '').strip()
        try:
            from .office_data import snapshot as office_snapshot
            view = office_snapshot(self.store)
        except Exception as exc:
            raise Blocked('직원 기록을 읽을 수 없습니다: ' + type(exc).__name__)
        rows = view.get('agents') or []
        if query:
            lowered = query.lower()
            rows = [row for row in rows
                    if lowered in str(row.get('id', '')).lower()
                    or query in str(row.get('role', ''))
                    or lowered == str(row.get('team', '')).lower()]
        lines = [f'직원 {len(rows)}명 · 저장된 실제 기록 기준']
        for row in rows[:15]:
            current = row.get('current') or {}
            line = (f"· {row.get('id')} {row.get('role')} · {row.get('team')} · "
                    f"{row.get('state')}")
            label = current.get('title') or current.get('task_title')
            if label:
                line += f' · {label}'
            elif current.get('task'):
                line += f" · 업무 {current['task']}"
            if current.get('task_status'):
                line += f" · {current['task_status']}"
            lines.append(line)
        return self._reply('\n'.join(lines), command='직원조회',
                           data={'count': len(rows),
                                 'agents': rows[:15]},
                           channel=_kwargs.get('channel'))

    def _approve(self, rest, **_kwargs):
        if self.store is None:
            raise Blocked('승인 저장소가 연결되지 않았습니다')
        parts = rest.split()
        if len(parts) < 2:
            raise Blocked('형식: 승인 <승인ID> <업무번호>')
        approval_id = parts[0]
        if not re.fullmatch(r'[A-Za-z0-9_-]{8,64}', approval_id):
            raise Blocked('승인 ID 형식이 올바르지 않습니다')
        ident = self._ident(parts[1])
        row = self.store.db.execute('SELECT * FROM approvals WHERE id=?',
                                    (approval_id,)).fetchone()
        if not row:
            raise Blocked('승인 ID를 찾을 수 없습니다')
        if str(row['task']) != str(ident):
            raise Blocked('승인 ID와 업무 번호가 일치하지 않습니다')
        if int(row['used'] or 0) or float(row['expires'] or 0):
            raise Blocked('이미 승인된 요청입니다')
        task = self.board.get(ident)
        self.store.approve(approval_id, ttl=300)
        self.store.event(str(ident), 'approval_granted_by_manager',
                         {'approval': approval_id, 'ttl': 300})
        text = (f"승인 완료 #{ident} · {task['title']}\n"
                f"승인 ID {approval_id} · 유효 300초\n"
                '사람 승인 1건만 소비했으며 다른 업무는 자동 승인하지 않습니다.')
        return self._reply(text, command='승인',
                           data={'approval': approval_id, 'task': ident},
                           channel=_kwargs.get('channel'))

    def _reject(self, rest, **_kwargs):
        if self.store is None:
            raise Blocked('승인 저장소가 연결되지 않았습니다')
        parts = rest.split(None, 1)
        if len(parts) < 2 or not parts[1].strip():
            raise Blocked('형식: 반려 <승인ID> <사유>')
        approval_id, reason = parts[0], parts[1].strip()
        row = self.store.db.execute('SELECT * FROM approvals WHERE id=?',
                                    (approval_id,)).fetchone()
        if not row:
            raise Blocked('승인 ID를 찾을 수 없습니다')
        if int(row['used'] or 0) or float(row['expires'] or 0):
            raise Blocked('이미 처리된 승인입니다')
        with self.store.db:
            self.store.db.execute(
                'UPDATE approvals SET used=1, reserved=0 WHERE id=?',
                (approval_id,))
        self.store.event(str(row['task']), 'approval_rejected_by_manager',
                         {'approval': approval_id, 'reason': reason[:500]})
        text = (f"반려 처리 · 업무 {row['task']} · 승인 ID {approval_id}\n"
                f'사유: {reason[:300]}')
        return self._reply(text, command='반려',
                           data={'approval': approval_id, 'task': row['task'],
                                 'reason': reason},
                           channel=_kwargs.get('channel'))

    def _result(self, rest, **_kwargs):
        ident = self._ident(rest.split()[0] if rest else '')
        view = self._task_view(ident)
        lines = [f"결과 조회 #{ident} · {view['title']} · "
                 f"{view['status']}/{view['stage']}"]
        if view['engine_status']:
            lines.append('엔진 ' + str(view['engine_status']))
        qa = view.get('qa')
        if isinstance(qa, dict) and qa:
            approved = qa.get('approved')
            lines.append('QA ' + ('통과' if approved else '미통과')
                         + (f" · {str(qa.get('reason') or '')[:160]}"
                            if qa.get('reason') else ''))
        elif qa is not None:
            lines.append('QA ' + str(qa)[:160])
        if not view['files']:
            lines.append('결과 파일 없음 (검수 전이거나 실행 기록 없음)')
        for relative in view['files']:
            target = ((self.workspace / relative).resolve()
                      if self.workspace else None)
            exists = bool(target and target.is_file())
            actual = _sha(target) if exists else None
            expected = view['hashes'].get(relative)
            note = ''
            if actual and expected and expected != actual:
                note = ' · 검토 해시 불일치'
            elif actual and expected:
                note = ' · 검토 해시 일치'
            lines.append(f"· {relative} · {'있음' if exists else '없음'}"
                         + (f' · {actual}' if actual else '') + note)
        if self.workspace:
            report = (self.workspace / 'reports' / 'discord' / str(ident)
                      / 'report.json')
            if report.is_file():
                lines.append(f'보고서 {report.resolve()} · sha256 {_sha(report)}')
        return self._reply('\n'.join(lines), command='결과조회',
                           data=view, channel=_kwargs.get('channel'))

    def _system(self, _rest, **_kwargs):
        summary = self.board.snapshot()['summary']
        pending = self.store.db.execute(
            'SELECT count(*) FROM approvals WHERE used=0').fetchone()[0]
        lines = [f"시스템 상태 · 전체 {summary['total']} · 대기 {summary['waiting']} · "
                 f"진행 {summary['active']} · 검수 {summary['review']} · "
                 f"차단 {summary['blocked']} · 완료 {summary['done']}",
                 f'승인 대기 {pending}건 · 전송 {self.transport.name}']
        probes = []
        for name, probe in (self.probes or {}).items():
            try:
                value = probe()
                if isinstance(value, tuple):
                    ok, detail = value
                else:
                    ok, detail = bool(value), ''
            except Exception as exc:
                ok, detail = False, type(exc).__name__
            probes.append((name, ok, detail))
            lines.append(f"· {name} {'정상' if ok else '확인 필요'}"
                         + (f' ({detail})' if detail else ''))
        embed = cards.system_embed(probes, summary, pending=pending,
                                   transport=self.transport.name, now=self.clock())
        return self._reply('\n'.join(lines), command='시스템상태',
                           data={'board': summary, 'approvals': pending},
                           channel=_kwargs.get('channel'), embeds=[embed])

    def _accept(self, rest, *, message_id=None, channel=None, **_kwargs):
        parts = [row.strip() for row in rest.split('|')]
        if len(parts) < 2:
            raise Blocked('형식: 업무접수 <팀> | <제목> | <설명> [| 우선순위]')
        team = self._team(parts[0])
        title = parts[1]
        detail = parts[2] if len(parts) > 2 else ''
        priority = parts[3] if len(parts) > 3 and parts[3] in PRIORITIES else '보통'
        fields = {'title': title, 'detail': detail, 'team': team,
                  'status': '대기', 'priority': priority}
        # A Discord retry or a duplicate click reuses the first task.
        seed = str(message_id or f'{channel}:{rest}')
        key = 'discord-' + hashlib.sha256(seed.encode('utf-8')).hexdigest()[:32]
        fingerprint = json.dumps(fields, sort_keys=True, ensure_ascii=False)
        task, replayed, execution = self.board.register(fields, key, fingerprint)
        self.announced_tasks.add(str(task['id']))
        data = {'task': task, 'execution': execution, 'replayed': replayed}
        text = (f"접수 #{task['id']} · {task['title']} · {task['team']} · "
                f"{task['status']} · {task['priority']}"
                + (' · 기존 접수 재사용' if replayed else ''))
        embed = cards.receipt_embed(task, execution, now=self.clock())
        if replayed:
            embed['footer'] = {'text': cards.REPORT_FOOTER + ' · 기존 접수 재사용'}
        return self._reply(text, command='업무접수', data=data, channel=channel,
                           embeds=[embed])

    def _query(self, rest, **_kwargs):
        channel = _kwargs.get('channel')
        if rest:
            view = self._task_view(self._ident(rest.split()[0]))
            text = (f"#{view['id']} · {view['title']} · {view['team']} · "
                    f"상태 {view['status']} · 구분 {view['stage']}"
                    + (f" · 엔진 {view['engine_status']}" if view['engine_status'] else '')
                    + (f" · 결과파일 {len(view['files'])}개" if view['files'] else ''))
            embed = cards.task_embed(self.board.get(view['id']),
                                     self.board.execution(view['id']) or {},
                                     now=self.clock(), label='업무 조회')
            return self._reply(text, command='업무조회', data=view,
                               channel=channel, embeds=[embed])
        snapshot = self.board.snapshot()
        summary = snapshot['summary']
        rows = snapshot['tasks'][:10]
        lines = [f"전체 {summary['total']} · 대기 {summary['waiting']} · "
                 f"진행 {summary['active']} · 검수 {summary['review']} · "
                 f"차단 {summary['blocked']} · 완료 {summary['done']}"]
        for task in rows:
            lines.append(f"#{task['id']} [{task['status']}] {task['title']}")
        return self._reply('\n'.join(lines), command='업무조회',
                           data={'summary': summary, 'tasks': rows},
                           channel=channel)

    def _request_approval(self, rest, **_kwargs):
        if self.store is None:
            raise Blocked('승인 저장소가 연결되지 않았습니다')
        parts = rest.split()
        if len(parts) < 2:
            raise Blocked('형식: 승인요청 <업무번호> <종류>')
        ident = self._ident(parts[0])
        kind = parts[1]
        if not KIND.fullmatch(kind):
            raise Blocked('승인 종류는 2~64자 영문·숫자·_ . : - 만 허용합니다')
        task = self.board.get(ident)
        approval = self.store.request_approval(str(ident), {'kind': kind})
        self.announced.add(str(approval))
        text = (f"승인 요청 #{ident} · {task['title']} · {kind}\n"
                f"승인 ID {approval} · 상태 승인 대기\n"
                '대표가 직접 승인해야 하며, 봇은 승인하지 않습니다.')
        embed = cards.approval_embed({'id': approval}, task,
                                     self.board.execution(ident) or {},
                                     kind=kind, now=self.clock())
        return self._reply(text, command='승인요청',
                           data={'approval': approval, 'task': ident, 'kind': kind},
                           channel=_kwargs.get('channel'), embeds=[embed],
                           components=cards.approval_components(approval))

    def _approvals(self, _rest, **_kwargs):
        if self.store is None:
            raise Blocked('승인 저장소가 연결되지 않았습니다')
        rows = []
        for row in self.store.db.execute(
                'SELECT id, task, action, expires, used, reserved FROM approvals '
                'ORDER BY rowid DESC LIMIT 20'):
            action = {}
            try:
                action = json.loads(row['action'])
            except (TypeError, ValueError):
                action = {}
            expires = float(row['expires'] or 0)
            if int(row['used'] or 0):
                status = '승인 완료'
            elif expires and expires <= self.clock():
                status = '만료'
            elif expires:
                # A manager approved it; it is waiting to be consumed.
                status = '승인 완료'
            else:
                # expires=0 is a fresh request that has not been approved yet.
                status = '승인 대기'
            rows.append({'id': row['id'], 'task': row['task'],
                         'kind': action.get('kind') if isinstance(action, dict) else None,
                         'status': status,
                         'remaining': (round(expires - self.clock())
                                       if expires > self.clock() else None)})
        pending = [row for row in rows if row['status'] == '승인 대기']
        lines = [f'승인 대기 {len(pending)}건']
        for row in pending:
            wait = (f"{row['remaining']}초 남음"
                    if row['remaining'] is not None else '만료 시각 없음')
            lines.append(f"· {row['kind'] or '미확인'} · 업무 {row['task']} · "
                         f"{wait} · ID {str(row['id'])[:12]}")
        return self._reply('\n'.join(lines), command='승인목록',
                           data={'rows': rows, 'pending': len(pending)},
                           channel=_kwargs.get('channel'))

    def _attach_plan(self, rows):
        """Allowed review files, and an explicit reason for every exclusion."""
        allowed, skipped = [], []
        seen = set()
        for row in rows:
            relative = row['path']
            if self.workspace is None:
                skipped.append((relative, '작업 폴더 미연결'))
                continue
            target = (self.workspace / relative).resolve()
            if str(target) in seen:
                continue
            seen.add(str(target))
            if SENSITIVE_NAME.search(target.name):
                skipped.append((relative, '민감한 파일명'))
                continue
            try:
                size = target.stat().st_size
            except OSError:
                skipped.append((relative, '파일 없음'))
                continue
            if size > self.attach_limit_bytes:
                skipped.append((relative, f'용량 초과 {size}바이트'))
                continue
            if _has_secret(target):
                skipped.append((relative, '토큰·민감 값 포함'))
                continue
            if len(allowed) >= self.attach_limit_files:
                skipped.append((relative, f'첨부 {self.attach_limit_files}개 초과'))
                continue
            allowed.append(str(target))
        return allowed, skipped

    def _translate_rows(self, rows):
        """Korean copies for English markdown deliverables; failures are kept."""
        from . import translations as translate
        records = []
        for row in rows:
            relative = row['path']
            if not relative.lower().endswith('.md'):
                continue
            target = (self.workspace / relative).resolve()
            try:
                text = target.read_text(encoding='utf-8')
            except OSError:
                continue
            if not translate.looks_english(text):
                continue
            translator = self.translator or translate.translate_document
            try:
                if self.translate_model:
                    record = translator(target, model=self.translate_model)
                else:
                    record = translator(target)
            except Exception as exc:
                records.append({'source': relative, 'ok': False,
                                'error': str(exc)[:300]})
                continue
            record = dict(record or {})
            # Report workspace-relative paths so Discord shows one location.
            record['source'] = relative
            if record.get('target_path'):
                try:
                    record['target'] = (
                        Path(record['target_path']).resolve()
                        .relative_to(self.workspace.resolve()).as_posix())
                except (ValueError, OSError):
                    pass
            records.append(record)
        return records

    def _report(self, rest, **_kwargs):
        ident = self._ident(rest.split()[0] if rest else '')
        view = self._task_view(ident)
        files = view['files']
        if not files:
            raise Blocked(f'#{ident}에는 보고할 결과물 경로가 없습니다 '
                          '(검수 전이거나 실행 기록 없음)')
        if self.workspace is None:
            raise Blocked('결과물 작업 폴더가 연결되지 않았습니다')
        stored = view['hashes']
        rows, missing = [], []
        for relative in files:
            target = (self.workspace / relative).resolve()
            inside = (target == self.workspace.resolve()
                      or self.workspace.resolve() in target.parents)
            if not inside or not target.is_file():
                missing.append(relative)
                continue
            actual = _sha(target)
            rows.append({'path': relative, 'sha256': actual,
                         'reviewed_sha256': stored.get(relative),
                         'match': stored.get(relative) in (None, actual)})
        translations = self._translate_rows(rows)
        translated_ok = all(record.get('ok') and not record.get('error')
                            for record in translations)
        attachments, skipped = self._attach_plan(
            rows + [{'path': record['target']} for record in translations
                    if record.get('ok') and record.get('target')])
        report = {'schema': 1, 'at': self.clock(), 'task': ident,
                  'title': view['title'], 'status': view['status'],
                  'stage': view['stage'], 'files': rows, 'missing': missing,
                  'translations': translations,
                  'translation_failed': not translated_ok,
                  'attachments': [], 'attachments_skipped': [],
                  'passed': (not missing and all(row['match'] for row in rows)
                             and translated_ok)}
        folder = self.workspace / 'reports' / 'discord' / str(ident)
        folder.mkdir(parents=True, exist_ok=True)
        fingerprint = hashlib.sha256(json.dumps({
            'task': ident, 'files': rows, 'missing': missing,
            'translations': [{'source': record.get('source'),
                              'target': record.get('target'),
                              'target_sha256': record.get('target_sha256'),
                              'ok': record.get('ok')}
                             for record in translations],
            'translation_failed': not translated_ok},
            sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
        posted_path = folder / 'posted.json'
        try:
            already = (json.loads(posted_path.read_text(encoding='utf-8'))
                       .get('sha256') == fingerprint)
        except (OSError, ValueError):
            already = False
        if already:
            attachments = []
        report['attachments'] = [Path(path).name for path in attachments]
        report['attachments_skipped'] = [{'path': path, 'reason': reason}
                                         for path, reason in skipped]
        report['report_sha256'] = fingerprint
        payload = json.dumps(report, ensure_ascii=False, indent=2)
        json_path = folder / 'report.json'
        json_path.write_text(payload + '\n', encoding='utf-8')
        posted_path.write_text(
            json.dumps({'sha256': fingerprint, 'at': self.clock()},
                       ensure_ascii=False), encoding='utf-8')
        lines = [f"결과 보고 #{ident} · {view['title']} · {view['status']}",
                 f"파일 {len(rows)}개 일치 · 누락 {len(missing)}개",
                 f"저장 위치 {json_path.resolve()}",
                 f"report.json sha256 {_sha(json_path)}"]
        for record in translations:
            if record.get('error') or not record.get('ok', True):
                reason = record.get('error') or '; '.join(record.get('issues') or [])
                lines.append(f"· 번역 실패 {record.get('source')} · {reason}")
            elif record.get('skipped'):
                lines.append(f"· 번역 생략 {record.get('source')} · {record.get('reason')}")
            else:
                lines.append(
                    f"· 번역 {record.get('source')} → {record.get('target')}"
                    f" · 원본 {str(record.get('source_sha256'))[:16]}…"
                    f" · 번역본 {str(record.get('target_sha256'))[:16]}… · 구조 검증 통과")
        if already:
            lines.append('동일 보고서가 이미 게시되어 첨부를 생략했습니다')
        for row in rows:
            lines.append(f"· {row['path']} · {row['sha256']}"
                         + ('' if row['match'] else ' · 검토 해시 불일치'))
        for relative in missing:
            lines.append(f'· 누락 {relative}')
        for relative, reason in skipped:
            lines.append(f'· 첨부 제외 {relative} · {reason}')
        if attachments:
            lines.append(f'첨부 {len(attachments)}개 · Discord 용량·민감 정보 검사 통과')
        md_path = folder / 'report.md'
        md_path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        lines.append(f"report.md sha256 {_sha(md_path)}")
        data = dict(report, json_path=str(json_path.resolve()),
                    json_sha256=_sha(json_path), md_path=str(md_path.resolve()),
                    md_sha256=_sha(md_path))
        embed = cards.result_embed({'id': ident, 'title': view['title']},
                                   {'qa': view.get('qa')}, report=report,
                                   translations=translations, now=self.clock())
        return self._reply('\n'.join(lines), command='결과보고', data=data,
                           channel=_kwargs.get('channel'), ok=report['passed'],
                           attachments=attachments, embeds=[embed])

    # -- engine events ---------------------------------------------------
    def relay(self, event, *, channel=None):
        """Turn one stored engine event into the matching Discord message."""
        kind = str((event or {}).get('kind') or '')
        data = (event or {}).get('data') or {}
        task = (event or {}).get('task')
        text = None
        if kind == 'team_activity':
            agent = data.get('role') or data.get('agent_id')
            text = (f"업무 진행 · {agent or '미확인'} · "
                    f"{data.get('status') or '상태 미확인'} · {data.get('detail') or ''} "
                    f"· #{task}")
        elif kind == 'workforce_reassigned':
            text = (f"담당자 변경 · {data.get('from') or '미확인'} → "
                    f"{data.get('to') or '미확인'} · #{task}")
        elif kind in ('org_handoff_created', 'org_handoff_accepted',
                      'org_handoff_completed'):
            text = (f"부서 인계 · {data.get('from_team') or data.get('from_agent') or '미확인'}"
                    f" → {data.get('to_team') or data.get('to_agent') or '미확인'}"
                    f" · {kind.replace('org_handoff_', '')} · #{task}")
        elif kind.endswith('_rejected'):
            reasons = data.get('reasons') or data.get('reason') or data.get('error')
            text = f"검수 반려 · {kind} · #{task} · {str(reasons)[:200]}"
        elif kind == 'approval_requested':
            text = (f"승인 요청 · {data.get('kind') or '미확인'} · "
                    f"ID {data.get('id')} · #{task}")
        elif kind in ('workforce_run_interrupted', 'publish_intent_failed'):
            text = (f"차단 · {kind} · #{task} · "
                    f"{data.get('reason') or data.get('error') or ''}"[:200])
        if text is None:
            return None
        self.transport.send(text, channel=channel,
                            data={'kind': kind, 'task': task})
        return text


def demo(board, store, workspace):
    """A scripted mock session used by the acceptance run (no network)."""
    ops = DiscordOps(board, store, MockTransport(), workspace)
    transcript = []
    for index, line in enumerate((
            '업무접수 개발 | 지출 관리 앱 점검 | 실제 실행 후 결과 해시 보고',
            '업무조회',
            '승인요청 1 local_app_delivery',
            '승인목록'), start=1):
        transcript.append(ops.handle(line, message_id=f'demo-{index}',
                                     channel='#nexus-ops'))
    return ops, transcript
