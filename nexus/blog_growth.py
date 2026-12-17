"""Real T3 growth: a QA failure becomes a candidate writing rule.

The loop is deliberately concrete:

    real manuscript -> T4 rejection -> failure categories -> candidate rules
    -> baseline vs candidate on the SAME dossier with the SAME local model
    -> independent re-audit of the produced file -> approved version
    -> injected into the next real manuscript -> measured -> rollback if worse

No sample "keyword raises the score" shortcuts: every score below is computed
from a real generated manuscript file that a local LLM produced, and activation
requires both a measured gain and an independent audit that re-reads that file.
"""
import hashlib
import json
import re
import time
from pathlib import Path

from . import growth, local_ai
from .blog_live import (
    _blog_word_count, _grounding, fact_check_blog_manuscript, write_blog_artifact,
    write_blog_manuscript,
)
from .organization import active_growth, list_growth
from .state import Blocked, InfrastructureError

SKILL_NAME = 'T3 원고 근거·구조 수칙'
# Bump when the measured writing procedure changes, so the cooldown evaluates
# the new implementation instead of freezing the old one for six hours.
METHOD_VERSION = 8
COOLDOWN_SECONDS = 6 * 3600
MAX_EXPERIMENTS_PER_TASK = 1
PLACEHOLDER = re.compile(
    r'(?i)\[(?:todo|tbd|insert|작성\s*필요|출처\s*입력)[^\]]*\]|lorem\s+ipsum'
    r'|\{\{[^}]+\}\}|<[^>\n]{0,40}(?:placeholder|자리표시자)[^>\n]{0,40}>')

# Each category maps a real T4 rejection phrase to one concrete writing rule.
RULES = (
    ('citation_missing', r'인용이 없|인용한 출처가|존재하지 않는 출처 인용|참고 자료에 출처 누락'
                         r'|검증 배치가 없는 인용',
     '모든 사실 문장 끝에 실제 인용한 출처 번호를 붙이고, 서로 다른 출처를 2개 이상 인용한다.'),
    ('unsupported_number', r'수치가 .*없|수치가 인용 출처에',
     '수치·날짜·금액·비율은 인용한 출처 원문에 있는 값만 쓰고, 없으면 "확인되지 않음"이라고 쓴다.'),
    ('source_mismatch', r'인용문이 출처 원문에서 확인|출처와 내용상 연결|근거가 없|검증 근거가 없',
     '인용 번호는 그 문단의 내용과 실제로 맞는 출처에만 붙이고, 원문과 다른 주장은 하지 않는다.'),
    ('structure_missing', r'참고 자료 섹션|소제목|구조|맺음말|체크리스트',
     '도입 2문단, 소제목 3개 이상, 한계와 주의, 체크리스트 4개 이상, 맺음말 순서를 지킨다.'),
    ('length', r'분량 부족|단어',
     '본문을 공백 기준 600단어 이상으로 쓰고, 같은 말을 반복해 분량을 채우지 않는다.'),
    ('topic_missing', r'키워드가 원고에 없|주제어',
     '도입 첫 문단과 맺음말에 주제 문구를 정확히 쓰고 본문에서 2회 이상 언급한다.'),
    ('placeholder', r'자리표시자',
     '미완성 자리표시자나 빈 출처 표기를 남기지 않고, 확인되지 않은 부분은 문장으로 설명한다.'),
)

DEFAULT_SKILL = (
    '1. 모든 사실 주장 문장 끝에 그 근거 출처 번호를 [1] 형식으로 붙인다.\n'
    '2. 수치·날짜·기관명은 수집 원문에 실제로 있는 값만 쓰고, 없으면 "확인되지 않음"이라고 쓴다.\n'
    '3. 서로 다른 출처 2개 이상을 인용하고, 인용 번호는 문단 내용과 일치하는 출처에만 붙인다.\n'
    '4. 도입 2문단, 소제목 3개 이상, 한계와 주의, 체크리스트 4개 이상, 맺음말 구조를 지킨다.\n'
    '5. 600단어 이상으로 쓰되 같은 문장을 반복하지 않고, 미완성 자리표시자를 남기지 않는다.'
)

