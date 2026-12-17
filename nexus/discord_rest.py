"""Discord REST v10 client for the NEXUS 대표 bot.

The bot token is read from the environment inside this module only. Nothing
here echoes it: errors carry the HTTP status and Discord's own description, and
the Authorization header is built per request and never logged or returned.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

API = 'https://discord.com/api/v10'
USER_AGENT = 'NexusBot (https://localhost, 1.0)'


class DiscordError(RuntimeError):
    """A Discord API call failed; the message never contains the token."""

    def __init__(self, status, description, *, retry_after=None):
        self.status = status
        self.description = description
        self.retry_after = retry_after
        super().__init__(f'Discord API {status}: {description}')


class Rest:
    """One HTTP client for channels, messages, interactions and commands."""

    def __init__(self, token=None, *, api=API, timeout=20, sleep=time.sleep):
        value = token if token is not None else os.environ.get('NEXUS_DISCORD_TOKEN')
        value = (value or '').strip()
        if not value:
            raise DiscordError(401, 'NEXUS_DISCORD_TOKEN 환경변수가 설정되어 있지 않습니다')
        self._token = value
        self.api = api.rstrip('/')
        self.timeout = timeout
        self._sleep = sleep

    # -- transport -------------------------------------------------------
    def _headers(self, content_type=None, reason=None, auth=True):
        headers = {'User-Agent': USER_AGENT}
        if auth:
            headers['Authorization'] = 'Bot ' + self._token
        if content_type:
            headers['Content-Type'] = content_type
        if reason:
            headers['X-Audit-Log-Reason'] = urllib.parse.quote(str(reason))[:400]
        return headers

    @staticmethod
    def _multipart(payload, files):
        boundary = 'nexus' + uuid.uuid4().hex
        chunks = [
            (f'--{boundary}\r\nContent-Disposition: form-data; '
             'name="payload_json"\r\nContent-Type: application/json\r\n\r\n'
             ).encode('utf-8'),
            json.dumps(payload or {}, ensure_ascii=False).encode('utf-8'),
        ]
        for index, item in enumerate(files):
            name, filename, content, content_type = item
            chunks.append(
                (f'\r\n--{boundary}\r\nContent-Disposition: form-data; '
                 f'name="{name}"; filename="{filename}"\r\n'
                 f'Content-Type: {content_type}\r\n\r\n').encode('utf-8'))
            chunks.append(content)
        chunks.append(f'\r\n--{boundary}--\r\n'.encode('utf-8'))
        return b''.join(chunks), 'multipart/form-data; boundary=' + boundary

    def request(self, method, path, *, payload=None, files=None, reason=None,
                retries=3, auth=True):
        url = str(path) if str(path).startswith('http') else self.api + path
        body, content_type = None, None
        if files:
            body, content_type = self._multipart(payload, files)
        elif payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            content_type = 'application/json'
        attempt = 0
        while True:
            attempt += 1
            headers = self._headers(content_type, reason, auth)
            request = urllib.request.Request(url, data=body, headers=headers,
                                             method=method)
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    raw = response.read()
                    return json.loads(raw.decode('utf-8')) if raw else None
            except urllib.error.HTTPError as exc:
                raw = exc.read()
                try:
                    parsed = json.loads(raw.decode('utf-8'))
                except ValueError:
                    parsed = {}
                description = str(parsed.get('message') or exc.reason or '')[:300]
                if exc.code == 429 and attempt <= retries:
                    self._sleep(float(parsed.get('retry_after') or 1.0))
                    continue
                if exc.code >= 500 and attempt <= retries:
                    self._sleep(min(2 ** attempt, 10))
                    continue
                raise DiscordError(exc.code, description,
                                   retry_after=parsed.get('retry_after')) from None
            except urllib.error.URLError as exc:
                if attempt <= retries:
                    self._sleep(min(2 ** attempt, 10))
                    continue
                raise DiscordError(0, 'Discord에 연결할 수 없습니다: '
                                   + str(getattr(exc, 'reason', exc))[:200]) from None

    # -- gateway-adjacent reads -----------------------------------------
    def me(self):
        return self.request('GET', '/users/@me')

    def application(self):
        return self.request('GET', '/applications/@me')

    def guild(self, guild_id):
        return self.request('GET', f'/guilds/{guild_id}?with_counts=true')

    def channels(self, guild_id):
        return self.request('GET', f'/guilds/{guild_id}/channels')

    def roles(self, guild_id):
        return self.request('GET', f'/guilds/{guild_id}/roles')

    def member(self, guild_id, user_id):
        return self.request('GET', f'/guilds/{guild_id}/members/{user_id}')

    def messages(self, channel_id, limit=1):
        return self.request('GET', f'/channels/{channel_id}/messages?limit={int(limit)}')

    def message(self, channel_id, message_id):
        return self.request('GET', f'/channels/{channel_id}/messages/{message_id}')

    # -- guild / channel management --------------------------------------
    def edit_guild(self, guild_id, payload, *, reason=None):
        return self.request('PATCH', f'/guilds/{guild_id}', payload=payload,
                            reason=reason)

    def create_channel(self, guild_id, payload, *, reason=None):
        return self.request('POST', f'/guilds/{guild_id}/channels',
                            payload=payload, reason=reason)

    def edit_channel(self, channel_id, payload, *, reason=None):
        return self.request('PATCH', f'/channels/{channel_id}', payload=payload,
                            reason=reason)

    def delete_channel(self, channel_id, *, reason=None):
        return self.request('DELETE', f'/channels/{channel_id}', reason=reason)

    # -- messages ---------------------------------------------------------
    def send_message(self, channel_id, content='', *, files=None, embeds=None,
                     components=None, allowed_mentions=None, reason=None):
        payload = {'content': str(content)[:2000],
                   'allowed_mentions': allowed_mentions or {'parse': []}}
        if embeds:
            payload['embeds'] = embeds[:10]
        if components:
            payload['components'] = components[:5]
        return self.request('POST', f'/channels/{channel_id}/messages',
                            payload=payload, files=files, reason=reason)

    def edit_message(self, channel_id, message_id, content=None, *, embeds=None,
                     components=None):
        payload = {}
        if content is not None:
            payload['content'] = str(content)[:2000]
        if embeds is not None:
            payload['embeds'] = embeds[:10]
        if components is not None:
            payload['components'] = components[:5]
        return self.request('PATCH', f'/channels/{channel_id}/messages/{message_id}',
                            payload=payload)

    def delete_message(self, channel_id, message_id):
        return self.request('DELETE', f'/channels/{channel_id}/messages/{message_id}')

    # -- application commands and interactions ----------------------------
    def register_commands(self, application_id, guild_id, commands):
        return self.request(
            'PUT', f'/applications/{application_id}/guilds/{guild_id}/commands',
            payload=list(commands))

    def interaction_response(self, interaction_id, token, payload):
        path = (f'/interactions/{interaction_id}/{token}/callback')
        return self.request('POST', path, payload=payload)

    def edit_interaction_response(self, application_id, token, payload):
        """Replace the deferred original response (PATCH .../messages/@original)."""
        path = f'/webhooks/{application_id}/{token}/messages/@original'
        return self.request('PATCH', path, payload=payload)

    # -- channel webhooks (employee identity, never a second bot) ----------
    def channel_webhooks(self, channel_id):
        return self.request('GET', f'/channels/{channel_id}/webhooks')

    def create_webhook(self, channel_id, payload):
        return self.request('POST', f'/channels/{channel_id}/webhooks',
                            payload=payload)

    def execute_webhook(self, webhook_id, token, payload, *, wait=True):
        """Execute as the webhook: no bot Authorization header is sent."""
        path = f'/webhooks/{webhook_id}/{token}' + ('?wait=true' if wait else '')
        return self.request('POST', path, payload=payload, auth=False)
