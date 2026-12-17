"""Measured self-growth: baseline vs candidate, independent QA, reuse, rollback.

A candidate is never approved because its text sounds better. The same task is
run against the baseline and the candidate under identical conditions, the
measured metrics are stored, an independent QA verdict is required, and only a
real improvement may become the active version.
"""
import json
import tempfile
import time
import uuid
from pathlib import Path

from .organization import (
    GROWTH_KINDS, TEAMS, active_growth, ensure_schema as ensure_org_schema,
    list_growth, propose_growth, restore_growth, review_growth,
)
from .state import Blocked, InfrastructureError

METRIC_KEYS = ('success', 'quality', 'errors', 'rework', 'duration_ms')


def ensure_schema(store):
    ensure_org_schema(store)
    with store.db:
        store.db.executescript('''
          CREATE TABLE IF NOT EXISTS growth_runs(
            id TEXT PRIMARY KEY, version_id INTEGER, team_id TEXT, agent_id TEXT,
            phase TEXT, task_id TEXT, metrics TEXT, status TEXT, evidence TEXT,
            created_at REAL);
          CREATE TABLE IF NOT EXISTS growth_usage(
            id INTEGER PRIMARY KEY, version_id INTEGER, team_id TEXT, agent_id TEXT,
            kind TEXT, name TEXT, task_id TEXT, metric REAL, outcome TEXT, used_at REAL);
        ''')


def _metrics(value):
    if not isinstance(value, dict):
        raise Blocked('성장 측정값은 객체여야 합니다')
    result = {}
    for key in METRIC_KEYS:
        if key not in value:
            continue
        item = value[key]
        if key == 'success':
            if type(item) is not bool:
                raise Blocked('success 측정값은 bool이어야 합니다')
        elif type(item) not in (int, float) or item < 0:
            raise Blocked(f'{key} 측정값은 0 이상의 숫자여야 합니다')
        result[key] = item
    if 'success' not in result or 'quality' not in result:
        raise Blocked('성장 측정에는 success와 quality가 필요합니다')
    return result


def _run(store, version_id, team_id, agent_id, phase, task_id, metrics, status, evidence):
    ident = uuid.uuid4().hex
    with store.db:
        store.db.execute('''INSERT INTO growth_runs
            (id,version_id,team_id,agent_id,phase,task_id,metrics,status,evidence,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?)''',
            (ident, version_id, team_id, agent_id, phase, task_id,
             json.dumps(metrics, ensure_ascii=False), status, evidence[:2000], time.time()))
    store.event(agent_id, 'growth_run_recorded', {
        'run': ident, 'version_id': version_id, 'phase': phase, 'task_id': task_id,
        'metrics': metrics, 'status': status})
    return {'id': ident, 'version_id': version_id, 'phase': phase,
            'metrics': metrics, 'status': status, 'evidence': evidence}


def _baseline_version(store, *, team_id, agent_id, kind, name, content, task_id):
    """Return the active baseline version.

    A baseline is the behaviour already in use, not a new claim: the first row
    records that existing default so later rollback has a real target. Every new
    candidate still needs its own measured gain and independent QA.
    """
    rows = [row for row in list_growth(store, team_id=team_id, agent_id=agent_id)
            if row['kind'] == kind and row['name'] == name and row['status'] == 'APPROVED']
    if rows:
        return max(rows, key=lambda row: row['version'])
    version = propose_growth(store, team_id=team_id, agent_id=agent_id, kind=kind,
                             name=name, content=content,
                             source=f'baseline:{task_id}')
    return review_growth(store, version['id'], approved=True,
                         qa_evidence=('기준선은 이 실험 전부터 운영 중이던 기본 동작입니다: '
                                      f'동일 조건 측정 task:{task_id}'))


def _execute(measure, content, workspace, *, timeout_note=''):
    started = time.time()
    try:
        result = measure(content, workspace)
    except InfrastructureError as exc:
        # Environment failure: no manuscript was produced, so this is not a
        # capability measurement and must not consume the experiment quota.
        return {'success': False, 'quality': 0, 'errors': 1, 'rework': 0,
                'duration_ms': round((time.time() - started) * 1000, 2),
                'infra': True,
                'error': type(exc).__name__ + ': ' + str(exc)[:300] + timeout_note}, None
    except Exception as exc:  # The measured task's own failure is evidence.
        return {'success': False, 'quality': 0, 'errors': 1, 'rework': 0,
                'duration_ms': round((time.time() - started) * 1000, 2),
                'error': type(exc).__name__ + ': ' + str(exc)[:300] + timeout_note}, None
    duration = round((time.time() - started) * 1000, 2)
    if not isinstance(result, dict) or 'metrics' not in result:
        raise Blocked('측정 함수는 metrics를 반환해야 합니다')
    metrics = _metrics(result['metrics'])
    metrics['duration_ms'] = round(float(metrics.get('duration_ms', duration)), 2)
    return metrics, result


