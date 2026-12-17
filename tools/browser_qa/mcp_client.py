"""Minimal MCP stdio client (newline-delimited JSON-RPC).

No third-party dependency: the browser trial only needs initialize,
tools/list and tools/call, which the MCP stdio transport carries as
newline-delimited JSON.
"""
import json
import subprocess


class MCPError(RuntimeError):
    pass


class Client:
    def __init__(self, command, cwd=None, env=None, timeout=120):
        self.process = subprocess.Popen(
            command, cwd=cwd, env=env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding='utf-8', errors='replace', bufsize=1)
        self.timeout = timeout
        self._id = 0

    def _send(self, message):
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + '\n')
        self.process.stdin.flush()

    def _read(self):
        line = self.process.stdout.readline()
        if not line:
            stderr = self.process.stderr.read()
            raise MCPError('MCP server closed the stream: ' + stderr[-2000:])
        return json.loads(line)

    def request(self, method, params=None):
        self._id += 1
        ident = self._id
        self._send({'jsonrpc': '2.0', 'id': ident, 'method': method,
                    'params': params or {}})
        while True:
            message = self._read()
            if message.get('id') != ident:
                continue
            if 'error' in message:
                raise MCPError(str(message['error']))
            return message.get('result')

    def notify(self, method, params=None):
        self._send({'jsonrpc': '2.0', 'method': method, 'params': params or {}})

    def initialize(self):
        result = self.request('initialize', {
            'protocolVersion': '2024-11-05',
            'capabilities': {},
            'clientInfo': {'name': 'nexus-qa-trial', 'version': '1.0'}})
        self.notify('notifications/initialized')
        return result

    def tools(self):
        return self.request('tools/list').get('tools', [])

    def call(self, name, arguments=None):
        result = self.request('tools/call', {'name': name,
                                             'arguments': arguments or {}})
        if result.get('isError'):
            raise MCPError('tool %s failed: %s' % (name, text(result)))
        return result

    def close(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=10)
        return self.process.returncode


def text(result):
    parts = []
    for item in result.get('content') or []:
        if isinstance(item, dict):
            parts.append(str(item.get('text') or ''))
    return '\n'.join(parts)
