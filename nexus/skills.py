"""Declarative skills only; no arbitrary code plugins or policy modification."""
import re
import tempfile
from pathlib import Path

from .broker import Broker, validate_plan, run_checks
from .state import Store, Blocked, digest


def register(store, skill):
    store.check_stop()
    required = {'id', 'version', 'role', 'input', 'output', 'permissions', 'dependencies', 'plan'}
    if not isinstance(skill, dict) or set(skill) != required:
        raise Blocked('스킬 메타데이터 스키마 오류')
    if not isinstance(skill['id'], str) or not re.fullmatch('[a-z0-9_-]{1,48}', skill['id']):
        raise Blocked('스킬 ID 오류')
    if type(skill['version']) is not int or skill['version'] < 1 or skill['role'] != 'worker':
        raise Blocked('스킬 역할/버전 오류')
    if (not isinstance(skill['permissions'], list) or any(p not in ('workspace_write', 'workspace_read', 'python_version')
        for p in skill['permissions']) or skill['dependencies'] != []):
        raise Blocked('권한 상승/외부 의존성 스킬은 비활성: OS 격리 구현 전 지원하지 않음')
    needed = {'write': 'workspace_write', 'read': 'workspace_read', 'command': 'python_version'}
    for action in skill['plan'].get('actions', []):
        if action.get('kind') == 'command' and action.get('name') != 'python_version':
            raise Blocked('스킬 선언에 없는 고정 명령')
        if needed.get(action.get('kind')) not in skill['permissions']:
            raise Blocked('스킬 선언 권한 누락')
    prior = store.recall('skills', skill['id'])
    if prior and skill['version'] <= prior['value']['version']:
        raise Blocked('스킬 버전은 증가해야 합니다')
    if any(a.get('risk') == 'high' for a in skill['plan'].get('actions', [])):
        store.consume_approval('skill:' + skill['id'], {'kind': 'skill_activate', 'hash': digest(skill)})
    with tempfile.TemporaryDirectory(prefix='nexus-skill-') as folder:
        trial = Store(Path(folder) / 'state', stop_source=store)
        try:
            broker = Broker(Path(folder) / 'workspace', trial)
            validate_plan(skill['plan'], broker)
            ident = trial.create('격리 스킬 검사')
            for action in skill['plan']['actions']:
                if action.get('risk') == 'high':
                    trial.approve(trial.request_approval(ident, action))
                broker.execute(ident, action)
            from .project import check_plan
            evidence = check_plan(broker, skill['plan'], ident)
        finally:
            trial.close()
    result = dict(skill, status='ACTIVE', test_evidence=evidence,
                  rollback_point=prior['value'] if prior else None)
    store.check_stop()
    store.remember('skills', skill['id'], result, source='isolated declarative validation', confidence=1, ttl=31536000)
    store.event('skill:' + skill['id'], 'skill_registered', {'version': skill['version'], 'hash': digest(skill)})
    return result


def rollback(store, ident):
    current = store.recall('skills', ident)
    if not current:
        raise Blocked('등록된 스킬 없음')
    value = current['value']
    restored = value.get('rollback_point') or dict(value, status='DISABLED')
    store.remember('skills', ident, restored, source='human rollback', confidence=1, ttl=31536000)
    store.event('skill:' + ident, 'skill_rollback', {'status': restored['status']})
    return restored


def run(store, broker, ident):
    """Run only the active, previously trialled fixed plan; no raw plugin scripts."""
    from .engine import Engine
    current = store.recall('skills', ident)
    if not current or current['value'].get('status') != 'ACTIVE':
        raise Blocked('활성화된 스킬이 없습니다')
    value = current['value']
    class Registered:
        config = {'mode': 'registered-skill'}
        def worker(self, goal, task): return value['plan']
        def critic(self, packet, task):
            return {'status': 'PASS', 'reason': '등록 시 격리 시험된 고정 계획; 현재 파일에 재검증'}
    return Engine(store, broker, Registered()).run('등록된 고정 스킬 실행: ' + ident)
