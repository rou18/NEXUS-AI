"""Employee identity on Discord through official channel webhooks.

The CEO bot stays the only bot in the server: there is no per-employee bot
token. One webhook per channel carries every employee's own username and
avatar, and each sent message is verified against the API response, so a
webhook failure is reported instead of silently looking like the CEO posted it.

The webhook token and avatar URLs live in a local, ignored file. Neither the
token nor the URL is logged or returned in evidence.
"""
import hashlib
import json
import time
from pathlib import Path

from .organization import profile as org_profile

PROFILE_FILE = 'config/discord-profiles.local.json'
WEBHOOK_NAME = 'NEXUS 직원'
AVATAR_TTL_SECONDS = 12 * 3600
CHARACTER_DIR = Path(__file__).resolve().parent / 'task_board_assets' / 'characters'
MAX_AVATARS_PER_UPLOAD = 10


class ProfileError(RuntimeError):
    """An employee profile could not be applied; the cause is kept as-is."""


def username_for(agent_id):
    """The employee's Discord display name: ID + real organizational role."""
    try:
        row = org_profile(agent_id)
    except Exception:
        raise ProfileError('조직에 없는 직원 ID입니다: ' + str(agent_id)) from None
    value = f'{agent_id} {row["role"]}'.strip()[:80]
    for token in ('@', '#', ':', '```'):
        value = value.replace(token, '')
    return value.strip() or str(agent_id)


def avatar_path(agent_id):
    """The existing character image; no new art is drawn for Discord."""
    path = CHARACTER_DIR / str(agent_id) / 'front-idle-0.png'
    return path if path.is_file() else None