QA_CONDITIONS = ('동일 자료집·동일 로컬 모델·동일 시드·동일 검수 기준')


def classify(reasons):
    """Map real rejection text to deterministic rule categories."""
    if isinstance(reasons, str):
        reasons = [reasons]
    if not isinstance(reasons, (list, tuple)):
        raise Blocked('성장 후보 생성에는 실제 반려 사유가 필요합니다')
    text = '\n'.join(str(item) for item in reasons)
    if not text.strip():
        raise Blocked('성장 후보 생성에는 실제 반려 사유가 필요합니다')
    found = []
    for code, pattern, _rule in RULES:
        if re.search(pattern, text):
            found.append(code)
    return found


def candidate_rules(codes):
    if not codes:
        raise Blocked('분류된 실패 원인이 없어 개선 후보를 만들 수 없습니다')
    ordered = [code for code, _pattern, _rule in RULES if code in set(codes)]
    lines = [DEFAULT_SKILL]
    lines.append('')
    lines.append('이번 실패에서 확인된 추가 수칙:')
    for index, code in enumerate(ordered, 1):
        rule = next(rule for name, _pattern, rule in RULES if name == code)
        lines.append(f'{index}. {rule}')
    if 'citation_missing' in ordered:
        lines.append('[출처 선택] 가장 관련성 높은 두 출처만 사용하고, 섹션마다 하나씩 인용한다.')
    if any(code in ordered for code in ('length', 'citation_missing', 'source_mismatch')):
        # A measured coverage/length failure is fixed by a procedure, not by a
        # lower bar: explicit sections force one grounded citation per section.
        lines.append('[분할 집필] 소제목 12개로 나누어 섹션별로 끊어 쓴다.')
    return '\n'.join(lines)