def compare(metrics_baseline, metrics_candidate):
    """Return (improved, reasons) using only measured values."""
    reasons = []
    if metrics_candidate.get('success') is not True:
        reasons.append('개선 후보 실행이 실패했습니다')
    if metrics_candidate['quality'] <= metrics_baseline['quality']:
        reasons.append('품질이 기준선보다 높지 않습니다')
    for key in ('errors', 'rework'):
        if metrics_candidate.get(key, 0) > metrics_baseline.get(key, 0):
            reasons.append(f'{key}가 기준선보다 나쁩니다')
    # A baseline that never produced an artifact has no meaningful runtime to
    # compare against; its failure already dominates the quality comparison.
    if metrics_baseline.get('success') is True:
        limit = metrics_baseline.get('duration_ms', 0) * 1.5 + 1000
        if metrics_candidate.get('duration_ms', 0) > limit:
            reasons.append('실행 시간이 기준선의 1.5배를 넘습니다')
    return (not reasons), reasons


# EXPERIMENTAL ONLY. The operating approval rule is compare(); it still requires
# a strictly higher quality score. This helper measures the hypothesis that a
# candidate with EQUAL quality can still be worth approving when it is faster or
# spends fewer tokens. Nothing in measure_experiment/activate/review_growth
# calls it, so no candidate can be approved through it until a human decides the
# policy.
EFFICIENCY_POLICY = {
    'speed_ratio': 0.8,        # candidate must run in <= 80% of the baseline time
    'min_saved_tokens': 0,     # optional token-efficiency evidence
    'quality_must_not_drop': True,
}


def compare_efficiency(metrics_baseline, metrics_candidate, *, speed_ratio=0.8,
                       min_saved_tokens=0):
    """Experimental: equal quality plus measurably lower cost is an improvement.

    Returns (improved, reasons, evidence). It never activates a version; it only
    reports whether the efficiency hypothesis was met under the recorded numbers.
    """
    if not 0.1 <= float(speed_ratio) <= 1.0:
        raise Blocked('속도 개선 기준은 0.1~1.0이어야 합니다')
    reasons = []
    if metrics_candidate.get('success') is not True:
        reasons.append('개선 후보 실행이 실패했습니다')
    if metrics_candidate['quality'] < metrics_baseline['quality']:
        reasons.append('품질이 기준선보다 낮습니다')
    for key in ('errors', 'rework'):
        if metrics_candidate.get(key, 0) > metrics_baseline.get(key, 0):
            reasons.append(f'{key}가 기준선보다 나쁩니다')
    baseline_ms = float(metrics_baseline.get('duration_ms') or 0)
    candidate_ms = float(metrics_candidate.get('duration_ms') or 0)
    speed_ok = False
    ratio = None
    if metrics_baseline.get('success') is True and baseline_ms > 0 and candidate_ms > 0:
        ratio = round(candidate_ms / baseline_ms, 3)
        speed_ok = ratio <= float(speed_ratio)
    base_tokens = float(metrics_baseline.get('tokens') or 0)
    cand_tokens = float(metrics_candidate.get('tokens') or 0)
    saved_tokens = max(0.0, base_tokens - cand_tokens)
    token_ok = bool(base_tokens and saved_tokens > 0
                    and saved_tokens >= float(min_saved_tokens))
    # Either kind of efficiency improvement may justify the experiment; a real
    # speed miss is only a failure when no token saving compensates for it.
    if ratio is not None and not (speed_ok or token_ok):
        reasons.append(f'실행 시간 개선이 기준({speed_ratio:.2f})에 미달합니다 '
                       f'(비율 {ratio:.2f})')
    improved = not reasons and (speed_ok or token_ok)
    if not reasons and not (speed_ok or token_ok):
        reasons.append('품질과 비용 모두 측정 가능한 개선이 없습니다')
    evidence = {'quality_baseline': metrics_baseline['quality'],
                'quality_candidate': metrics_candidate['quality'],
                'duration_ratio': ratio, 'speed_ratio': speed_ratio,
                'saved_tokens': saved_tokens, 'policy': '실험용'
                }
    return improved, reasons, evidence


def _qa_verdict(qa, content, result, workspace, phase):
    """Run independent QA for one phase; missing artifacts are a real failure."""
    try:
        verdict = qa(content, result, workspace)
    except Exception as exc:
        verdict = {'passed': False,
                   'evidence': f'독립 QA 실행 실패({phase}): ' + type(exc).__name__}
    if not isinstance(verdict, dict) or not isinstance(verdict.get('evidence'), str) \
            or not verdict['evidence'].strip():
        raise Blocked(f'독립 QA({phase})는 판정과 근거를 반환해야 합니다')
    return verdict


