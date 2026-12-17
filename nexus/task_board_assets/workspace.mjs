// Live work summary used by the tower, the employee panel and node:test.
// Every value is read from the office snapshot; nothing is estimated.
import { formatTime } from './board.mjs';

export const STAGE_ORDER = ['대기', '진행', '검수', '차단', '완료'];
export const STAGE_TONE = {
  '대기': 'plan', '진행': 'work', '검수': 'review', '차단': 'blocked', '완료': 'done'
};

export function stageTone(stage) {
  return STAGE_TONE[stage] || 'unknown';
}

function liveOf(office) {
  return office && office.available === true && office.live ? office.live : null;
}

export function stageCounts(office) {
  const live = liveOf(office);
  const counts = { '대기': 0, '진행': 0, '검수': 0, '차단': 0, '완료': 0 };
  if (!live) return counts;
  if (live.stages && typeof live.stages === 'object') {
    for (const stage of STAGE_ORDER) counts[stage] = Number(live.stages[stage]) || 0;
    return counts;
  }
  for (const row of live.tasks || []) {
    if (row && counts[row.stage] !== undefined) counts[row.stage] += 1;
  }
  return counts;
}

export function taskRows(office, stage) {
  const live = liveOf(office);
  if (!live) return [];
  const rows = Array.isArray(live.tasks) ? live.tasks : [];
  return stage ? rows.filter((row) => row && row.stage === stage) : rows.slice();
}

// Pending approvals are the only ones shown as a request. An expired or used
// approval stays in the raw history but is never displayed as waiting.
export function approvalAlerts(office) {
  const live = liveOf(office);
  const rows = live && live.approvals && Array.isArray(live.approvals.rows)
    ? live.approvals.rows : [];
  return rows
    .filter((row) => row && row.status === '승인 대기' && row.awaiting_human !== false)
    .map((row) => ({
      id: row.id, task: row.task, kind: row.kind || '미확인',
      owner: row.owner || null,
      remaining: Number(row.expires) > 0
        ? Math.max(0, Math.round(Number(row.expires) - Date.now() / 1000)) : null
    }))
    .sort((left, right) => (left.remaining ?? -1) - (right.remaining ?? -1));
}

// Blocked work always carries the stored reason and the next required action.
export function blockerRows(office) {
  const live = liveOf(office);
  const rows = live && Array.isArray(live.diagnosis?.tasks) ? live.diagnosis.tasks : [];
  return rows
    .filter((row) => row && (row.stage === '차단' || row.cause === 'blocked'
      || row.status === 'BLOCKED'))
    .map((row) => ({
      task: row.task, title: row.title || '',
      reason: row.reason || row.label || '차단 사유 기록 없음',
      action: row.next_action || '사람이 원인을 확인해야 합니다',
      owner: row.owner || null, at: row.last_event_at || null
    }));
}

// Queue rank and what can actually be checked before a step starts.
export function queueRows(office) {
  const live = liveOf(office);
  const rows = live && Array.isArray(live.queue) ? live.queue : [];
  return rows.map((row, index) => ({
    task: row.task, step: row.step, owner: row.owner || null,
    purpose: row.purpose || '', status: row.status,
    position: Number(row.position) || index + 1,
    blockedBy: Array.isArray(row.blocked_by) ? row.blocked_by : [],
    hint: row.start_hint || '시작 조건 기록 없음',
    priority: row.priority || 'internal'
  }));
}

// Real cross-team delivery records, newest first.
export function handoffRows(office, limit = 12) {
  const live = liveOf(office);
  const rows = live && Array.isArray(live.handoffs) ? live.handoffs : [];
  return rows
    .filter((row) => row && row.task_id)
    .map((row) => ({
      task: row.task_id,
      from: row.from_agent || row.from_team || '미확인',
      to: row.to_agent || row.to_team || '미확인',
      status: row.status || '미확인',
      purpose: row.purpose || '',
      at: row.updated_at || null
    }))
    .sort((left, right) => (Number(right.at) || 0) - (Number(left.at) || 0))
    .slice(0, Math.max(0, limit));
}

// Everything one employee needs for their own panel, from exact owner records.
export function employeeWork(person, office) {
  const live = liveOf(office);
  const empty = {
    current: null, stage: null, approvals: [], blocker: null, queue: null,
    handoffs: [], line: '상태 API 연결 후 확인할 수 있어요.'
  };
  if (!live || !person) return empty;
  const agent = (live.agents || []).find((row) => row && row.id === person.id);
  // The office snapshot names the current task `task_id`; older surfaces used
  // `task`. Accept both instead of silently losing the join.
  const taskId = agent?.current?.task || agent?.current?.task_id;
  const tasks = Array.isArray(live.tasks) ? live.tasks : [];
  const task = tasks.find((row) => row && row.id === taskId) || null;
  const approvals = (live.approvals?.rows || [])
    .filter((row) => row && row.status === '승인 대기' && row.awaiting_human !== false && row.owner === person.id)
    .map((row) => ({ id: row.id, kind: row.kind || '미확인', task: row.task }));
  const queue = (live.queue || []).find((row) => row && row.owner === person.id) || null;
  const diagnosis = (live.diagnosis?.tasks || [])
    .find((row) => row && row.task === taskId) || null;
  const blocker = task && task.stage === '차단' ? {
    reason: task.blocked_reason || diagnosis?.reason || '차단 사유 기록 없음',
    action: task.next_action || diagnosis?.next_action || '사람 확인 필요'
  } : (diagnosis && diagnosis.cause === 'blocked' ? {
    reason: diagnosis.reason || '차단 사유 기록 없음',
    action: diagnosis.next_action || '사람 확인 필요'
  } : null);
  const handoffs = (live.handoffs || [])
    .filter((row) => row && (row.from_agent === person.id || row.to_agent === person.id))
    .map((row) => ({
      task: row.task_id,
      from: row.from_agent || row.from_team || '미확인',
      to: row.to_agent || row.to_team || '미확인',
      status: row.status || '미확인'
    }));
  const line = agent?.current
    ? [agent.current.purpose, taskId].filter(Boolean).join(' · ')
    : (office.available === true ? '현재 연결된 업무가 없습니다.' : empty.line);
  return { current: task, stage: task?.stage || null, agent, approvals,
           blocker, queue, handoffs, line };
}

export function stageLine(office) {
  const counts = stageCounts(office);
  return STAGE_ORDER.map((stage) => `${stage} ${counts[stage]}`).join(' · ');
}

export function stamp(at) {
  const value = Number(at);
  return value > 0 ? formatTime(value) : '시간 기록 없음';
}