def fingerprint(codes):
    payload = json.dumps(sorted(set(codes)), separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def content_sha256(content):
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def current_skill(store, *, team_id='T3', agent_id='T3-3'):
    """The writing rule actually injected into the next real manuscript."""
    version = active_growth(store, team_id=team_id, agent_id=agent_id,
                            kind='skill', name=SKILL_NAME)
    if version is None:
        return {'version_id': None, 'version': None, 'content': DEFAULT_SKILL,
                'sha256': content_sha256(DEFAULT_SKILL), 'source': 'builtin'}
    source = ('operating_default'
              if str(version.get('source') or '').startswith('baseline:')
              else 'approved')
    return {'version_id': version['id'], 'version': version['version'],
            'content': version['content'],
            'sha256': content_sha256(version['content']), 'source': source}


def _recent_events(store, kind, since):
    rows = store.db.execute('SELECT at, task, data FROM events WHERE kind=? AND at>=? '
                            'ORDER BY at DESC', (kind, since)).fetchall()
    result = []
    for row in rows:
        try:
            result.append({'at': row['at'], 'task': row['task'],
                           'data': json.loads(row['data'])})
        except (TypeError, ValueError):
            continue
    return result


def _valid_measurement(data):
    """A round is a measurement only if an arm actually produced a result."""
    if data.get('infra'):
        return False
    phases = [data.get(phase) or {} for phase in ('baseline', 'candidate')]
    return any(phase.get('success') is True or float(phase.get('quality') or 0) > 0
               for phase in phases)


def _measured_experiments(store):
    """Experiments that produced a result; infra/no-output rounds do not count."""
    return [row for row in _recent_events(store, 'growth_experiment_finished', 0)
            if _valid_measurement(row['data'])]


def _event_content_sha256(store, row):
    """Candidate hash for a finished round, including older events without it."""
    recorded = row['data'].get('content_sha256')
    if recorded:
        return recorded
    version_id = row['data'].get('version_id')
    if version_id is None:
        return None
    found = store.db.execute(
        'SELECT content FROM org_growth_versions WHERE id=?', (version_id,)).fetchone()
    return content_sha256(found['content']) if found else None


def propose_from_failures(store, *, task_id, reasons, agent_id='T3-3'):
    """Create one deterministic candidate per failure fingerprint, with limits."""
    store.check_stop()
    codes = classify(reasons)
    key = fingerprint(codes)
    content = candidate_rules(codes)
    hashed = content_sha256(content)
    # 후보는 실측 전에 등록된다. 실행 자체가 성립하지 않은 실험(모델·환경 오류)이
    # 남긴 후보는 중복으로 취급하지 않아야 수리를 마친 뒤 다시 측정할 수 있다.
    unmeasured = {row['data'].get('version_id')
                  for row in _recent_events(store, 'growth_experiment_finished', 0)
                  if not _valid_measurement(row['data'])}
    existing = [row for row in list_growth(store, team_id='T3', agent_id=agent_id)
                if row['kind'] == 'skill' and row['name'] == SKILL_NAME
                and content_sha256(row['content']) == hashed
                and (row['id'] not in unmeasured or row['status'] == 'APPROVED')]
    if existing:
        row = max(existing, key=lambda item: item['version'])
        return {'skipped': True, 'reason': '동일 개선 후보가 이미 등록되어 있습니다',
                'codes': codes, 'fingerprint': key, 'version_id': row['id'],
                'status': row['status'], 'content_sha256': hashed}
    now = time.time()
    measured = _measured_experiments(store)
    # The cooldown blocks re-running the *same* candidate, not testing a new
    # method for the same failure class. Identical content is already deduped.
    recent = [row for row in measured if row['data'].get('fingerprint') == key
              and _event_content_sha256(store, row) == hashed
              and int(row['data'].get('method_version') or 1) == METHOD_VERSION
              and now - row['at'] < COOLDOWN_SECONDS]
    if recent:
        raise Blocked('같은 실패 원인의 성장 실험은 6시간 cooldown 동안 다시 시작할 수 없습니다')
    per_task = [row for row in measured if row.get('task') == task_id]
    if len(per_task) >= MAX_EXPERIMENTS_PER_TASK:
        raise Blocked('이 작업에서는 이미 성장 실험을 1회 수행했습니다')
    return {'skipped': False, 'codes': codes, 'fingerprint': key,
            'content': content, 'content_sha256': hashed}


def _quality(store, text, dossier, min_words):
    """Measured quality of the real manuscript file, not of the model's claim."""
    sources = dossier.get('sources') or []
    body = text.partition('## 참고 자료')[0]
    words = _blog_word_count(body)
    cited = {int(number) for number in re.findall(r'\[(\d+)\]', body)}
    valid = {row['citation'] for row in sources}
    grounding, failures = _grounding(body, sources)
    checks = {
        'citations_at_least_two': len(cited & valid) >= 2,
        'no_unknown_citation': not (cited - valid),
        'length': words >= min_words,
        'no_placeholder': not PLACEHOLDER.search(body),
        'grounding': not failures,
        'structure': len(re.findall(r'(?m)^##\s+', body)) >= 3,
    }
    passed = sum(1 for value in checks.values() if value)
    score = round(100.0 * passed / len(checks), 2)
    return score, {'checks': checks, 'words': words, 'citations': sorted(cited),
                   'grounding_failures': failures[:10],
                   'paragraphs_checked': len(grounding)}


def _measure_factory(store, *, project_id, task_id, topic, dossier, model, min_words,
                     agent_id='T3-3'):
    def measure(content, workspace):
        manuscript = write_blog_manuscript(
            store, project_id=project_id, task_id=task_id, topic=topic, dossier=dossier,
            agent_id=agent_id, model=model, min_words=min_words, style_guide=content,
            skill={'version_id': None})
        artifact = write_blog_artifact(workspace, manuscript)
        text = (Path(workspace) / artifact['path']).read_text(encoding='utf-8')
        quality, audit = _quality(store, text, dossier, min_words)
        review = {'passed': False, 'reasons': None}
        try:
            passed = fact_check_blog_manuscript(
                store, project_id=project_id, task_id=task_id,
                manuscript_path=artifact['path'], workspace_root=workspace,
                dossier=dossier, model=model)
            review = {'passed': True, 'id': passed['id'],
                      'sha256': passed['sha256'],
                      'quotes': len(passed['verified_quotes'])}
        except Blocked as exc:
            review = {'passed': False, 'reasons': str(exc)[:600]}
        if not review['passed']:
            quality = min(quality, 60.0)
        return {'metrics': {'success': bool(review['passed']), 'quality': quality,
                            'errors': 0 if review['passed'] else 1,
                            'rework': max(0, int(manuscript['generation']['attempts']) - 1)},
                'path': artifact['path'], 'sha256': artifact['sha256'],
                'audit': audit, 'review': review,
                'manuscript_sha256': hashlib.sha256(
                    manuscript['body'].encode('utf-8')).hexdigest()}
    return measure


def _qa_factory(store, *, dossier, min_words):
    def qa(_content, result, workspace):
        """Independent audit: re-read the produced file instead of trusting metrics."""
        if not isinstance(result, dict):
            return {'passed': False, 'evidence': '독립 QA: 후보 실행 산출물이 없습니다'}
        target = (Path(workspace) / str(result.get('path') or '')).resolve()
        if not Path(workspace).resolve() in target.parents or not target.is_file():
            return {'passed': False, 'evidence': '독립 QA: 산출물 파일을 찾지 못했습니다'}
        data = target.read_bytes()
        actual = hashlib.sha256(data).hexdigest()
        if actual != result.get('sha256'):
            return {'passed': False, 'evidence': '독립 QA: 산출물 해시가 보고값과 다릅니다'}
        text = data.decode('utf-8', 'replace')
        score, audit = _quality(store, text, dossier, min_words)
        review = result.get('review') if isinstance(result.get('review'), dict) else {}
        failed = [name for name, ok in audit['checks'].items() if not ok]
        passed = (score >= 100.0 and review.get('passed') is True
                  and review.get('sha256') == actual)
        evidence = (f'독립 QA 재측정: 파일 sha256 {actual[:16]}…, 품질 {score}/100, '
                    f'실패 기준 {failed or "없음"}, T4 검수 통과 '
                    f'{"예" if review.get("passed") else "아니오"}, 조건 {QA_CONDITIONS[0]}')
        return {'passed': passed, 'evidence': evidence, 'score': score,
                'failures': failed}
    return qa


def evaluate(store, *, dossier, task_id, reasons, project_id=None, topic=None,
             model=None, min_words=600, min_gain=5.0, agent_id='T3-3',
             validation_dossier=None):
    """Measure baseline vs candidate on the same dossier and gate activation.

    The dossier here is the evaluation material. The next real task must use a
    different dossier, so the measured rule is verified on unseen work.
    """
    if not isinstance(dossier, dict) or dossier.get('status') != 'RESEARCH_VERIFIED':
        raise Blocked('성장 실험에는 검증된 실제 자료집이 필요합니다')
    if dossier.get('origin') != 'live_web':
        raise Blocked('성장 실험은 실제 웹 조사 자료집으로만 측정할 수 있습니다')
    proposal = propose_from_failures(store, task_id=task_id, reasons=reasons,
                                     agent_id=agent_id)
    # 실제 자료집의 프로젝트/작업 식별자를 그대로 써야 근거 대조를 통과한다.
    project_id = project_id or dossier.get('project_id') or f'growth-{task_id}'
    topic = topic or dossier.get('keyword') or ''
    if proposal['skipped']:
        return {'status': 'DUPLICATE', 'proposal': proposal,
                'message': proposal['reason']}
    validation = None
    if validation_dossier is not None:
        if (not isinstance(validation_dossier, dict)
                or validation_dossier.get('status') != 'RESEARCH_VERIFIED'
                or validation_dossier.get('origin') != 'live_web'):
            raise Blocked('후속 검증에는 별도의 실제 웹 자료집이 필요합니다')
        if validation_dossier.get('id') == dossier.get('id'):
            raise Blocked('평가 자료와 후속 검증 자료는 서로 달라야 합니다')
        validation = {'id': validation_dossier.get('id'),
                      'sources': len(validation_dossier.get('sources') or []),
                      'sha256': [row.get('content_sha256') for row
                                 in validation_dossier.get('sources') or []]}
    model = model or local_ai.MODEL
    store.event(task_id, 'growth_experiment_started', {
        'task_id': task_id,
        'fingerprint': proposal['fingerprint'], 'codes': proposal['codes'],
        'content_sha256': proposal['content_sha256'], 'model': model,
        'dossier': dossier.get('id'), 'dossier_sha256': [
            row['content_sha256'] for row in dossier['sources']],
        'validation_dossier': validation,
        'conditions': list(QA_CONDITIONS)})
    baseline = current_skill(store, agent_id=agent_id)
    result = growth.measure_experiment(
        store, team_id='T3', agent_id=agent_id, kind='skill', name=SKILL_NAME,
        content=proposal['content'], baseline_content=baseline['content'],
        task_id=task_id,
        measure=_measure_factory(store, project_id=project_id, task_id=task_id,
                                 topic=topic, dossier=dossier, model=model,
                                 min_words=min_words, agent_id=agent_id),
        qa=_qa_factory(store, dossier=dossier, min_words=min_words),
        min_quality_gain=min_gain)
    store.event(task_id, 'growth_experiment_finished', {
        'task_id': task_id, 'fingerprint': proposal['fingerprint'],
        'codes': proposal['codes'], 'content_sha256': proposal['content_sha256'],
        'method_version': METHOD_VERSION,
        'status': result['status'], 'version_id': result['version_id'],
        'baseline': result['baseline'], 'candidate': result['candidate'],
        'reasons': result['reasons'], 'infra': bool(result.get('infra')),
        'baseline_kind': result.get('baseline_kind'),
        'model': model, 'dossier': dossier.get('id'),
        'evaluation_dossier_sha256': [row['content_sha256']
                                      for row in dossier['sources']],
        'qa': result['qa'].get('evidence', '')[:800],
        'baseline_qa': (result.get('baseline_qa') or {}).get('evidence', '')[:800]})
    return {'status': result['status'], 'proposal': proposal, 'experiment': result,
            'baseline_skill': baseline, 'model': model,
            'evaluation_dossier': dossier.get('id'),
            'validation_dossier': (validation or {}).get('id')}


def record_applied(store, *, skill, task_id, manuscript, review):
    """Record that an approved rule actually shaped a real manuscript."""
    if not skill or not skill.get('version_id'):
        return {'recorded': False, 'reason': '기본 규범 사용: 승인 버전 없음'}
    revision = (manuscript or {}).get('sha256')
    if (not isinstance(review, dict) or type(review.get('passed')) is not bool
            or review.get('needs_review') or review.get('task_id', task_id) != task_id
            or not isinstance(revision, str) or not re.fullmatch('[a-f0-9]{64}', revision)
            or any(review.get(key, revision) != revision for key in ('sha256', 'reviewed_sha'))):
        return {'recorded': False, 'reason': '업무·산출물·검수 근거 미확인'}
    verdict = 'PASS' if review['passed'] else 'FAIL'
    if any(review.get(key, verdict) != verdict for key in ('status', 'verdict')):
        return {'recorded': False, 'reason': '검수 상태 불일치 또는 미승인'}
    score = 100.0 if review['passed'] else 0.0
    usage = growth.record_use(store, team_id='T3', agent_id='T3-3', kind='skill',
                              name=SKILL_NAME, task_id=task_id, metric=score,
                              outcome='success' if score else 'failure')
    store.event(task_id, 'growth_version_applied', {
        'version_id': skill['version_id'], 'content_sha256': skill['sha256'],
        'manuscript_sha256': manuscript.get('sha256'),
        'review_id': review.get('id'), 'verdict': verdict, 'score': score})
    return {'recorded': True, **usage}


def record_failure(store, *, skill, task_id, error, revert_after=2):
    """Count real failures for the active rule and roll back on repeated failure."""
    if not skill or not skill.get('version_id'):
        return {'recorded': False, 'reason': '기본 규범 사용: 복원 대상 없음'}
    score = 0.0
    with store.db:
        inserted = store.db.execute('''INSERT INTO growth_usage
            (version_id,team_id,agent_id,kind,name,task_id,metric,outcome,used_at)
            SELECT ?,?,?,?,?,?,?,?,? WHERE NOT EXISTS (
                SELECT 1 FROM growth_usage WHERE version_id=? AND task_id=? AND outcome='failure'
            )''',
            (skill['version_id'], 'T3', 'T3-3', 'skill', SKILL_NAME, task_id,
             score, 'failure', time.time(), skill['version_id'], task_id))
        if not inserted.rowcount:
            return {'recorded': False, 'restored': False, 'reason': '이미 집계한 업무 실패'}
    store.event(task_id, 'growth_version_failed', {
        'version_id': skill['version_id'], 'content_sha256': skill['sha256'],
        'error': str(error)[:600]})
    rows = store.db.execute(
        'SELECT count(*) FROM growth_usage WHERE version_id=? AND outcome=?',
        (skill['version_id'], 'failure')).fetchone()[0]
    if rows < revert_after:
        return {'recorded': True, 'failures': rows, 'restored': False}
    # The operating default has no earlier approved version. Rolling back is then
    # impossible, and a rollback error must never replace the real task failure
    # that is being recorded (a T4 rejection would be reported as "nothing to
    # restore" and the failure evidence would be lost).
    previous = [row for row in list_growth(store, team_id='T3', agent_id='T3-3')
                if row['kind'] == 'skill' and row['name'] == SKILL_NAME
                and row['status'] == 'APPROVED'
                and row['version'] < int(skill.get('version') or 0)]
    if not previous:
        return {'recorded': True, 'failures': rows, 'restored': False,
                'reason': '복원할 이전 승인 버전이 없습니다(운영 기본값 유지)'}
    baseline = float(len(RULES) * 10)
    try:
        rolled = growth.revert_if_degraded(
            store, team_id='T3', agent_id='T3-3', kind='skill', name=SKILL_NAME,
            observed=score, baseline=baseline,
            qa_evidence=(f'실제 원고 업무에서 {rows}회 연속 실패: {str(error)[:500]}'))
    except Blocked as exc:
        return {'recorded': True, 'failures': rows, 'restored': False,
                'reason': '복원 실패: ' + str(exc)[:300]}
    return {'recorded': True, 'failures': rows, **rolled}


def task_failure_reasons(store, task_id):
    """Read the real rejection reasons recorded for a finished task."""
    rows = store.db.execute(
        "SELECT kind, data FROM events WHERE task=? AND kind IN "
        "('t4_blog_factcheck_rejected','t3_blog_revision_requested',"
        "'t3_blog_manuscript_rejected') ORDER BY seq",
        (task_id,)).fetchall()
    reasons = []
    for row in rows:
        try:
            data = json.loads(row['data'])
        except (TypeError, ValueError):
            continue
        value = data.get('reasons') if isinstance(data, dict) else None
        if isinstance(value, list):
            reasons.extend(str(item) for item in value)
        elif isinstance(value, str) and value.strip():
            reasons.append(value)
    return reasons


def load_dossier(workspace_root, relative):
    """Load a persisted live dossier and re-verify its recorded source hashes."""
    from .business import _validate_workspace_path

    root = _validate_workspace_path(workspace_root or '')
    if not root or not root.is_dir():
        raise Blocked('자료집을 불러올 작업 폴더가 필요합니다')
    text = str(relative).replace('\\', '/')
    if text.startswith('/') or '..' in text.split('/') or ':' in text:
        raise Blocked('안전하지 않은 자료집 경로입니다')
    target = (root / text).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise Blocked('자료집 파일이 없습니다: ' + text)
    try:
        dossier = json.loads(target.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise Blocked('자료집 JSON을 읽을 수 없습니다') from exc
    if not isinstance(dossier, dict) or dossier.get('status') != 'RESEARCH_VERIFIED':
        raise Blocked('검증된 자료집만 성장 실험에 사용할 수 있습니다')
    if dossier.get('origin') != 'live_web':
        raise Blocked('실제 웹 조사 자료집만 성장 실험에 사용할 수 있습니다')
    sources = dossier.get('sources')
    if not isinstance(sources, list) or len(sources) < 2:
        raise Blocked('자료집에 출처가 2개 이상 필요합니다')
    for row in sources:
        if not isinstance(row, dict) or not row.get('content') or not row.get('url'):
            raise Blocked('자료집 출처 형식이 올바르지 않습니다')
        digest = hashlib.sha256(str(row['content']).encode('utf-8')).hexdigest()
        if row.get('archive_sha256') and digest != row['archive_sha256']:
            raise Blocked('보관된 자료집 원문이 기록과 다릅니다: ' + str(row.get('citation')))
    return dossier


def evaluate_from_task(store, *, task_id, workspace_root, dossier_path,
                       validation_path=None, **kwargs):
    reasons = task_failure_reasons(store, task_id)
    if not reasons:
        raise Blocked('이 작업에는 실제 블로그 반려 기록이 없습니다')
    dossier = load_dossier(workspace_root, dossier_path)
    if dossier.get('task_id') not in (None, task_id):
        raise Blocked('자료집이 이 작업 기록과 일치하지 않습니다')
    if validation_path:
        kwargs['validation_dossier'] = load_dossier(workspace_root, validation_path)
    return evaluate(store, dossier=dossier, task_id=task_id, reasons=reasons, **kwargs)


def failure_report(store, limit=12):
    """Group real recorded rejections by the rule class that failed.

    Only stored events are read: a class without events is never reported, so a
    repeated-failure signal cannot be inflated by the reporter itself.
    """
    rows = store.db.execute(
        "SELECT task, kind, at, data FROM events WHERE kind IN "
        "('t4_blog_factcheck_rejected','t3_blog_manuscript_rejected')"
        ' ORDER BY at').fetchall()
    classes = {}
    for row in rows:
        try:
            data = json.loads(row['data'])
        except (TypeError, ValueError):
            continue
        value = data.get('reasons') if isinstance(data, dict) else None
        if isinstance(value, list):
            text = '\n'.join(str(item) for item in value)
        elif isinstance(value, str):
            text = value
        else:
            text = ''
        codes = classify(text) if text.strip() else []
        for code in codes or ['unclassified']:
            entry = classes.setdefault(code, {
                'code': code, 'rejections': 0, 'tasks': [], 'last_at': 0,
                'sample': text[:160]})
            entry['rejections'] += 1
            if row['task'] and row['task'] not in entry['tasks']:
                entry['tasks'].append(row['task'])
            entry['last_at'] = max(entry['last_at'], row['at'])
    ordered = sorted(classes.values(), key=lambda item: (-item['rejections'], item['code']))
    for entry in ordered:
        # A class that keeps failing across different tasks is the one worth a
        # new method; one task retried twice is not a pattern yet.
        entry['recurring'] = len(entry['tasks']) >= 2 and entry['rejections'] >= 2
    return {'rejections': len(rows), 'classes': ordered[:limit],
            'recurring': [entry['code'] for entry in ordered if entry['recurring']]}


def status(store):
    """Honest T3 growth status: measured on real work or explicitly unverified."""
    growth.ensure_schema(store)
    versions = list_growth(store, team_id='T3')
    runs = store.db.execute('SELECT * FROM growth_runs WHERE team_id=?', ('T3',)).fetchall()
    usage = store.db.execute('SELECT count(*) FROM growth_usage WHERE team_id=?',
                             ('T3',)).fetchone()[0]
    active = current_skill(store)
    return {'team_id': 'T3', 'active': active,
            'versions': [{'id': row['id'], 'version': row['version'],
                          'status': row['status'], 'source': row['source'],
                          'content_sha256': content_sha256(row['content'])}
                         for row in versions],
            'experiment_runs': len(runs), 'real_uses': usage,
            'active_source': active['source'],
            'failures': failure_report(store),
            # An approved version of the operating default is not a measured
            # growth result; only a real approved candidate counts as verified.
            'verified': bool(usage and active['version_id']
                             and active['source'] == 'approved')}
