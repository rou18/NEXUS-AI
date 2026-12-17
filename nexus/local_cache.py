"""Content-addressed cache for deterministic local model calls.

The cache is only used for `temperature=0` completions: the same model, system
prompt, user prompt, JSON schema and limits must produce the same object, so a
verified hit removes a duplicate call instead of changing behaviour. Keys are
re-derived on read, so an edited cache file is ignored rather than trusted.
"""
import hashlib
import json
import os
import time
from pathlib import Path

from .state import Blocked, canonical

TTL_SECONDS = 7 * 86400
MAX_ENTRY_BYTES = 200_000


def cache_key(*, model, system, user, schema, max_tokens, temperature, num_ctx):
    """Deterministic key for one bounded local completion request."""
    if not isinstance(model, str) or not model:
        raise Blocked('캐시 키에는 모델 이름이 필요합니다')
    if temperature != 0:
        raise Blocked('캐시는 temperature=0 결정적 호출에만 쓸 수 있습니다')
    material = canonical({'model': model, 'system': system, 'user': user,
                          'schema': schema, 'max_tokens': max_tokens,
                          'temperature': temperature, 'num_ctx': num_ctx})
    return hashlib.sha256(material.encode('utf-8')).hexdigest()


class Cache:
    """Durable, verify-on-read cache under the run's state folder."""

    def __init__(self, root, *, ttl=TTL_SECONDS, clock=None):
        if type(ttl) is not int or not 60 <= ttl <= 365 * 86400:
            raise Blocked('캐시 유효기간은 60초~1년이어야 합니다')
        self.root = Path(root).resolve() / 'local-cache'
        self.ttl = ttl
        self.clock = clock or time.time

    def path(self, key):
        return self.root / key[:2] / (key + '.json')

    def get(self, key, *, expected=None):
        """Return the cached object, or None when absent/stale/tampered."""
        try:
            payload = json.loads(self.path(key).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict) or payload.get('key') != key:
            return None
        if type(payload.get('at')) not in (int, float):
            return None
        if self.clock() - payload['at'] > self.ttl:
            return None
        value = payload.get('value')
        if not isinstance(value, dict) or not value:
            return None
        if payload.get('digest') != hashlib.sha256(
                canonical(value).encode('utf-8')).hexdigest():
            return None
        if expected is not None and not expected(value):
            return None
        return value

    def put(self, key, value, *, model=None):
        if not isinstance(value, dict) or not value:
            raise Blocked('빈 응답은 캐시에 저장하지 않습니다')
        body = canonical({'schema': 1, 'at': self.clock(), 'key': key,
                          'model': model, 'value': value,
                          'digest': hashlib.sha256(
                              canonical(value).encode('utf-8')).hexdigest()})
        if len(body.encode('utf-8')) > MAX_ENTRY_BYTES:
            raise Blocked('캐시 항목이 너무 큽니다')
        target = self.path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + '.' + str(os.getpid()) + '.tmp')
        temporary.write_text(body, encoding='utf-8')
        temporary.replace(target)
        return target

    def stats(self):
        files = list(self.root.rglob('*.json')) if self.root.exists() else []
        return {'entries': len(files),
                'bytes': sum(path.stat().st_size for path in files)}
