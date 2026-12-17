"""Discord Gateway v10 client built on the standard library only.

No open port is required: the bot dials out to Discord over TLS and keeps one
WebSocket. The token is used in IDENTIFY/RESUME payloads and never logged.

Intents: GUILDS (1) and GUILD_MESSAGES (512). The message-content intent is
deliberately absent because the application does not have it enabled; slash
commands (INTERACTION_CREATE) are dispatched without it.
"""
import base64
import json
import os
import socket
import ssl
import struct
import threading
import time
from urllib.parse import urlsplit

GATEWAY_URL = 'wss://gateway.discord.gg/?v=10&encoding=json'
INTENT_GUILDS = 1
INTENT_GUILD_MESSAGES = 1 << 9
DEFAULT_INTENTS = INTENT_GUILDS | INTENT_GUILD_MESSAGES


class GatewayError(RuntimeError):
    """The gateway connection could not continue; reconnect is required."""


class SocketConnection:
    """Minimal RFC 6455 client: text frames, ping/pong and close only."""

    def __init__(self, url, *, timeout=60):
        parts = urlsplit(url)
        secure = parts.scheme == 'wss'
        host = parts.hostname
        if not host:
            raise GatewayError('게이트웨이 주소가 올바르지 않습니다')
        port = parts.port or (443 if secure else 80)
        raw = socket.create_connection((host, port), timeout=timeout)
        if secure:
            raw = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
        self.sock = raw
        key = base64.b64encode(os.urandom(16)).decode('ascii')
        path = parts.path or '/'
        if parts.query:
            path += '?' + parts.query
        lines = [f'GET {path} HTTP/1.1', f'Host: {host}:{port}',
                 'Upgrade: websocket', 'Connection: Upgrade',
                 f'Sec-WebSocket-Key: {key}', 'Sec-WebSocket-Version: 13', '', '']
        self.sock.sendall('\r\n'.join(lines).encode('ascii'))
        head = b''
        while b'\r\n\r\n' not in head:
            chunk = self.sock.recv(1024)
            if not chunk:
                raise GatewayError('게이트웨이 핸드셰이크 응답이 없습니다')
            head += chunk
            if len(head) > 16384:
                raise GatewayError('게이트웨이 핸드셰이크 응답이 너무 큽니다')
        status = head.split(b'\r\n', 1)[0]
        if b' 101 ' not in status:
            raise GatewayError('게이트웨이 핸드셰이크 실패: '
                               + status.decode('latin-1')[:80])
        self._buffer = head.split(b'\r\n\r\n', 1)[1]

    def _read(self, size):
        while len(self._buffer) < size:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise GatewayError('게이트웨이가 연결을 닫았습니다')
            self._buffer += chunk
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data

    def _send_frame(self, opcode, payload=b''):
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack('!H', length)
        else:
            header.append(0x80 | 127)
            header += struct.pack('!Q', length)
        mask = os.urandom(4)
        header += mask
        masked = bytes(byte ^ mask[index % 4]
                       for index, byte in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def send_json(self, value):
        self._send_frame(1, json.dumps(value, separators=(',', ':')).encode('utf-8'))

    def _frame(self):
        first, second = self._read(2)
        opcode = first & 0x0F
        length = second & 0x7F
        if length == 126:
            length = struct.unpack('!H', self._read(2))[0]
        elif length == 127:
            length = struct.unpack('!Q', self._read(8))[0]
        if second & 0x80:
            mask = self._read(4)
            payload = bytes(byte ^ mask[index % 4]
                            for index, byte in enumerate(self._read(length)))
        else:
            payload = self._read(length)
        return opcode, payload

    def recv_json(self):
        buffer = b''
        while True:
            opcode, payload = self._frame()
            if opcode == 0x9:  # ping -> pong
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x8:
                return None
            if opcode == 0x0:
                buffer += payload
            else:
                buffer = payload
            try:
                return json.loads(buffer.decode('utf-8'))
            except (UnicodeDecodeError, ValueError):
                continue  # a fragmented message; wait for the continuation

    def close(self):
        try:
            self._send_frame(0x8, b'\x03\xe8')
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class Gateway:
    """Identify, heartbeat, resume and dispatch one gateway session at a time."""

    def __init__(self, token=None, *, url=GATEWAY_URL, intents=DEFAULT_INTENTS,
                 connect=None, on_event=None, logger=None, sleep=time.sleep):
        value = token if token is not None else os.environ.get('NEXUS_DISCORD_TOKEN')
        value = (value or '').strip()
        if not value:
            raise GatewayError('NEXUS_DISCORD_TOKEN 환경변수가 설정되어 있지 않습니다')
        self._token = value
        self.url = url
        self.intents = int(intents)
        self.connect = connect or SocketConnection
        self.on_event = on_event or (lambda name, data: None)
        self.log = logger or (lambda message: None)
        self._sleep = sleep
        self._lock = threading.Lock()
        self._socket = None
        self._seq = None
        self._session = None
        self._resume_url = None
        self._heartbeat_stop = threading.Event()

    # -- sending ---------------------------------------------------------
    def _send(self, payload):
        with self._lock:
            sock = self._socket
            if sock is not None:
                sock.send_json(payload)

    def identify(self):
        self._send({'op': 2, 'd': {
            'token': self._token, 'intents': self.intents,
            'properties': {'os': 'windows', 'browser': 'nexus', 'device': 'nexus'}}})

    def _heartbeat_loop(self, interval_ms):
        while not self._heartbeat_stop.wait(max(interval_ms, 1000) / 1000.0):
            try:
                self._send({'op': 1, 'd': self._seq})
            except (OSError, GatewayError):
                return

    # -- receiving -------------------------------------------------------
    def _handle(self, payload):
        op = payload.get('op')
        if op == 0:
            name = payload.get('t') or ''
            data = payload.get('d') or {}
            if payload.get('s') is not None:
                self._seq = payload['s']
            if name == 'READY':
                self._session = data.get('session_id')
                base = data.get('resume_gateway_url')
                if base:
                    self._resume_url = base.rstrip('/') + '/?v=10&encoding=json'
                self.log('게이트웨이 READY · ' + str((data.get('user') or {}).get('username')))
            elif name == 'RESUMED':
                self.log('게이트웨이 세션 재개 완료')
            self.on_event(name, data)
        elif op == 1:
            self._send({'op': 1, 'd': self._seq})
        elif op == 7:
            raise GatewayError('게이트웨이 재접속 요청')
        elif op == 9:
            # Invalid session: a RESUME would be refused, identify again.
            self._session = None
            self._seq = None
            self.identify()

    def pump(self, *, stop=None, max_events=None):
        """Run one connection until close/stop; returns the dispatch count."""
        stop = stop or (lambda: False)
        self._socket = self.connect(self._resume_url or self.url)
        seen = 0
        try:
            hello = self._socket.recv_json()
            if not hello or hello.get('op') != 10:
                raise GatewayError('HELLO를 받지 못했습니다')
            interval = float((hello.get('d') or {}).get('heartbeat_interval') or 41250)
            self._heartbeat_stop.clear()
            thread = threading.Thread(target=self._heartbeat_loop, args=(interval,),
                                      daemon=True)
            thread.start()
            if self._session and self._seq is not None:
                self._send({'op': 6, 'd': {'token': self._token,
                                           'session_id': self._session,
                                           'seq': self._seq}})
            else:
                self.identify()
            while not stop():
                payload = self._socket.recv_json()
                if payload is None:
                    break
                self._handle(payload)
                if payload.get('op') == 0:
                    seen += 1
                    if max_events is not None and seen >= max_events:
                        break
        finally:
            self._heartbeat_stop.set()
            sock, self._socket = self._socket, None
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
        return seen

    def run(self, *, stop=None, max_attempts=5, backoff=2.0):
        """Reconnect with backoff; RESUME when a session id was stored."""
        stop = stop or (lambda: False)
        attempts = 0
        while not stop() and attempts < max_attempts:
            attempts += 1
            try:
                self.pump(stop=stop)
            except (OSError, GatewayError) as exc:
                self.log('게이트웨이 연결 종료: ' + type(exc).__name__)
                if attempts >= max_attempts:
                    break
                self._sleep(min(backoff * attempts, 15))
        return attempts