def measure_experiment(store, *, team_id, agent_id, kind, name, content,
                       baseline_content, task_id, measure, qa,
                       min_quality_gain=0.0):
    """Run baseline and candidate on the same task and approve only a real gain."""
    ensure_schema(store)
    store.check_stop()
    if team_id not in TEAMS:
        raise Blocked('알 수 없는 성장 팀입니다')
    if kind not in GROWTH_KINDS:
        raise Blocked('지원하지 않는 성장 종류입니다')
    if not callable(measure) or not callable(qa):
        raise Blocked('성장 실험에는 measure와 qa 함수가 필요합니다')
    baseline = _baseline_version(store, team_id=team_id, agent_id=agent_id, kind=kind,
                                 name=name, content=baseline_content, task_id=task_id)
    candidate = propose_growth(store, team_id=team_id, agent_id=agent_id, kind=kind,
                               name=name, content=content, source=f'experiment:{task_id}')
    experiment_root = store.root / 'growth-experiments'
    experiment_root.mkdir(exist_ok=True)
    runs, verdict = [], None
    with tempfile.TemporaryDirectory(prefix=uuid.uuid4().hex + '-',
                                     dir=experiment_root) as temp:
        base_ws = Path(temp) / 'baseline'
        cand_ws = Path(temp) / 'candidate'
        base_ws.mkdir()
        cand_ws.mkdir()
        base_metrics, base_result = _execute(measure, baseline['content'], base_ws)
        cand_metrics, cand_result = _execute(measure, content, cand_ws)
        runs.append(_run(store, baseline['id'], team_id, agent_id, 'baseline',
                         task_id, base_metrics,
                         'COMPLETED' if base_metrics.get('success') else 'FAILED',
                         f'기준선 v{baseline["version"]} 동일 조건 실행'))
        runs.append(_run(store, candidate['id'], team_id, agent_id, 'candidate',
                         task_id, cand_metrics,
                         'COMPLETED' if cand_metrics.get('success') else 'FAILED',
                         f'후보 v{candidate["version"]} 동일 조건 실행'))
        infra = bool(base_metrics.get('infra') or cand_metrics.get('infra'))
        improved, reasons = compare(base_metrics, cand_metrics)
        if improved and cand_metrics['quality'] - base_metrics['quality'] < min_quality_gain:
            improved = False
            reasons.append('요구한 최소 품질 향상에 미달합니다')
        if infra:
            # Do not run or record a capability verdict when the environment
            # did not produce an artifact at all.
            verdict = {'passed': False,
                       'evidence': '인프라 실패: 측정 가능한 산출물이 없습니다'}
            baseline_verdict = {'passed': False,
                                'evidence': '인프라 실패: 기준선 산출물이 없습니다'}
        else:
            verdict = _qa_verdict(qa, content, cand_result, cand_ws, '후보')
            baseline_verdict = _qa_verdict(qa, baseline['content'], base_result,
                                           base_ws, '기준선')
            if improved and verdict.get('passed') is not True:
                improved = False
                reasons.append('독립 QA가 후보를 통과시키지 않았습니다')
    baseline_kind = ('operating_default'
                     if str(baseline.get('source') or '').startswith('baseline:')
                     else 'approved_growth')
    if infra:
        store.event(agent_id, 'growth_experiment_infra_failed', {
            'version_id': candidate['id'], 'task_id': task_id,
            'baseline': base_metrics, 'candidate': cand_metrics,
            'reason': '환경 실패는 성장 후보의 평가 횟수와 cooldown을 소모하지 않습니다'})
        return {'team_id': team_id, 'agent_id': agent_id, 'kind': kind, 'name': name,
                'status': 'INFRA_FAILED', 'version_id': candidate['id'],
                'version': candidate['version'], 'baseline': base_metrics,
                'candidate': cand_metrics, 'runs': runs, 'reasons': reasons,
                'qa': verdict, 'baseline_qa': baseline_verdict,
                'baseline_version_id': baseline['id'], 'baseline_kind': baseline_kind,
                'infra': True}
    evidence = (f'동일 조건 실험 task:{task_id}; 기준선({baseline_kind}) '
                f'{json.dumps(base_metrics, ensure_ascii=False)}; '
                f'후보 {json.dumps(cand_metrics, ensure_ascii=False)}; '
                f'기준선 QA {baseline_verdict["evidence"][:400]}; '
                f'후보 QA {verdict["evidence"][:600]}')
    reviewed = review_growth(store, candidate['id'], approved=bool(improved),
                             qa_evidence=evidence)
    if not improved:
        store.event(agent_id, 'growth_candidate_rejected', {
            'version_id': candidate['id'], 'reasons': reasons, 'task_id': task_id,
            'baseline': base_metrics, 'candidate': cand_metrics})
    else:
        store.event(agent_id, 'growth_candidate_approved', {
            'version_id': candidate['id'], 'task_id': task_id,
            'baseline': base_metrics, 'candidate': cand_metrics,
            'qa': verdict['evidence'][:500]})
    return {'team_id': team_id, 'agent_id': agent_id, 'kind': kind, 'name': name,
            'status': reviewed['status'], 'version_id': reviewed['id'],
            'version': reviewed['version'], 'baseline': base_metrics,
            'candidate': cand_metrics, 'runs': runs, 'reasons': reasons,
            'qa': verdict, 'baseline_qa': baseline_verdict,
            'baseline_version_id': baseline['id'], 'baseline_kind': baseline_kind,
            'infra': False}