class Profiles:
    """Create/reuse channel webhooks and send as one real employee."""

    def __init__(self, rest, path=PROFILE_FILE):
        self.rest = rest
        self.path = Path(path)
        self.data = self._load()
        self.data.setdefault('webhooks', {})
        self.data.setdefault('avatars', {})

    # -- persistence ------------------------------------------------------
    def _load(self):
        try:
            value = json.loads(self.path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2) + '\n',
                             encoding='utf-8')
        return str(self.path)

    # -- webhooks ---------------------------------------------------------
    def webhook(self, channel_id):
        """Reuse the channel's existing NEXUS employee webhook, else create one."""
        channel_id = str(channel_id)
        cached = (self.data['webhooks'].get(channel_id) or {})
        if cached.get('id') and cached.get('token'):
            return cached
        try:
            rows = self.rest.channel_webhooks(channel_id) or []
        except Exception as exc:
            raise ProfileError('채널 웹훅 목록을 읽지 못했습니다: '
                               + type(exc).__name__) from exc
        for row in rows:
            if (str(row.get('name') or '') == WEBHOOK_NAME and row.get('id')
                    and row.get('token')):
                cached = {'id': str(row['id']), 'token': str(row['token'])}
                self.data['webhooks'][channel_id] = cached
                self.save()
                return cached
        try:
            created = self.rest.create_webhook(
                channel_id, {'name': WEBHOOK_NAME}) or {}
        except Exception as exc:
            raise ProfileError('웹훅을 만들 수 없습니다(웹훅 관리 권한 확인): '
                               + type(exc).__name__) from exc
        if not created.get('id') or not created.get('token'):
            raise ProfileError('웹훅 생성 응답에 id/token이 없습니다')
        cached = {'id': str(created['id']), 'token': str(created['token'])}
        self.data['webhooks'][channel_id] = cached
        self.save()
        return cached

    # -- avatars ----------------------------------------------------------
    def avatar_url(self, agent_id):
        row = self.data['avatars'].get(str(agent_id)) or {}
        if row.get('url') and time.time() - float(row.get('at') or 0) < AVATAR_TTL_SECONDS:
            return row['url']
        return None

    def publish_avatars(self, channel_id, agent_ids, *, content=None):
        """Upload the existing character frames once and keep their CDN URLs.

        Discord's avatar_url must be a public URL; a local path cannot be used.
        The upload is a real message that records which profile belongs to which
        employee, and its attachment URL is what the webhook messages reuse.
        """
        ids = [str(row) for row in agent_ids]
        missing = [row for row in ids
                   if self.avatar_url(row) is None and avatar_path(row)]
        no_image = [row for row in ids if avatar_path(row) is None]
        if no_image:
            raise ProfileError('기존 캐릭터 이미지가 없는 직원입니다: '
                               + ', '.join(no_image[:6]))
        for start in range(0, len(missing), MAX_AVATARS_PER_UPLOAD):
            chunk = missing[start:start + MAX_AVATARS_PER_UPLOAD]
            files = []
            for index, agent_id in enumerate(chunk):
                path = avatar_path(agent_id)
                files.append((f'files[{index}]', agent_id + '.png',
                              path.read_bytes(), 'image/png'))
            text = content or ('직원 Discord 프로필 아바타 등록 · '
                               'NEXUS 캐릭터 이미지 원본 · 재사용 웹훅')
            try:
                sent = self.rest.send_message(str(channel_id), text, files=files)
            except Exception as exc:
                raise ProfileError('프로필 이미지를 업로드할 수 없습니다: '
                                   + type(exc).__name__) from exc
            found = 0
            for row in (sent or {}).get('attachments') or []:
                name = str(row.get('filename') or '')
                agent_id = name[:-4] if name.endswith('.png') else name
                if agent_id in chunk and row.get('url'):
                    self.data['avatars'][agent_id] = {'url': str(row['url']),
                                                      'at': time.time()}
                    found += 1
            if found != len(chunk):
                raise ProfileError('업로드 응답에 프로필 이미지 URL이 '
                                   f'{found}/{len(chunk)}개만 있습니다')
        self.save()
        return {row: self.data['avatars'].get(row) for row in ids}

    # -- sending ----------------------------------------------------------
    def send(self, agent_id, channel_id, text, *, embeds=None, extra=None):
        """Post one real message as the employee and verify the API response."""
        agent_id = str(agent_id)
        webhook = self.webhook(channel_id)
        url = self.avatar_url(agent_id)
        if not url:
            raise ProfileError('직원 프로필 이미지 URL이 없습니다: ' + agent_id
                               + ' (아바타 등록을 먼저 실행하세요)')
        payload = {'content': str(text)[:2000],
                   'username': username_for(agent_id),
                   'avatar_url': url,
                   'allowed_mentions': {'parse': []}}
        if embeds:
            payload['embeds'] = embeds[:10]
        if extra:
            payload.update(extra)
        try:
            sent = self.rest.execute_webhook(webhook['id'], webhook['token'],
                                             payload, wait=True) or {}
        except Exception as exc:
            raise ProfileError('직원 웹훅 전송 실패(' + agent_id + '): '
                               + type(exc).__name__ + ': '
                               + str(exc)[:200]) from exc
        author = sent.get('author') or {}
        if not author.get('avatar') and sent.get('id'):
            # The execute response can omit the avatar hash; the stored message
            # is the authoritative record of what Discord actually applied.
            try:
                fetched = self.rest.message(
                    str(sent.get('channel_id') or channel_id), str(sent['id'])) or {}
                author = fetched.get('author') or author
            except Exception:
                pass
        if str(author.get('id')) != str(webhook['id']):
            raise ProfileError('웹훅 응답의 webhook_id가 다릅니다(' + agent_id + ')')
        if str(author.get('username') or '') != payload['username']:
            raise ProfileError('웹훅 응답의 표시 이름이 다릅니다: '
                               + str(author.get('username')))
        return {'id': str(sent.get('id') or ''),
                'channel_id': str(sent.get('channel_id') or channel_id),
                'webhook_id': str(author.get('id')),
                'username': author.get('username'),
                'avatar_hash': author.get('avatar'),
                'avatar_applied': bool(author.get('avatar')),
                'avatar_url_sha256': hashlib.sha256(url.encode('utf-8')).hexdigest()}
