"""Local-only distributed compute manager for MASTER and WORKER Ollama nodes.

The manager reads the existing configuration system, probes each configured
Ollama endpoint from loopback only, and assigns an installed, non-cloud model
to a workload. It never accepts a remote host, never pulls a model, never
starts inference itself and never transmits task content. Every value it
reports is either measured from `/api/tags` or explicitly marked unknown.

SPRINT 36 scope:
  * node online/offline + model inventory + measured probe latency
  * failure threshold and cooldown so one dead node cannot spin forever
  * per-node concurrency and VRAM guards
  * workload -> node/model assignment with a fail-closed "wait" result
  * cloud model exclusion at both assignment and request time
"""
import copy
import http.client
import json
import threading
import time
from urllib.parse import urlsplit

from .state import Blocked, canonical

CLOUD_MARKERS = ('cloud', 'remote')
LOOPBACK_HOSTS = ('127.0.0.1', 'localhost', '::1')
DEFAULT_TIMEOUTS = {
    'probe_seconds': 3.0,
    'queue_seconds': 600.0,
    'request_seconds': 300.0,
}

# These defaults are the documented SPRINT 36 policy, not a hidden constant:
# every field can be overridden under the `compute` key of the normal config.
DEFAULT_CONFIG = {
    'nodes': {
        'master': {
            'endpoint': 'http://127.0.0.1:11435',
            'role': 'cpu', 'max_concurrency': 1,
            'ram_gb': 16, 'vram_gb': 0,
        },
        'worker': {
            'endpoint': 'http://127.0.0.1:11436',
            'role': 'gpu', 'max_concurrency': 1,
            'ram_gb': 32, 'vram_gb': 16,
        },
    },
    'assignments': {
        'classify': [
            {'node': 'master', 'model': 'qwen3:4b'},
            {'node': 'master', 'model': 'qwen3:8b'},
        ],
        'content': [
            {'node': 'worker', 'model': 'qwen3:8b'},
            {'node': 'worker', 'model': 'gemma4:12b'},
            {'node': 'master', 'model': 'qwen3:8b'},
            {'node': 'master', 'model': 'qwen3:4b'},
        ],
        # Code work needs the high-performance GPU model. There is deliberately
        # no CPU fallback: the task waits for the WORKER instead of producing a
        # low-quality result that would then need a full re-run.
        'code': [
            {'node': 'worker', 'model': 'qwen2.5-coder:14b'},
            {'node': 'worker', 'model': 'qwen3:8b'},
            {'node': 'worker', 'model': 'gemma4:12b'},
        ],
    },
    'workloads': {
        'project': 'code', 'local_app': 'code', 'dev': 'code',
        'blog': 'content', 'youtube': 'content', 'investment': 'content',
        'collaboration': 'content', 'production': 'content', 'report': 'content',
        'review': 'content', 'shorts': 'content', 'video': 'content',
        'classify': 'classify',
    },
    'model_vram_gb': {
        'qwen3:4b': 3.0, 'qwen3:8b': 6.0,
        'gemma4:12b': 9.0, 'qwen2.5-coder:14b': 11.0,
    },
    # Per-model slots are separate from the per-node limit: the GPU can be
    # raised to two light jobs without ever running two coder instances.
    'model_concurrency': {
        'qwen2.5-coder:14b': 1, 'gemma4:12b': 1,
    },
    # A model with no declared size cannot be checked against the VRAM budget,
    # so at most this many of them may share a GPU at once. It is a slot limit,
    # not an invented VRAM figure: nothing here is reported as measured memory.
    'unknown_vram_slots': 1,
    'timeouts': DEFAULT_TIMEOUTS,
    'probe_interval_seconds': 30.0,
    'wait_retry_seconds': 15.0,
    'failure_threshold': 3,
    'cooldown_seconds': 60.0,
    'vram_safety_ratio': 0.85,
}


