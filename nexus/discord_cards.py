"""Discord embed cards built only from stored board/engine/approval records.

Every field is either read from a real record or shown as `기록 없음`. No
progress, employee, risk or next step is invented here; callers pass the rows
they already read from SQLite.
"""
import json
import time

from .organization import profile
from .task_board import TEAMS

COLORS = {
    '대기': 0x95A5A6,      # 회색
    '계획': 0x9B59B6,      # 보라
    '작업 중': 0x3498DB,   # 파랑
    '검수': 0x1ABC9C,      # 청록
    '승인 대기': 0xE67E22,  # 주황
    '차단': 0xE74C3C,      # 빨강
    '완료': 0x2ECC71,      # 초록
}
STATE_BY_STATUS = {
    '대기': '대기', '계획중': '계획', '작업중': '작업 중',
    '검토중': '검수', '수정중': '검수', '차단': '차단', '완료': '완료',
}
REPORT_FOOTER = 'NEXUS COMPANY · 저장된 실제 기록 기준'


def state_of(status, *, approval_pending=False):
    if approval_pending:
        return '승인 대기'
    return STATE_BY_STATUS.get(str(status or ''), '대기')


def color_of(state):
    return COLORS.get(state, COLORS['대기'])


def stamp(value=None):
    return time.strftime('%Y-%m-%d %H:%M:%S',
                         time.localtime(value or time.time()))


def _field(name, value, inline=True):
    text = value if value not in (None, '', []) else '기록 없음'
    return {'name': name, 'value': str(text)[:1024], 'inline': bool(inline)}


def _employee(agent_id):
    """Only real roster records are named; unknown ids are shown as stored."""
    if not agent_id:
        return None
    try:
        row = profile(str(agent_id))
        return f"{row['id']} · {row['role']}"
    except Exception:
        return str(agent_id)


def _steps(execution):
    steps = (execution or {}).get('steps')
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except ValueError:
            steps = []
    steps = [step for step in steps or [] if isinstance(step, dict)]
    current = next((step for step in steps if step.get('status') == 'RUNNING'), None)
    pending = [step for step in steps
               if step.get('status') not in ('COMPLETED', 'FAILED', 'SKIPPED')]
    following = None
    if pending:
        following = next((step for step in pending if step is not current), None)
    done = sum(1 for step in steps if step.get('status') == 'COMPLETED')
    return current, following, done, len(steps)


def _base_task_embed(task, execution, office_row, *, approval_pending=False,
                     label, now, extra=()):
    execution = execution or {}
    office_row = office_row or {}
    status = str(task.get('status') or office_row.get('status') or '대기')
    state = state_of(status, approval_pending=approval_pending)
    current, following, done, total = _steps(execution)
    owner = (office_row.get('owner') or (current or {}).get('owner')
             or execution.get('staff') or '')
    step = (office_row.get('step') or (current or {}).get('purpose')
            or execution.get('step') or '')
    next_step = ((following or {}).get('purpose') or office_row.get('next_action')
                 or '')
    employee = _employee(owner)
    fields = [
        _field('업무 번호', f"#{task.get('id')}"),
        _field('담당 부서', TEAMS.get(task.get('team'), task.get('team'))),
        _field('담당 직원', employee),
        _field('업무 상태', status if status == state else f'{status} · {state}'),
        _field('현재 단계', step or (f'{done}/{total} 단계 완료' if total else '')),
        _field('다음 단계', next_step),
        _field('보고 시간', stamp(now)),
    ]
    fields.extend(extra)
    description = str(task.get('detail') or '').strip()[:900]
    reason = (office_row.get('blocked_reason') or execution.get('error') or '')
    if status == '차단' or reason:
        description += ('\n\n' if description else '') + '차단 사유: ' + (str(reason)[:400] or '기록 없음')
    action = office_row.get('next_action')
    if action:
        description += '\n필요한 조치: ' + str(action)[:400]
    embed = {
        'title': f"[#{task.get('id')}] {str(task.get('title') or '')[:150]}",
        'color': color_of(state),
        'fields': fields,
        'footer': {'text': f'{REPORT_FOOTER} · {label}'},
    }
    if description:
        embed['description'] = description[:1900]
    return embed


