// Pure board model: shared by the browser UI and node:test. No DOM, no fetch.

export const TEAMS = [
  { id: 'head', name: '대표/총괄', purpose: '전체 조율', accent: '#ffc857' },
  { id: 'blog', name: '블로그팀', purpose: '글 · 리서치', accent: '#4fe0a3' },
  { id: 'youtube', name: '유튜브팀', purpose: '영상 제작', accent: '#ff8a7a' },
  { id: 'dev', name: '개발팀', purpose: '앱 · 자동화', accent: '#6cc6ff' },
  { id: 'qa', name: 'QA팀', purpose: '검수 · 재현', accent: '#b79cff' },
  { id: 'invest', name: '투자팀', purpose: '시장 분석', accent: '#ffc46b' }
];

export const STATUSES = ['대기', '계획중', '작업중', '검토중', '수정중', '완료', '차단'];
export const PRIORITIES = ['높음', '보통', '낮음'];

export const LIMITS = { title: 120, detail: 2000 };

const TONE = {
  대기: 'idle', 계획중: 'plan', 작업중: 'work', 검토중: 'review',
  수정중: 'rework', 완료: 'done', 차단: 'blocked'
};

const PRIORITY_TONE = { 높음: 'high', 보통: 'mid', 낮음: 'low' };

const PRIORITY_WEIGHT = { 높음: 0, 보통: 1, 낮음: 2 };

// The room shows the most urgent state that is actually present.
const STATE_ORDER = ['차단', '수정중', '검토중', '작업중', '계획중', '대기', '완료'];

const FILTERS = {
  all: () => true,
  active: (task) => task.status === '계획중' || task.status === '작업중',
  review: (task) => task.status === '검토중' || task.status === '수정중',
  blocked: (task) => task.status === '차단',
  done: (task) => task.status === '완료'
};

export function statusTone(status) {
  return TONE[status] || 'idle';
}

export function priorityTone(priority) {
  return PRIORITY_TONE[priority] || 'low';
}

export function teamById(id) {
  return TEAMS.find((team) => team.id === id) || null;
}

export function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]
  ));
}

export function validateDraft(draft) {
  const errors = {};
  const source = draft && typeof draft === 'object' ? draft : {};
  const title = typeof source.title === 'string' ? source.title.trim() : '';
  const detail = typeof source.detail === 'string' ? source.detail.trim() : '';
  if (!title) errors.title = '업무 제목을 입력하세요';
  else if (title.length > LIMITS.title) errors.title = `업무 제목은 ${LIMITS.title}자까지 쓸 수 있습니다`;
  if (detail.length > LIMITS.detail) errors.detail = `업무 설명은 ${LIMITS.detail}자까지 쓸 수 있습니다`;
  if (!TEAMS.some((team) => team.id === source.team)) errors.team = '담당 팀을 선택하세요';
  if (!STATUSES.includes(source.status)) errors.status = '상태 값이 올바르지 않습니다';
  if (!PRIORITIES.includes(source.priority)) errors.priority = '우선순위 값이 올바르지 않습니다';
  if (Object.keys(errors).length) return { ok: false, errors, value: null };
  return {
    ok: true,
    errors: {},
    value: { title, detail, team: source.team, status: source.status, priority: source.priority }
  };
}

export function summarize(tasks) {
  const rows = Array.isArray(tasks) ? tasks : [];
  const counts = Object.fromEntries(STATUSES.map((status) => [status, 0]));
  let high = 0;
  for (const task of rows) {
    if (counts[task.status] !== undefined) counts[task.status] += 1;
    if (task.priority === '높음') high += 1;
  }
  return {
    total: rows.length,
    active: counts['계획중'] + counts['작업중'],
    done: counts['완료'],
    review: counts['검토중'],
    rework: counts['수정중'],
    blocked: counts['차단'],
    waiting: counts['대기'],
    high,
    counts
  };
}

export function teamState(tasks) {
  const rows = Array.isArray(tasks) ? tasks : [];
  const present = new Set(rows.map((task) => task.status));
  for (const state of STATE_ORDER) {
    if (present.has(state)) return state;
  }
  return '대기';
}

export function teamBoard(tasks) {
  const rows = Array.isArray(tasks) ? tasks : [];
  return TEAMS.map((team) => {
    const mine = rows.filter((task) => task.team === team.id);
    const latest = mine.slice().sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0))[0] || null;
    return {
      id: team.id,
      name: team.name,
      purpose: team.purpose,
      total: mine.length,
      active: mine.filter((task) => task.status === '계획중' || task.status === '작업중').length,
      done: mine.filter((task) => task.status === '완료').length,
      review: mine.filter((task) => task.status === '검토중' || task.status === '수정중').length,
      blocked: mine.filter((task) => task.status === '차단').length,
      waiting: mine.filter((task) => task.status === '대기').length,
      state: teamState(mine),
      latest: latest ? latest.title : null
    };
  });
}

export function sortTasks(tasks) {
  return (Array.isArray(tasks) ? tasks.slice() : []).sort((a, b) => {
    const doneA = a.status === '완료' ? 1 : 0;
    const doneB = b.status === '완료' ? 1 : 0;
    if (doneA !== doneB) return doneA - doneB;
    const byPriority = (PRIORITY_WEIGHT[a.priority] ?? 3) - (PRIORITY_WEIGHT[b.priority] ?? 3);
    if (byPriority !== 0) return byPriority;
    return (b.updated_at || 0) - (a.updated_at || 0);
  });
}

export function filterTasks(tasks, { team = 'all', status = 'all' } = {}) {
  const predicate = FILTERS[status] || FILTERS.all;
  return (Array.isArray(tasks) ? tasks : []).filter(
    (task) => (team === 'all' || task.team === team) && predicate(task)
  );
}

export function formatTime(seconds) {
  const value = Number(seconds);
  if (!Number.isFinite(value) || value <= 0) return '기록 없음';
  const date = new Date(value * 1000);
  const two = (number) => String(number).padStart(2, '0');
  return `${two(date.getMonth() + 1)}/${two(date.getDate())} ${two(date.getHours())}:${two(date.getMinutes())}`;
}

// Connection states are separate from the task board: a failed state read
// must never look like an empty office, and an old server must be named.
export const CONNECTION_LABELS = Object.freeze({
  connecting: '연결 중…',
  online: '정상 연결',
  reconnecting: '재연결 중…',
  offline: '서버 연결 실패',
  'no-state': '상태 DB 미발견',
  'db-error': 'SQLite 오류',
  'api-error': 'API 오류',
  stale: '오래된 데이터',
  outdated: '구버전 서버 실행 중',
  'offline-mode': '오프라인 모드'
});

export const CONNECTION_TONES = Object.freeze({
  connecting: 'idle', online: 'done', reconnecting: 'plan', offline: 'blocked',
  'no-state': 'unknown', 'db-error': 'blocked', 'api-error': 'blocked',
  stale: 'unknown', outdated: 'blocked', 'offline-mode': 'unknown'
});

export function connectionKind({
  tasksOk, tasksNetwork = false, officeOk, officeStatus = 0, officeCode = null
} = {}) {
  // The task board is the base layer: when it cannot answer, nothing else is
  // trustworthy. A 404 for /api/office means an older server owns the port.
  if (!tasksOk) return tasksNetwork ? 'offline' : 'api-error';
  if (!officeOk) return officeStatus === 404 ? 'outdated' : 'api-error';
  if (officeCode === 'ok') return 'online';
  if (officeCode === 'no-state-db') return 'no-state';
  if (officeCode === 'state-open-error' || officeCode === 'state-query-error') return 'db-error';
  return 'api-error';
}
