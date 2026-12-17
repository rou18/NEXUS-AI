"""Environment profiles for MASTER (Ubuntu) and the Windows WORKER/desktop.

The profiles are explicit data, not guesses from the machine. A caller selects
one by name (or `NEXUS_PROFILE`); the chosen profile must fit the host, and a
configuration that counts one physical machine as two compute nodes is refused
instead of being reported as a larger cluster.

This module changes no INFRA service, tunnel or scheduler. It only resolves the
`compute` configuration an operator already owns.
"""
import copy
import platform

from .state import Blocked

PROFILES = {
    'master': {
        'name': 'master',
        'os': 'ubuntu-24.04',
        'description': 'NEXUS MASTER 운영 서버 (CPU) + 전용 GPU WORKER',
        'physical_hosts': {'master': 'nexus-master', 'worker': 'nexus-worker'},
        'nodes': {
            'master': {'endpoint': 'http://127.0.0.1:11435', 'role': 'cpu',
                       'physical_host': 'nexus-master',
                       'ram_gb': 16, 'vram_gb': 0, 'max_concurrency': 2},
            'worker': {'endpoint': 'http://127.0.0.1:11436', 'role': 'gpu',
                       'physical_host': 'nexus-worker',
                       'ram_gb': 32, 'vram_gb': 16, 'max_concurrency': 1},
        },
        'assignments': {
            'classify': [{'node': 'master', 'model': 'qwen3:8b'}],
            'content': [{'node': 'worker', 'model': 'qwen3:8b'},
                        {'node': 'worker', 'model': 'gemma4:12b'},
                        {'node': 'master', 'model': 'qwen3:8b'}],
            'code': [{'node': 'worker', 'model': 'qwen2.5-coder:14b'},
                     {'node': 'worker', 'model': 'qwen3:8b'}],
        },
    },
    'desktop': {
        'name': 'desktop',
        'os': 'windows',
        'description': 'Windows 개발/검증 PC (RX 9060 XT 16GB, 단일 로컬 Ollama)',
        'physical_hosts': {'desktop-gpu': 'nexus-desktop'},
        'nodes': {
            'desktop-gpu': {'endpoint': 'http://127.0.0.1:11435', 'role': 'gpu',
                            'physical_host': 'nexus-desktop',
                            'ram_gb': 32, 'vram_gb': 16, 'max_concurrency': 1},
        },
        'assignments': {
            'classify': [{'node': 'desktop-gpu', 'model': 'qwen3:8b'}],
            'content': [{'node': 'desktop-gpu', 'model': 'qwen3:8b'}],
            'code': [{'node': 'desktop-gpu', 'model': 'qwen2.5-coder:14b'}],
        },
    },
}


def names():
    return tuple(PROFILES)


def profile(name):
    """Return one validated profile; an unknown name is a clear refusal."""
    if not isinstance(name, str) or name.strip().casefold() not in PROFILES:
        raise Blocked('알 수 없는 실행 환경 프로필: ' + str(name)
                      + ' (사용 가능: ' + ', '.join(PROFILES) + ')')
    value = copy.deepcopy(PROFILES[name.strip().casefold()])
    validate(value)
    return value


def validate(profile_value):
    """Refuse a profile that double-counts one physical machine."""
    if not isinstance(profile_value, dict):
        raise Blocked('환경 프로필 형식 오류')
    nodes = profile_value.get('nodes')
    if not isinstance(nodes, dict) or not nodes:
        raise Blocked('환경 프로필에 연산 노드가 없습니다')
    seen_hosts, seen_endpoints = {}, set()
    for node_name, node in nodes.items():
        if not isinstance(node, dict):
            raise Blocked('연산 노드 형식 오류: ' + str(node_name))
        host = node.get('physical_host')
        endpoint = node.get('endpoint')
        if not isinstance(host, str) or not host.strip():
            raise Blocked('연산 노드에 물리 장비 이름이 필요합니다: ' + str(node_name))
        if not isinstance(endpoint, str) or not endpoint.startswith('http://127.0.0.1'):
            raise Blocked('연산 노드는 루프백 주소만 허용합니다: ' + str(node_name))
        if host in seen_hosts:
            raise Blocked('같은 물리 장비를 두 연산 노드로 집계할 수 없습니다: '
                          + host + ' (' + seen_hosts[host] + ', ' + node_name + ')')
        if endpoint in seen_endpoints:
            raise Blocked('같은 엔드포인트를 두 노드로 집계할 수 없습니다: ' + endpoint)
        seen_hosts[host] = node_name
        seen_endpoints.add(endpoint)
        if node.get('role') not in ('cpu', 'gpu'):
            raise Blocked('연산 노드 역할은 cpu 또는 gpu여야 합니다: ' + str(node_name))
    for kind, rows in (profile_value.get('assignments') or {}).items():
        for row in rows:
            if (not isinstance(row, dict) or row.get('node') not in nodes
                    or not isinstance(row.get('model'), str)
                    or 'cloud' in row['model'].lower()):
                raise Blocked('모델 배정이 노드와 맞지 않습니다: ' + str(kind))
    return True


def detect(*, platform_name=None):
    """Suggest a profile for the current OS; never claims the other machine."""
    system = (platform_name or platform.system()).lower()
    if 'windows' in system:
        return 'desktop'
    if 'linux' in system:
        return 'master'
    raise Blocked('지원하지 않는 운영체제: ' + system
                  + ' — NEXUS_PROFILE로 master 또는 desktop을 지정하세요')


def resolve(*, name=None, environment=None):
    """Choose a profile by explicit name, `NEXUS_PROFILE`, or host OS."""
    import os
    chosen = name or (environment or os.environ).get('NEXUS_PROFILE') or detect()
    value = profile(chosen)
    value['selected_by'] = ('explicit' if name else
                            'NEXUS_PROFILE' if (environment or os.environ).get('NEXUS_PROFILE')
                            else 'os-detection')
    return value


def compute_config(profile_value):
    """The `compute` section for the existing ComputeManager."""
    validate(profile_value)
    return {'nodes': {name: {key: node[key] for key in
                             ('endpoint', 'role', 'ram_gb', 'vram_gb',
                              'max_concurrency') if key in node}
                      for name, node in profile_value['nodes'].items()},
            'assignments': copy.deepcopy(profile_value['assignments']),
            'workloads': {'project': 'code', 'local_app': 'code', 'dev': 'code',
                          'blog': 'content', 'youtube': 'content',
                          'investment': 'content', 'collaboration': 'content',
                          'production': 'content', 'report': 'content',
                          'review': 'content', 'shorts': 'content',
                          'video': 'content', 'classify': 'classify'}}


def report(name=None):
    value = resolve(name=name)
    nodes = []
    for node_name, node in value['nodes'].items():
        nodes.append({'name': node_name, 'role': node['role'],
                      'endpoint': node['endpoint'],
                      'physical_host': node['physical_host'],
                      'ram_gb': node['ram_gb'], 'vram_gb': node['vram_gb']})
    return {'schema': 1, 'profile': value['name'], 'os': value['os'],
            'selected_by': value['selected_by'],
            'description': value['description'], 'nodes': nodes,
            'distinct_physical_hosts': len({row['physical_host'] for row in nodes}),
            'node_count': len(nodes),
            'note': ('Developer PC의 단일 GPU 노드입니다. 같은 장비의 CPU/GPU를 '
                     '두 노드로 세지 않습니다.' if value['name'] == 'desktop' else
                     'MASTER(CPU)와 WORKER(GPU)는 서로 다른 물리 장비입니다.')}