def activate(store, *, team_id, agent_id, kind, name):
    ensure_schema(store)
    version = active_growth(store, team_id=team_id, agent_id=agent_id,
                            kind=kind, name=name)
    if not version:
        raise Blocked('승인된 활성 성장 버전이 없습니다')
    return version


def record_use(store, *, team_id, agent_id, kind, name, task_id, metric, outcome):
    """Record that a subsequent real task used the approved version."""
    ensure_schema(store)
    store.check_stop()
    version = activate(store, team_id=team_id, agent_id=agent_id, kind=kind, name=name)
    if type(metric) not in (int, float) or not 0 <= metric <= 100:
        raise Blocked('재사용 측정값은 0~100 숫자여야 합니다')
    if outcome not in ('success', 'failure'):
        raise Blocked('재사용 결과는 success/failure여야 합니다')
    with store.db:
        store.db.execute('''INSERT INTO growth_usage
            (version_id,team_id,agent_id,kind,name,task_id,metric,outcome,used_at)
            VALUES(?,?,?,?,?,?,?,?,?)''',
            (version['id'], team_id, agent_id, kind, name, task_id, metric, outcome,
             time.time()))
    store.event(agent_id, 'growth_version_reused', {
        'version_id': version['id'], 'task_id': task_id, 'metric': metric,
        'outcome': outcome})
    return {'version_id': version['id'], 'task_id': task_id, 'metric': metric,
            'outcome': outcome}


def revert_if_degraded(store, *, team_id, agent_id, kind, name, observed, baseline,
                       min_ratio=0.9, qa_evidence):
    """Roll back to the previous approved version when measured quality drops."""
    ensure_schema(store)
    store.check_stop()
    if type(observed) not in (int, float) or type(baseline) not in (int, float):
        raise Blocked('성능 저하 판정에는 숫자 측정값이 필요합니다')
    current = activate(store, team_id=team_id, agent_id=agent_id, kind=kind, name=name)
    if observed >= baseline * min_ratio:
        return {'restored': False, 'reason': '성능 저하 기준 미만', 'version_id': current['id']}
    rows = [row for row in list_growth(store, team_id=team_id, agent_id=agent_id)
            if row['kind'] == kind and row['name'] == name
            and row['status'] == 'APPROVED' and row['version'] < current['version']]
    if not rows:
        raise Blocked('복원할 이전 승인 버전이 없습니다')
    previous = max(rows, key=lambda row: row['version'])
    evidence = (f'성능 저하 실측 observed={observed}, baseline={baseline}, '
                f'current v{current["version"]} → v{previous["version"]}; '
                f'{qa_evidence[:800]}')
    restored = restore_growth(store, previous['id'], qa_evidence=evidence)
    store.event(agent_id, 'growth_version_rolled_back', {
        'from': current['id'], 'to': restored['id'], 'observed': observed,
        'baseline': baseline})
    return {'restored': True, 'from': current['id'], 'version_id': restored['id'],
            'version': restored['version'], 'evidence': evidence}


def team_growth_status(store):
    """Honest per-team status: measured/approved or explicitly unverified."""
    ensure_schema(store)
    runs = store.db.execute('SELECT * FROM growth_runs ORDER BY created_at').fetchall()
    by_team = {}
    for row in runs:
        by_team.setdefault(row['team_id'], []).append(dict(row))
    result = []
    for team_id, (name, _purpose, _members) in TEAMS.items():
        measured = by_team.get(team_id, [])
        versions = [row for row in list_growth(store, team_id=team_id)
                    if row['status'] == 'APPROVED']
        result.append({
            'team_id': team_id, 'team': name,
            'status': 'VERIFIED' if measured else 'UNVERIFIED',
            'experiment_runs': len(measured),
            'approved_versions': len(versions),
            'agents_measured': sorted({row['agent_id'] for row in measured}),
        })
    return result