def _loopback(endpoint):
    """Return (host, port) only for a credential-free loopback HTTP URL."""
    if not isinstance(endpoint, str):
        raise Blocked('연산 노드 주소는 문자열이어야 합니다')
    parts = urlsplit(endpoint)
    if parts.scheme != 'http' or parts.username or parts.password or parts.query:
        raise Blocked('연산 노드는 인증 없는 로컬 http 주소만 허용합니다')
    host = (parts.hostname or '').lower()
    if host not in LOOPBACK_HOSTS:
        raise Blocked('연산 노드는 루프백 주소만 허용합니다: ' + endpoint)
    try:
        port = parts.port
    except ValueError as exc:
        raise Blocked('연산 노드 포트가 올바르지 않습니다') from exc
    if not port or not 0 < port < 65536:
        raise Blocked('연산 노드 포트가 필요합니다')
    return host, port


def is_cloud_model(name):
    """A cloud/remote tag is never a local compute candidate."""
    text = str(name or '').strip().lower()
    if not text:
        return True
    if '://' in text or '/' in text.split(':')[0] and '@' in text:
        return True
    return any(marker in text for marker in CLOUD_MARKERS)


def _merge(base, override):
    override = override or {}
    result = {}
    # Stable order matters: status output and fallback order are observed.
    for key in list(base) + [key for key in override if key not in base]:
        if key in base and key in override:
            left, right = base[key], override[key]
            result[key] = (_merge(left, right)
                           if isinstance(left, dict) and isinstance(right, dict)
                           else right)
        elif key in base:
            result[key] = base[key]
        else:
            result[key] = override[key]
    return result


def _cpu_resident(node, model):
    if node['role'] != 'gpu':
        return False
    return node['gpu_state'] == 'cpu_only' or any(
        row.get('name') == model and
        (type(row.get('size_vram')) is not int or row['size_vram'] <= 0)
        for row in node.get('loaded') or ())