def receipt_embed(task, execution=None, *, now=None):
    extra = [
        _field('우선순위', task.get('priority') or '기록 없음'),
        _field('접수 상태', '보드 등록 완료 · 실행 대기'),
    ]
    embed = _base_task_embed(task, execution, None, label='업무 접수',
                             now=now, extra=extra)
    embed['title'] = '📥 업무 접수 · ' + embed['title']
    return embed


def task_embed(task, execution=None, *, office_row=None, approval_pending=False,
               now=None, label='실시간 업무 현황'):
    return _base_task_embed(task, execution, office_row,
                            approval_pending=approval_pending, label=label,
                            now=now)


def approval_embed(approval, task, execution=None, *, office_row=None,
                   kind=None, now=None):
    task = task or {'id': approval.get('task'), 'title': '(보드에 없는 업무)',
                    'team': ''}
    execution = execution or {}
    office_row = office_row or {}
    risk = (office_row.get('blocked_reason') or execution.get('error')
            or office_row.get('next_action') or '')
    files = execution.get('files') or []
    embed = {
        'title': f"🔔 승인 요청 · #{task.get('id')} {str(task.get('title') or '')[:120]}",
        'color': color_of('승인 대기'),
        'fields': [
            _field('승인 ID', str(approval.get('id') or '')),
            _field('업무 번호', f"#{task.get('id')}"),
            _field('담당 부서', TEAMS.get(task.get('team'), task.get('team'))),
            _field('승인 사유', kind or '기록 없음'),
            _field('승인 대상', f"{task.get('title') or ''} · 결과 파일 {len(files)}개"),
            _field('위험 요소', str(risk)[:400] if risk else '저장된 위험 요소 없음'),
            _field('요청 시각', stamp(now)),
        ],
        'footer': {'text': f'{REPORT_FOOTER} · 봇은 자동 승인하지 않습니다'},
    }
    return embed


def approval_components(approval_id):
    return [{'type': 1, 'components': [
        {'type': 2, 'style': 3, 'label': '승인',
         'custom_id': f'nexus:approve:{approval_id}'},
        {'type': 2, 'style': 4, 'label': '반려',
         'custom_id': f'nexus:reject:{approval_id}'},
    ]}]


def result_embed(task, execution=None, *, report=None, translations=(),
                 now=None, label='최종 결과 보고', marker=''):
    execution = execution or {}
    report = report or {}
    rows = report.get('files') or []
    matches = sum(1 for row in rows if row.get('match'))
    qa = execution.get('qa')
    if isinstance(qa, dict) and qa:
        qa_text = 'QA 통과 (approved)' if qa.get('approved') else 'QA 미통과 (not approved)'
        if qa.get('reason'):
            qa_text += ' · ' + str(qa['reason'])[:200]
    elif qa is not None:
        qa_text = str(qa)[:200]
    else:
        qa_text = 'QA 기록 없음'
    ko = [row for row in translations if row.get('ok') and row.get('target')]
    failed = [row for row in translations if not row.get('ok')]
    translation_text = ('한국어 번역 ' + ', '.join(row['target'] for row in ko)
                        if ko else '번역 대상 없음')
    if failed:
        translation_text += ' · 번역 실패 ' + ', '.join(
            str(row.get('source')) for row in failed)
    files_text = '\n'.join(f"· {row.get('path')}" for row in rows[:6]) or '기록 없음'
    embed = {
        'title': f"📦 결과 보고 · #{task.get('id')} {str(task.get('title') or '')[:120]}",
        'color': color_of('검수'),
        'description': files_text[:1500],
        'fields': [
            _field('업무 번호', f"#{task.get('id')}"),
            _field('QA 결과', qa_text),
            _field('산출물', f'파일 {len(rows)}개'),
            _field('파일 무결성', f'{matches}/{len(rows)} 해시 일치'
                  + (f" · 누락 {len(report.get('missing') or [])}개"
                     if report.get('missing') else '')),
            _field('검토 상태', '시스템 QA 통과 · 사람 최종 승인 대기'
                  if qa_text.startswith('QA 통과') else '검토 대기'),
            _field('한국어 번역', translation_text),
            _field('보고 시간', stamp(now)),
        ],
        'footer': {'text': f'{REPORT_FOOTER} · {label}'
                   + (f' · {marker}' if marker else '')},
    }
    return embed


