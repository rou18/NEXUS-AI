"""CPU/GPU failure policy layered on the existing compute manager.

No second scheduler is created. The bridge already asks the compute manager
whether work may start; this module answers that question with an explicit
failure policy on top:

* a workload whose quality gate needs the GPU waits when the GPU is offline —
  it is never silently downgraded to a weaker model,
* a workload the configuration marks as light may run on the CPU node instead,
  and that substitution is recorded as a measured downgrade, not hidden,
* recovery is verified (probe again, confirm the model that the workload needs
  is really installed) before waiting work is handed out, and a stale result
  from an expired lease is discarded rather than written back.

The policy is data, under ``compute.failover`` in the normal config, so an
operator can move a workload between the two answers without a code change.
"""
from __future__ import annotations

from .state import Blocked

# Default policy. `code` deliberately has no CPU fallback in the compute
# assignments and none here: a 14B coder on the GPU is the quality gate.
DEFAULT_POLICY = {
    'cpu_fallback': {
        'classify': True, 'content': True, 'blog': True, 'youtube': True,
        'investment': True, 'collaboration': True, 'production': True,
        'report': True, 'review': True, 'shorts': True, 'video': True,
        'project': False, 'local_app': False, 'dev': False,
    },
    'recovery_probe_attempts': 2,
    'verify_models': True,
}


class Failover:
    def __init__(self, compute, *, policy=None):
        self.compute = compute
        self.policy = {'cpu_models': {}, **DEFAULT_POLICY}
        for key, value in dict(policy or {}).items():
            if key == 'cpu_fallback' and isinstance(value, dict):
                self.policy['cpu_fallback'] = {
                    **DEFAULT_POLICY['cpu_fallback'], **value}
            elif key == 'cpu_models' and isinstance(value, dict):
                self.policy['cpu_models'] = dict(value)
            else:
                self.policy[key] = value

    # -- inspection -------------------------------------------------------
    def nodes_with_role(self, role):
        return [name for name, node in
                (self.compute.config.get('nodes') or {}).items()
                if node.get('role') == role]

    def gpu_state(self):
        """Measured state of every GPU node; never inferred from the network."""
        rows = []
        for name in self.nodes_with_role('gpu'):
            item = next((node for node in self.compute.status()['nodes']
                         if node['name'] == name), None)
            if item is None:
                continue
            rows.append({'node': name, 'online': item['online'],
                         'models': list(item['models']),
                         'last_error': item['last_error'],
                         'measured_at': item['measured_at'],
                         'cooldown_active': item['cooldown_active']})
        if not rows:
            return {'state': 'unconfigured', 'nodes': []}
        if any(row['online'] for row in rows):
            return {'state': 'online', 'nodes': rows}
        if all(row['last_error'] is None for row in rows):
            return {'state': 'unknown', 'nodes': rows}
        return {'state': 'offline', 'nodes': rows}

    def cpu_available(self):
        for name in self.nodes_with_role('cpu'):
            item = next((node for node in self.compute.status()['nodes']
                         if node['name'] == name), None)
            if item and item['online'] and item['models']:
                return True
        return False

    # -- decision ---------------------------------------------------------
    def decide(self, kind):
        """``assign`` / ``downgrade`` / ``wait`` for one workload.

        The returned assignment has the same shape the bridge already uses, so
        this is a policy layer, not a second path through the engine.
        """
        workload = self.compute.workload(kind)
        gpu = self.gpu_state()
        assignment = self.compute.assign(kind)
        if assignment is not None:
            return {'action': 'assign', 'assignment': assignment,
                    'gpu': gpu['state'], 'downgraded': False,
                    'reason': assignment.get('reason') or '기본 배정'}
        allowed = bool((self.policy.get('cpu_fallback') or {}).get(workload)
                       or (self.policy.get('cpu_fallback') or {}).get(kind))
        if allowed:
            fallback = self._cpu_assignment(workload)
            if fallback is not None:
                return {'action': 'downgrade', 'assignment': fallback,
                        'gpu': gpu['state'], 'downgraded': True,
                        'reason': ('GPU 사용 불가: 경량 업무를 CPU 노드로 전환 '
                                   f'(모델 {fallback["model"]}, 품질 기준 유지)')}
        return {'action': 'wait', 'assignment': None, 'gpu': gpu['state'],
                'downgraded': False,
                'reason': self._wait_reason(kind, workload, gpu)}

    def _cpu_assignment(self, workload):
        """An explicit CPU row first, then the configured CPU model, then the
        light "classify" pool. A model the node does not list is never used."""
        assignments = self.compute.config.get('assignments') or {}
        status = {node['name']: node for node in self.compute.status()['nodes']}
        cpu = set(self.nodes_with_role('cpu'))
        candidates = []
        for row in assignments.get(workload) or []:
            candidates.append((row['node'], row['model']))
        explicit = (self.policy.get('cpu_models') or {}).get(workload)
        if explicit:
            candidates.extend((name, explicit) for name in sorted(cpu))
        for row in assignments.get('classify') or []:
            candidates.append((row['node'], row['model']))
        for name, model in candidates:
            node = status.get(name)
            if (name in cpu and node and node['online']
                    and model in node['models']
                    and node['active'] < node['max_concurrency']
                    and not node['cooldown_active']):
                return {'kind': workload, 'workload': workload,
                        'node': name, 'model': model,
                        'endpoint': node['endpoint'], 'fallback': True,
                        'reason': 'GPU 장애 대체: CPU 노드'}
        return None

    def _wait_reason(self, kind, workload, gpu):
        detail = self.compute.explain(kind)
        rows = [f"{row.get('node')}/{row.get('model')}: {row.get('reason')}"
                for row in detail.get('checked') or []]
        prefix = ''
        if gpu['state'] == 'offline':
            prefix = 'GPU 오프라인: 고성능 업무는 품질 저하 없이 대기합니다. '
        return (prefix + '연산 자원 대기: ' + (', '.join(rows) or '설정된 노드 없음'))[:500]

    # -- recovery ---------------------------------------------------------
    def verify_recovery(self, kind):
        """Re-probe and confirm the required model is really installed."""
        workload = self.compute.workload(kind)
        attempts = int(self.policy.get('recovery_probe_attempts') or 1)
        for _ in range(max(1, attempts)):
            self.compute.refresh(force=True)
            gpu = self.gpu_state()
            if gpu['state'] == 'online':
                assignment = self.compute.assign(kind)
                if assignment is not None:
                    return {'recovered': True, 'assignment': assignment,
                            'gpu': gpu['state'],
                            'reason': 'GPU 연결 재검증 완료: 실제 모델 확인'}
                if not self.policy.get('verify_models', True):
                    return {'recovered': True, 'assignment': None,
                            'gpu': gpu['state'],
                            'reason': 'GPU 온라인: 모델 확인 생략(설정)'}
        assignment = self.compute.assign(kind)
        return {'recovered': assignment is not None, 'assignment': assignment,
                'gpu': self.gpu_state()['state'],
                'reason': (f'{workload} 업무에 필요한 모델을 확인하지 못했습니다: '
                           '업무는 계속 대기합니다')}

    @staticmethod
    def discard_stale(result_lease, current_lease):
        """A result from any lease but the current one must not be written."""
        if current_lease is None:
            return {'discard': True, 'reason': '현재 임대가 없습니다'}
        if result_lease is None or result_lease != current_lease:
            return {'discard': True,
                    'reason': '만료된 실행의 결과입니다: 현재 임대와 다릅니다'}
        return {'discard': False, 'reason': '현재 임대의 결과'}