class ComputeManager:
    """Stateful, in-process coordinator for the two local Ollama nodes."""

    def __init__(self, config=None, *, clock=None, probe=None,
                 exact_nodes=False):
        self.config = _merge(DEFAULT_CONFIG, config or {})
        # An environment profile describes the whole machine. Merging would
        # keep the default master/worker nodes and count one physical GPU
        # twice, so the caller can replace the node map exactly.
        if exact_nodes:
            nodes = (config or {}).get('nodes')
            if not isinstance(nodes, dict) or not nodes:
                raise Blocked('연산 노드 설정이 없습니다')
            self.config['nodes'] = copy.deepcopy(nodes)
            assignments = config.get('assignments')
            if isinstance(assignments, dict) and assignments:
                self.config['assignments'] = copy.deepcopy(assignments)
        self._validate()
        self._clock = clock or time.monotonic
        self._wall = time.time
        self._probe_fn = probe or self._http_probe
        self._lock = threading.RLock()
        self._condition = threading.Condition(self._lock)
        self._nodes = {}
        for name, node in self.config['nodes'].items():
            host, port = _loopback(node['endpoint'])
            self._nodes[name] = {
                'name': name, 'endpoint': node['endpoint'], 'host': host,
                'port': port, 'role': node.get('role'), 'online': False,
                'models': [], 'model_details': {}, 'latency_ms': None,
                'last_checked': 0.0, 'measured_at': None, 'last_error': None,
                'consecutive_failures': 0, 'cooldown_until': 0.0,
                'next_probe_at': 0.0,
                'active': 0, 'reserved_vram_gb': 0.0, 'model_active': {},
                'unknown_active': 0, 'loaded': None, 'gpu_state': 'unknown',
            }
        self._endpoint_index = {
            (node['host'], node['port']): name
            for name, node in self._nodes.items()
        }

    # -- configuration ----------------------------------------------------
    def _validate(self):
        nodes = self.config.get('nodes')
        if not isinstance(nodes, dict) or not nodes:
            raise Blocked('연산 노드 설정이 없습니다')
        for name, node in nodes.items():
            if not isinstance(name, str) or not name:
                raise Blocked('연산 노드 이름이 올바르지 않습니다')
            if not isinstance(node, dict):
                raise Blocked('연산 노드 설정 형식 오류')
            _loopback(node.get('endpoint'))
            limit = node.get('max_concurrency', 1)
            if type(limit) is not int or not 1 <= limit <= 8:
                raise Blocked('노드 동시 실행 수는 1~8이어야 합니다')
            for key in ('ram_gb', 'vram_gb'):
                value = node.get(key, 0)
                if type(value) not in (int, float) or value < 0:
                    raise Blocked(f'노드 {key} 값이 올바르지 않습니다')
        assignments = self.config.get('assignments')
        if not isinstance(assignments, dict) or not assignments:
            raise Blocked('모델 배정 설정이 없습니다')
        known = set(nodes)
        for kind, rows in assignments.items():
            if not isinstance(rows, list) or not rows:
                raise Blocked(f'모델 배정 목록이 비었습니다: {kind}')
            for row in rows:
                if (not isinstance(row, dict) or row.get('node') not in known
                        or not isinstance(row.get('model'), str)
                        or is_cloud_model(row['model'])):
                    raise Blocked(f'모델 배정 항목이 올바르지 않습니다: {kind}')
        timeouts = self.config.get('timeouts')
        if not isinstance(timeouts, dict):
            raise Blocked('연산 타임아웃 설정 형식 오류')
        for key in ('probe_seconds', 'queue_seconds', 'request_seconds'):
            value = timeouts.get(key)
            if type(value) not in (int, float) or not 0 < value <= 3600:
                raise Blocked(f'연산 타임아웃 값이 올바르지 않습니다: {key}')
        threshold = self.config.get('failure_threshold')
        if type(threshold) is not int or not 1 <= threshold <= 100:
            raise Blocked('실패 임계값은 1~100이어야 합니다')
        interval = self.config.get('probe_interval_seconds')
        if type(interval) not in (int, float) or not 0 <= interval <= 3600:
            raise Blocked('상태 확인 주기는 0~3600초여야 합니다')
        retry = self.config.get('wait_retry_seconds')
        if type(retry) not in (int, float) or not 1 <= retry <= 3600:
            raise Blocked('대기 재시도 주기는 1~3600초여야 합니다')
        ratio = self.config.get('vram_safety_ratio')
        if type(ratio) not in (int, float) or not 0 < ratio <= 1:
            raise Blocked('VRAM 안전 비율은 0~1이어야 합니다')
        limits = self.config.get('model_concurrency')
        if not isinstance(limits, dict):
            raise Blocked('모델별 동시 실행 설정 형식 오류')
        for model, value in limits.items():
            if (not isinstance(model, str) or is_cloud_model(model)
                    or type(value) is not int or not 1 <= value <= 8):
                raise Blocked('모델별 동시 실행 수는 1~8이어야 합니다: ' + str(model))
        slots = self.config.get('unknown_vram_slots')
        if type(slots) is not int or not 1 <= slots <= 8:
            raise Blocked('크기를 모르는 모델 슬롯 수는 1~8이어야 합니다')

    @classmethod
    def from_config(cls, config):
        """Build from the normal config file, or return None when not enabled."""
        value = (config or {}).get('compute') if isinstance(config, dict) else None
        if value is None:
            return None
        if not isinstance(value, dict):
            raise Blocked('compute 설정 형식이 올바르지 않습니다')
        return cls(value)

    # -- probing ----------------------------------------------------------
    def _http_probe(self, node):
        timeout = float(self.config['timeouts']['probe_seconds'])
        conn = http.client.HTTPConnection(node['host'], node['port'], timeout=timeout)
        try:
            conn.request('GET', '/api/tags')
            response = conn.getresponse()
            raw = response.read(1024 * 1024 + 1)
            if response.status != 200:
                raise OSError('status ' + str(response.status))
            if len(raw) > 1024 * 1024:
                raise OSError('tags response too large')
            data = json.loads(raw)
            if not isinstance(data, dict) or not isinstance(data.get('models'), list):
                raise OSError('tags shape')
            models, details = [], {}
            for item in data['models']:
                if not isinstance(item, dict):
                    continue
                name = item.get('name') or item.get('model')
                if not isinstance(name, str) or is_cloud_model(name):
                    continue
                models.append(name)
                details[name] = {
                    'size': item.get('size'),
                    'family': (item.get('details') or {}).get('family')
                    if isinstance(item.get('details'), dict) else None,
                }
            # Residency is a separate read. An old server or a proxy may not
            # expose /api/ps; in that case the state stays unknown and no
            # policy is invented from it.
            loaded = None
            try:
                conn.request('GET', '/api/ps')
                ps = conn.getresponse()
                raw_ps = ps.read(262144)
                if ps.status == 200 and len(raw_ps) <= 262144:
                    body = json.loads(raw_ps)
                    if isinstance(body.get('models'), list):
                        loaded = [
                            {'name': row.get('name'),
                             'size': row.get('size'),
                             'size_vram': row.get('size_vram'),
                             'context_length': row.get('context_length')}
                            for row in body['models']
                            if isinstance(row, dict)
                            and not is_cloud_model(row.get('name'))
                        ]
            except (OSError, ValueError, http.client.HTTPException):
                loaded = None
            return {'models': sorted(set(models)), 'details': details,
                    'loaded': loaded}
        finally:
            conn.close()

    def refresh(self, *, force=False):
        """Probe every due node; failures are recorded, never raised.

        A failing node is probed with exponential backoff (capped at the
        cooldown) instead of once per interval, so an offline WORKER is not
        retried every few seconds for hours.
        """
        with self._lock:
            now = self._clock()
            interval = float(self.config['probe_interval_seconds'])
            due = [name for name in self._nodes
                   if force or not self._nodes[name]['last_checked']
                   or (now - self._nodes[name]['last_checked'] >= interval
                       and now >= self._nodes[name]['next_probe_at'])]
        if not due:
            return self.status()
        for name in due:
            self._probe_one(name)
        return self.status()

    def _backoff_seconds(self, failures):
        """interval * 2**(failures-1), capped at the cooldown."""
        interval = float(self.config['probe_interval_seconds'])
        ceiling = max(interval, float(self.config['cooldown_seconds']))
        return min(interval * (2 ** max(0, int(failures) - 1)), ceiling)

    def _probe_one(self, name):
        with self._lock:
            node = dict(self._nodes[name])
        started = self._clock()
        try:
            result = self._probe_fn(node)
            latency = round((self._clock() - started) * 1000, 1)
            models = result.get('models') if isinstance(result, dict) else result
            if not isinstance(models, (list, tuple)):
                raise OSError('probe shape')
            clean = sorted({str(model) for model in models
                            if isinstance(model, str) and not is_cloud_model(model)})
            details = (result.get('details') if isinstance(result, dict) else {}) or {}
            loaded = (result.get('loaded') if isinstance(result, dict) else None)
            if isinstance(loaded, list):
                vram_loaded = [row for row in loaded
                               if isinstance(row.get('size_vram'), int)
                               and row['size_vram'] > 0]
                if not loaded:
                    gpu_state = 'idle'
                elif len(vram_loaded) == len(loaded):
                    gpu_state = 'gpu'
                elif vram_loaded:
                    gpu_state = 'partial'
                else:
                    gpu_state = 'cpu_only'
            else:
                gpu_state = 'unknown'
            with self._lock:
                item = self._nodes[name]
                item.update(online=True, models=clean, model_details=details,
                            loaded=loaded, gpu_state=gpu_state,
                            latency_ms=latency, last_error=None,
                            measured_at=self._wall(),
                            last_checked=self._clock(),
                            consecutive_failures=0, cooldown_until=0.0,
                            next_probe_at=0.0)
        except Exception as exc:
            with self._lock:
                item = self._nodes[name]
                item['online'] = False
                item['models'] = []
                item['model_details'] = {}
                item['latency_ms'] = None
                item['last_checked'] = self._clock()
                item['measured_at'] = self._wall()
                item['loaded'] = None
                item['gpu_state'] = 'unknown'
                item['consecutive_failures'] += 1
                item['last_error'] = type(exc).__name__
                item['next_probe_at'] = (
                    self._clock()
                    + self._backoff_seconds(item['consecutive_failures']))
                if item['consecutive_failures'] >= int(self.config['failure_threshold']):
                    item['cooldown_until'] = (self._clock()
                                              + float(self.config['cooldown_seconds']))
                self._condition.notify_all()

    def note_failure(self, name, error=None):
        with self._lock:
            item = self._nodes.get(name)
            if item is None:
                return
            item['online'] = False
            item['last_error'] = str(error or 'request failed')[:120]
            item['last_checked'] = 0.0
            item['consecutive_failures'] += 1
            item['next_probe_at'] = (self._clock()
                                     + self._backoff_seconds(item['consecutive_failures']))
            if item['consecutive_failures'] >= int(self.config['failure_threshold']):
                item['cooldown_until'] = (self._clock()
                                          + float(self.config['cooldown_seconds']))
            self._condition.notify_all()

    def note_success(self, name, latency_ms=None):
        with self._lock:
            item = self._nodes.get(name)
            if item is None:
                return
            item['online'] = True
            item['last_error'] = None
            item['last_checked'] = self._clock()
            item['consecutive_failures'] = 0
            item['cooldown_until'] = 0.0
            item['next_probe_at'] = 0.0
            if latency_ms is not None:
                item['latency_ms'] = latency_ms

    # -- public status ----------------------------------------------------
    def status(self):
        with self._lock:
            nodes = []
            for name, item in self._nodes.items():
                public = {key: item[key] for key in (
                    'name', 'endpoint', 'role', 'online', 'models', 'latency_ms',
                    'last_error', 'consecutive_failures', 'cooldown_until',
                    'active', 'measured_at', 'gpu_state')}
                public['loaded_models'] = [row.get('name') for row in
                                           (item['loaded'] or [])]
                public['loaded_vram_bytes'] = sum(
                    row['size_vram'] for row in (item['loaded'] or [])
                    if type(row.get('size_vram')) is int)
                public['gpu_in_use'] = item['gpu_state'] in ('gpu', 'partial')
                public['max_concurrency'] = self.config['nodes'][name].get(
                    'max_concurrency', 1)
                public['vram_gb'] = self.config['nodes'][name].get('vram_gb', 0)
                # The capacity and the per-model cost are configured values, not
                # a VRAM reading: no local API exposes live VRAM here.
                public['vram_measured'] = False
                public['vram_source'] = 'config'
                public['measured_from'] = f"loopback {item['host']}:{item['port']}"
                public['reserved_vram_gb'] = round(item['reserved_vram_gb'], 2)
                public['unknown_active'] = item['unknown_active']
                public['model_active'] = dict(item['model_active'])
                public['cooldown_active'] = item['cooldown_until'] > self._clock()
                public['next_check_in'] = round(
                    max(0.0, item['next_probe_at'] - self._clock()), 1)
                nodes.append(public)
            return {
                'schema': 1,
                'nodes': nodes,
                'assignments': self.config['assignments'],
                'model_concurrency': dict(self.config.get('model_concurrency') or {}),
                'unknown_vram_slots': self.config.get('unknown_vram_slots', 1),
                'vram_measured': False,
                'cloud_blocked': True,
                'policy': ('로컬 GGUF만 사용합니다. cloud/remote 모델은 배정과 '
                           '요청 단계에서 모두 차단합니다.'),
            }

    # -- assignment -------------------------------------------------------
    def workload(self, kind):
        value = str(kind or '').strip()
        return (self.config.get('workloads') or {}).get(value, value)

    def _candidate(self, spec, now):
        name = spec['node']
        model = spec['model']
        node = self._nodes.get(name)
        if node is None or is_cloud_model(model):
            return False, '노드 또는 모델 설정 오류'
        if not node['online']:
            return False, '오프라인'
        if node['cooldown_until'] > now:
            return False, '장애 대기'
        if model not in node['models']:
            return False, '모델 없음'
        if _cpu_resident(node, model):
            return False, 'GPU 미사용(CPU 적재)'
        if node['active'] >= self.config['nodes'][name].get('max_concurrency', 1):
            return False, '동시 실행 한도'
        limit = (self.config.get('model_concurrency') or {}).get(model)
        if limit and node['model_active'].get(model, 0) >= limit:
            return False, '모델 동시 실행 한도'
        cost = (self.config.get('model_vram_gb') or {}).get(model)
        vram = float(self.config['nodes'][name].get('vram_gb', 0) or 0)
        if cost is not None and vram:
            ratio = float(self.config.get('vram_safety_ratio', 0.85))
            if (node['reserved_vram_gb'] + float(cost)) > vram * ratio:
                return False, 'VRAM 한도'
        elif cost is None and vram:
            # No declared size: the sum of models on this GPU is unknown, so
            # only a fixed number of unsized models may share it.
            if node['unknown_active'] >= int(
                    self.config.get('unknown_vram_slots', 1)):
                return False, '크기 미확인 모델 슬롯 한도'
        return True, ''

    def resident_models(self):
        """Report which models are actually loaded, and whether one is on CPU.

        The GPU policy keeps one resident model. This is a read-only view over
        the last `/api/ps` probe, so a caller can record the measured state
        instead of claiming that a GPU call used the GPU. It does not probe
        again: an unexpected probe would overwrite the state it reports.
        """
        with self._lock:
            rows = []
            for name, item in self._nodes.items():
                for row in item['loaded'] or []:
                    rows.append({'node': name, 'name': row.get('name'),
                                 'size_vram': row.get('size_vram'),
                                 'context_length': row.get('context_length')})
        return {
            'models': rows, 'count': len(rows),
            'single_resident': len(rows) <= 1,
            'cpu_loaded': [row['name'] for row in rows
                           if not row.get('size_vram')],
        }

    def assign(self, kind):
        """Return a real node/model assignment, or None when the work must wait.

        A None result is not an error: the caller stores the returned reason
        and retries later. In particular code work never silently falls back
        to a smaller CPU model.
        """
        self.refresh()
        workload = self.workload(kind)
        rows = (self.config['assignments'].get(workload)
                or self.config['assignments'].get('content') or [])
        checked = []
        with self._lock:
            now = self._clock()
            for index, spec in enumerate(rows):
                ok, reason = self._candidate(spec, now)
                checked.append({'node': spec['node'], 'model': spec['model'],
                                'ok': ok, 'reason': reason})
                if not ok:
                    continue
                node = self._nodes[spec['node']]
                return {
                    'kind': kind, 'workload': workload,
                    'node': spec['node'], 'model': spec['model'],
                    'endpoint': node['endpoint'],
                    'fallback': index > 0,
                    'reason': ('기본 배정' if index == 0 else '대체 모델 배정'),
                    'checked': checked,
                }
            return None

    def explain(self, kind):
        assignment = self.assign(kind)
        if assignment is not None:
            return assignment
        workload = self.workload(kind)
        rows = (self.config['assignments'].get(workload)
                or self.config['assignments'].get('content') or [])
        now = self._clock()
        with self._lock:
            return {
                'kind': kind, 'workload': workload, 'node': None, 'model': None,
                'endpoint': None, 'fallback': False,
                'reason': '사용 가능한 로컬 모델이 없어 업무를 대기합니다',
                'checked': [{**spec, **dict(zip(('ok', 'reason'),
                                                self._candidate(spec, now)))}
                            for spec in rows],
            }

    # -- concurrency / VRAM leases ---------------------------------------
    def node_for_endpoint(self, host, port):
        with self._lock:
            return self._endpoint_index.get((str(host), int(port)))

    def endpoint_for_model(self, model):
        """Pick an online node that really lists this model; None if unknown."""
        self.refresh()
        with self._lock:
            # A busy node is still a valid target: `lease()` makes the caller
            # wait for a slot. Excluding it here made a second concurrent
            # request fail with "no node" instead of queueing.
            candidates = [
                node for node in self._nodes.values()
                if node['online'] and model in node['models']
                and node['cooldown_until'] <= self._clock()
            ]
        if not candidates:
            return None
        # The coder model belongs on the GPU; every other model prefers MASTER
        # so lightweight work is not queued behind GPU jobs.
        candidates.sort(key=lambda node: (
            0 if (node['role'] == 'gpu'
                  and model == 'qwen2.5-coder:14b') else
            1 if node['role'] == 'cpu' else
            2 if node['role'] == 'gpu' else 3, node['name']))
        node = candidates[0]
        return node['host'], node['port'], node['name']

    def installed_models(self):
        self.refresh()
        with self._lock:
            models = set()
            for node in self._nodes.values():
                if node['online']:
                    models.update(node['models'])
            return models

    def allowed_models(self):
        """Configured assignment models only; probing does not widen policy."""
        models = set()
        for rows in (self.config.get('assignments') or {}).values():
            for spec in rows:
                model = spec.get('model') if isinstance(spec, dict) else None
                if isinstance(model, str) and not is_cloud_model(model):
                    models.add(model)
        return models

    def lease(self, name, model, *, timeout=None):
        """Blocking lease for one node/model slot; raises when it cannot start."""
        if name not in self._nodes:
            raise Blocked('알 수 없는 연산 노드입니다: ' + str(name))
        # The queue budget and the per-model slot count are different
        # numbers; naming both `limit` made the timeout path call int(None)
        # for every model with no declared slot limit.
        queue_seconds = float(timeout if timeout is not None
                              else self.config['timeouts']['queue_seconds'])
        deadline = self._clock() + queue_seconds
        with self._condition:
            while True:
                item = self._nodes[name]
                spec = self.config['nodes'][name]
                cost = (self.config.get('model_vram_gb') or {}).get(model)
                vram = float(spec.get('vram_gb', 0) or 0)
                ratio = float(self.config.get('vram_safety_ratio', 0.85))
                capacity = item['active'] < spec.get('max_concurrency', 1)
                slot_limit = (self.config.get('model_concurrency') or {}).get(model)
                slots = (not slot_limit
                         or item['model_active'].get(model, 0) < slot_limit)
                memory = (cost is None or not vram
                          or item['reserved_vram_gb'] + float(cost) <= vram * ratio)
                unsized = 0
                if cost is None and vram:
                    unsized = int(self.config.get('unknown_vram_slots', 1))
                    memory = item['unknown_active'] < unsized
                # A GPU model that loaded on CPU means the GPU is not doing
                # this work. Fail closed: wait for the GPU instead of
                # reporting a CPU-speed result as GPU inference.
                gpu_ready = not _cpu_resident(item, model)
                if item['online'] and capacity and slots and memory and gpu_ready:
                    item['active'] += 1
                    item['model_active'][model] = item['model_active'].get(model, 0) + 1
                    if cost is not None and vram:
                        item['reserved_vram_gb'] += float(cost)
                    elif unsized:
                        item['unknown_active'] += 1
                    return _Lease(self, name, model, cost if vram else None,
                                  unknown=bool(unsized))
                if self._clock() >= deadline:
                    reason = ('GPU 미사용(CPU 적재): GPU 추론이 확인될 때까지 대기'
                              if not gpu_ready else
                              '동시 실행 또는 VRAM 한도')
                    raise Blocked(
                        f'{name} 연산 자원을 {int(queue_seconds)}초 안에 확보하지 '
                        f'못했습니다: {reason}')
                self._condition.wait(min(.2, max(0.01, deadline - self._clock())))

    def _release(self, name, model, cost, unknown=False):
        with self._condition:
            item = self._nodes.get(name)
            if item is not None:
                item['active'] = max(0, item['active'] - 1)
                used = item['model_active'].get(model, 0)
                if used:
                    item['model_active'][model] = used - 1
                if cost is not None:
                    item['reserved_vram_gb'] = max(
                        0.0, item['reserved_vram_gb'] - float(cost))
                elif unknown:
                    item['unknown_active'] = max(0, item['unknown_active'] - 1)
            self._condition.notify_all()


class _Lease:
    def __init__(self, manager, name, model, cost, unknown=False):
        self.manager, self.name, self.model, self.cost = manager, name, model, cost
        self.unknown = unknown
        self.released = False

    def release(self):
        if not self.released:
            self.released = True
            self.manager._release(self.name, self.model, self.cost, self.unknown)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()
        return False


def audit(config=None):
    """Read-only snapshot used by the CLI, the board API and tests."""
    manager = ComputeManager.from_config(config or {})
    if manager is None:
        manager = ComputeManager()
    return manager.status()


def canonical_status(status):
    """Stable evidence text; never includes request content or secrets."""
    return canonical(status)