def error_embed(kind, data, *, task=None, execution=None, office_row=None,
                now=None, note=None):
    data = data or {}
    execution = execution or {}
    office_row = office_row or {}
    reasons = (data.get('reasons') or data.get('reason') or data.get('error')
               or execution.get('error') or '저장된 원인 없음')
    source = reasons if isinstance(reasons, str) else json.dumps(
        reasons, ensure_ascii=False)
    action = (office_row.get('next_action') or
              '차단 사유를 확인한 뒤 사람이 재개를 승인해야 합니다')
    fields = [
        _field('업무 번호', f"#{task.get('id')}" if task else (data.get('task') or '기록 없음')),
        _field('오류 종류', kind),
        _field('오류 원인', str(source)[:600]),
        _field('재개 조건', str(action)[:400]),
        _field('보고 시간', stamp(now)),
    ]
    if note:
        fields.insert(4, _field('한국어 설명', str(note)[:400]))
        fields.append(_field('원문 보존', str(source)[:400]))
    embed = {
        'title': '⛔ 오류·차단 보고',
        'color': color_of('차단'),
        'fields': fields,
        'footer': {'text': f'{REPORT_FOOTER} · 원문은 변경하지 않았습니다'},
    }
    return embed


def handoff_embed(data, task=None, *, now=None):
    data = data or {}
    state = {'org_handoff_created': '생성', 'org_handoff_accepted': '수락',
             'org_handoff_completed': '완료'}.get(str(data.get('kind') or ''), '기록')
    embed = {
        'title': '🤝 부서 간 업무 인계',
        'color': color_of('작업 중'),
        'fields': [
            _field('이전 부서', data.get('from_team') or data.get('from_agent') or '기록 없음'),
            _field('다음 부서', data.get('to_team') or data.get('to_agent') or '기록 없음'),
            _field('인계 상태', state),
            _field('업무 번호', f"#{task}" if task else '기록 없음'),
            _field('기록 시각', stamp(now)),
        ],
        'footer': {'text': f'{REPORT_FOOTER} · org_handoffs 원본' },
    }
    return embed


def department_embed(agent_id, *, status=None, detail=None, task=None, now=None):
    employee = _employee(agent_id)
    embed = {
        'title': f"🏢 {agent_id or '미확인'} 업무 기록",
        'color': color_of('작업 중' if status in ('RUNNING', 'queued', 'assigned')
                          else '대기'),
        'fields': [
            _field('직원', employee or '기록 없음'),
            _field('업무 번호', f"#{task}" if task else '기록 없음'),
            _field('상태', status or '기록 없음'),
            _field('세부 기록', detail or '기록 없음'),
            _field('기록 시각', stamp(now)),
        ],
        'footer': {'text': f'{REPORT_FOOTER} · 실제 직원 이벤트' },
    }
    return embed


def summary_embed(summary, stages, queue=(), now=None):
    summary = summary or {}
    stages = stages or {}
    embed = {
        'title': '📊 진행 현황',
        'color': color_of('작업 중' if stages.get('진행') else '대기'),
        'fields': [
            _field('대기', stages.get('대기', 0)),
            _field('진행', stages.get('진행', 0)),
            _field('검수', stages.get('검수', 0)),
            _field('승인 대기', summary.get('approvals', 0)),
            _field('차단', stages.get('차단', 0)),
            _field('완료', stages.get('완료', 0)),
            _field('대기 순번', '\n'.join(
                f"#{row.get('id')} {row.get('title')} · {row.get('start_hint') or '기록 없음'}"
                for row in list(queue)[:5]) or '대기 업무 없음', False),
            _field('보고 시간', stamp(now)),
        ],
        'footer': {'text': f'{REPORT_FOOTER} · 웹 오피스와 같은 원본' },
    }
    return embed


def system_embed(rows, summary, *, pending=0, transport='', now=None):
    fields = [
        _field('보드 업무', f"전체 {summary.get('total', 0)} · 대기 {summary.get('waiting', 0)} · "
              f"진행 {summary.get('active', 0)} · 검수 {summary.get('review', 0)}"),
        _field('승인 대기', pending),
        _field('전송 방식', transport),
    ]
    for name, ok, detail in rows:
        fields.append(_field(name, ('정상' if ok else '확인 필요')
                             + (f' ({detail})' if detail else '')))
    embed = {
        'title': '🛠️ 시스템 상태',
        'color': color_of('완료' if all(row[1] for row in rows) else '차단'),
        'fields': fields + [_field('확인 시각', stamp(now))],
        'footer': {'text': 'NEXUS COMPANY · 서비스 연결 확인' },
    }
    return embed
