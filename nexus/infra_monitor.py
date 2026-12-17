"""Read-only reader for the existing NEXUS-INFRA monitoring report.

The report schema belongs to NEXUS-INFRA and was not available on this host, so
nothing here assumes it. Every metric is read through a list of accepted
aliases at either the top level or one nested object, and anything absent is
reported as ``unknown`` — never as healthy and never as zero.

Two rules matter for safety:

* a missing, unparsable or stale report cannot be shown as a current healthy
  state; freshness is decided from the report's own timestamp against a TTL,
* a fault is recorded once per transition. Polling the same broken report every
  minute must not append the same failure event forever.

The reader never writes to the report, never modifies the monitoring scripts or
the scheduler, and never reads a credential field.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .platform_support import load_json, atomic_write_json
from .state import Blocked

MONITOR_SCHEMA = 1
DEFAULT_TTL = 300.0
UNKNOWN = 'unknown'

# Component -> accepted key spellings. A real report may nest the components
# under 'nodes', 'hosts' or 'components'; all three are searched.
# The Windows worker's real report (read on 2026-12-12) uses nested objects
# such as `master.cpu_ollama.ok` and `master.root_disk_used_percent`. Those
# paths come first; the generic spellings stay as a fallback for a future
# NEXUS-INFRA revision, so an unknown future shape degrades to unknown rather
# than to a wrong reading.
COMPONENTS = {
    'master': ('master.status', 'master_status', 'master_node', 'server'),
    # The worker writes the report itself, so the top-level status is the
    # worker's own status. The exact key used is always recorded in `key`.
    'worker': ('worker.status', 'worker_status', 'node.status', 'status'),
    'cpu': ('cpu', 'cpu_usage', 'cpu_percent', 'master.cpu_load'),
    'ram': ('ram', 'memory', 'ram_usage', 'memory_percent'),
    'gpu': ('gpu', 'gpu_usage', 'gpu_percent', 'gpu_load'),
    'vram': ('vram', 'vram_usage', 'vram_percent', 'gpu_memory'),
    'disk': ('master.root_disk_used_percent', 'windows_disk.used_percent',
             'disk', 'disk_usage', 'disk_percent'),
    'ollama': ('ollama', 'master.cpu_ollama', 'local_ollama', 'ollama_status'),
    'ssh_tunnel': ('ssh_tunnel', 'tunnel', 'ssh', 'reverse_tunnel'),
    'gpu_ollama': ('master.gpu_ollama', 'gpu_ollama'),
    'models': ('models', 'model_availability', 'master.cpu_ollama.models',
               'master.gpu_ollama.models', 'ollama_models'),
}
TIME_KEYS = ('timestamp_utc', 'generated_at', 'checked_at', 'timestamp',
             'time', 'updated_at', 'reported_at', 'collected_at')
CONTAINERS = ('nodes', 'hosts', 'components', 'status', 'metrics', 'system')


def _get(raw, path):
    """Dotted lookup; returns ``(value, found)`` so a false value is kept."""
    node = raw
    for part in str(path).split('.'):
        if not isinstance(node, dict) or part not in node:
            return None, False
        node = node[part]
    return node, True


def _find(raw, aliases):
    """Locate a key by dotted path, then in one of the known containers."""
    if not isinstance(raw, dict):
        return None, None
    for alias in aliases:
        value, found = _get(raw, alias)
        if found:
            return value, alias
    for container in CONTAINERS:
        value = raw.get(container)
        if isinstance(value, dict):
            for alias in aliases:
                if alias in value:
                    return value[alias], f'{container}.{alias}'
    return None, None


def _state(value):
    """Normalise a component value to a small, explicit vocabulary."""
    if value is None:
        return {'state': UNKNOWN, 'value': None}
    if isinstance(value, bool):
        return {'state': 'ok' if value else 'bad', 'value': value}
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # A bare number is a measurement, not a health flag: a GPU at 0% is
        # idle, not offline. Health is only claimed for explicit booleans or
        # status words.
        return {'state': 'value', 'value': value}
    if isinstance(value, (list, tuple)):
        numbers = [item for item in value
                   if isinstance(item, (int, float)) and not isinstance(item, bool)]
        if numbers and len(numbers) == len(value):
            return {'state': 'value', 'value': numbers[0],
                    'series': len(numbers)}
        if all(isinstance(item, str) for item in value):
            # A model inventory is a measured value, not a health claim.
            return {'state': 'value', 'value': list(value), 'count': len(value)}
        return {'state': UNKNOWN, 'value': value}
    if isinstance(value, dict):
        inner = {key: value.get(key) for key in
                 ('online', 'ok', 'healthy', 'status', 'state', 'reachable')}
        for key in ('online', 'ok', 'healthy', 'reachable'):
            if isinstance(inner[key], bool):
                return {'state': 'ok' if inner[key] else 'bad', 'value': value}
        for key in ('status', 'state'):
            text = inner[key]
            if isinstance(text, str) and text.strip():
                lowered = text.strip().lower()
                good = any(marker in lowered for marker in
                           ('ok', 'online', 'up', 'running', 'healthy', 'pass'))
                bad = any(marker in lowered for marker in
                          ('fail', 'down', 'offline', 'error', 'unreachable',
                           'stopped'))
                return {'state': 'ok' if good else 'bad' if bad else UNKNOWN,
                        'value': value, 'text': text[:120]}
        return {'state': UNKNOWN, 'value': value}
    text = str(value).strip()
    if not text:
        return {'state': UNKNOWN, 'value': value}
    lowered = text.lower()
    if any(marker in lowered for marker in ('ok', 'online', 'up', 'running',
                                            'healthy', 'pass')):
        return {'state': 'ok', 'value': text}
    if any(marker in lowered for marker in ('fail', 'down', 'offline', 'error',
                                            'unreachable', 'stopped', 'bad')):
        return {'state': 'bad', 'value': text}
    return {'state': UNKNOWN, 'value': text}


def derived(raw):
    """Metrics the report provides as raw numbers, computed here explicitly.

    RAM and disk percentages are arithmetic on two measured values and are
    marked ``derived: true``. GPU and VRAM utilisation are *not* present in the
    real report, so they stay unknown rather than being invented.
    """
    values = {}
    pairs = (('master.memory_total_gib', 'master.memory_available_gib'),
             ('windows_memory.total_gib', 'windows_memory.free_gib'))
    for total_key, free_key in pairs:
        total, ok_total = _get(raw, total_key)
        free, ok_free = _get(raw, free_key)
        if (ok_total and ok_free and isinstance(total, (int, float))
                and isinstance(free, (int, float)) and total > 0):
            values['ram'] = {'state': 'value',
                             'value': round(max(0.0, 1 - free / total) * 100, 1),
                             'unit': 'percent', 'derived': True,
                             'key': f'{total_key}/{free_key}'}
            break
    for key in ('master.root_disk_used_percent', 'windows_disk.used_percent'):
        value, found = _get(raw, key)
        if found and isinstance(value, (int, float)):
            values['disk'] = {'state': 'value', 'value': value,
                              'unit': 'percent', 'key': key}
            break
    value, found = _get(raw, 'master.cpu_load')
    if found and isinstance(value, list) and value \
            and isinstance(value[0], (int, float)):
        values['cpu'] = {'state': 'value', 'value': value[0],
                         'unit': 'load1', 'key': 'master.cpu_load'}
    return values


class Monitor:
    """One report path, one TTL and one deduplicated transition history."""

    def __init__(self, path=None, *, ttl=DEFAULT_TTL, clock=time.time,
                 state_path=None):
        from .platform_support import infra_report_path
        self.path = Path(path) if path is not None else infra_report_path()
        if type(ttl) not in (int, float) or not 0 < ttl <= 7 * 86400:
            raise Blocked('모니터링 유효기간은 0~7일이어야 합니다')
        self.ttl = float(ttl)
        self._clock = clock
        self.state_path = Path(state_path) if state_path is not None else None

    def read(self):
        """Parse and normalise the report; never raises on bad input."""
        result = {
            'schema': MONITOR_SCHEMA,
            'path': str(self.path),
            'read_at': self._clock(),
            'exists': self.path.is_file(),
            'valid': False,
            'fresh': False,
            'age_seconds': None,
            'ttl_seconds': self.ttl,
            'reported_at': None,
            'health': UNKNOWN,
            'components': {},
            'problems': [],
            'source': 'read-only NEXUS-INFRA report',
        }
        if not result['exists']:
            return self._blank(result, '모니터링 보고서가 없습니다')
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeDecodeError) as exc:
            return self._blank(result, '보고서를 읽을 수 없습니다: '
                                      + type(exc).__name__)
        except ValueError:
            return self._blank(result, '보고서 JSON 형식이 올바르지 않습니다')
        if not isinstance(raw, dict):
            return self._blank(result, '보고서 최상위가 객체가 아닙니다')
        result['valid'] = True
        reported, key = _find(raw, TIME_KEYS)
        if isinstance(reported, (int, float)):
            result['reported_at'] = float(reported)
            result['reported_key'] = key
        elif isinstance(reported, str):
            from datetime import datetime
            text = reported.replace('Z', '+00:00')
            for parser in (datetime.fromisoformat,):
                try:
                    result['reported_at'] = parser(text).timestamp()
                    result['reported_key'] = key
                except (TypeError, ValueError):
                    continue
        else:
            result['problems'].append(
                '보고서 생성 시각이 없습니다: 현재 상태로 표시하지 않습니다')
        if result['reported_at'] is not None:
            age = self._clock() - result['reported_at']
            result['age_seconds'] = round(age, 1)
            result['fresh'] = -self.ttl <= age <= self.ttl
            if not result['fresh']:
                result['problems'].append(
                    f'보고서가 오래되었습니다: {int(age)}초 > 유효기간 '
                    f'{int(self.ttl)}초')
        else:
            result['fresh'] = False
        computed = derived(raw)
        for name, aliases in COMPONENTS.items():
            value, found = _find(raw, aliases)
            row = _state(value)
            if row['state'] == UNKNOWN and name in computed:
                row = dict(computed[name])
                found = row.get('key')
            row['key'] = found
            row['stale'] = not result['fresh']
            result['components'][name] = row
        health, unknown = self._health(result['components'])
        result['unknown_metrics'] = unknown
        if not result['fresh']:
            # Stale data is still shown as the last known value, but health is
            # not restated as current: the caller must not treat it as healthy.
            result['health'] = UNKNOWN
            result['last_known_health'] = health
        else:
            result['health'] = health
        return result

    @staticmethod
    def _blank(result, problem):
        """A report that cannot be read makes every metric unknown, explicitly."""
        result['problems'].append(problem)
        result['components'] = {
            name: {'state': UNKNOWN, 'value': None, 'key': None, 'stale': True}
            for name in COMPONENTS}
        result['unknown_metrics'] = sorted(COMPONENTS)
        result['health'] = UNKNOWN
        return result

    @staticmethod
    def _health(components):
        """A fault is never hidden by an unknown metric; it is never invented."""
        states = [row['state'] for row in components.values()]
        unknown = sorted(name for name, row in components.items()
                         if row['state'] == UNKNOWN)
        if 'bad' in states:
            return 'degraded', unknown
        if 'ok' not in states:
            return UNKNOWN, unknown
        return ('partial' if unknown else 'ok'), unknown

    def poll(self):
        """Read once and record only new fault/recovery transitions."""
        status = self.read()
        previous = load_json(self.state_path, {}) if self.state_path else {}
        previous = previous if isinstance(previous, dict) else {}
        known = previous.get('components') or {}
        events = []
        current = {}
        for name, row in status['components'].items():
            state = row['state']
            if state in ('ok', 'bad'):
                current[name] = state
                before = known.get(name)
                if before is not None and before != state:
                    events.append({'component': name, 'from': before,
                                   'to': state,
                                   'kind': 'recovered' if state == 'ok' else 'failed',
                                   'at': status['read_at']})
            elif name in known:
                # Unknown does not erase a known fault, but it must not be
                # reported as a recovery either.
                current[name] = known[name]
        if status['health'] == 'ok':
            status['recovery_at'] = status['read_at']
        status['events'] = events
        if self.state_path is not None:
            history = previous.get('events') or []
            history.extend(events)
            atomic_write_json(self.state_path, {
                'schema': MONITOR_SCHEMA,
                'updated_at': status['read_at'],
                'components': current,
                'events': history[-200:],
            })
        return status

    def history(self, limit=50):
        if self.state_path is None:
            return []
        value = load_json(self.state_path, {}) or {}
        return (value.get('events') or [])[-limit:]
