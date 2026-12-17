import { createCompanion } from './companion.mjs';
import {mountGameLayout,decorateEmployee,appendRecords,replyTo} from './employee-panel.mjs';
import { stageCounts, approvalAlerts, blockerRows, queueRows, handoffRows, stageLine } from './workspace.mjs';
import { createEncyclopedia, matchingPeople } from './encyclopedia.mjs';
import { spriteMarkup, characterArt, paintSprite } from './sprites.mjs';
// NEXUS TOWER UI. All network access goes through the local JSON API.
import {
  CONNECTION_LABELS, CONNECTION_TONES, PRIORITIES, STATUSES, TEAMS, connectionKind,
  escapeHtml, filterTasks, formatTime, priorityTone, sortTasks, statusTone, summarize,
  teamBoard, teamById, validateDraft
} from './board.mjs';
import {
  FLOORS, agentStatus, approvalMissions, boardTeamOf, buildCharacters,
  detailRows, handoffMissions, teamTheme, teamIdForBoard
} from './tower.mjs';
import { OFFLINE_ROSTER } from './roster.mjs';
import { createTowerScene } from './scene.mjs';

const state = {
  tasks: [],
  summary: summarize([]),
  counts: {},
  rooms: [],
  filter: { team: 'all', status: 'all' },
  editing: null,
  selected: null,
  office: null,
  officeError: null,
  floor: 'F7',
  view: 'overview',
  character: null,
  paused: false,
  staged: true,
  lowSpec: false,
  submitKey: ''
};

// Connection state is tracked apart from the office snapshot so a failed
// read is never shown as an empty office.
const CONNECTION_LIMIT = 5;
const connection = { kind: 'connecting', error: null, lastOk: null, retries: 0, timer: 0 };

const $ = (id) => document.getElementById(id);

// A duplicate click or an HTTP retry must not register the same task twice.
function newSubmitKey() {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  return [...bytes].map((byte) => byte.toString(16).padStart(2, '0')).join('');
}
let scene = null;
let characterCache = { key: null, rows: [] };
let toastHandle = 0;
let officeLoading = false;

function profiles() {
  const rows = state.office && Array.isArray(state.office.profiles)
    ? state.office.profiles : [];
  // The roster is a fixed display layer: a missing or failed state API
  // never empties the 37 characters.
  return rows.length ? rows : OFFLINE_ROSTER;
}

function characters() {
  const rows = profiles();
  const key = rows.map((row) => `${row.id}:${row.team_id}:${row.kind}:${row.role}`).join('|');
  if (characterCache.key !== key) {
    characterCache = { key, rows: buildCharacters(rows) };
  }
  return characterCache.rows;
}

function live() {
  return state.office && state.office.available === true ? state.office.live : null;
}

function characterById(id) {
  return characters().find((row) => row.id === id) || null;
}

function missions() {
  const approvals = live() && live().approvals ? live().approvals : null;
  const visitors = new Set();
  return [...approvalMissions(approvals, characters()), ...handoffMissions(state.office, 20)]
    .flatMap((mission) => {
      if (mission.kind === 'handoff' && mission.scope !== 'agent') return [];
      const fromCharacter = characterById(mission.fromAgent);
      const toCharacter = characterById(mission.toAgent);
      if (!fromCharacter || !toCharacter) return [];
      if (fromCharacter.teamId !== mission.fromTeam || toCharacter.teamId !== mission.toTeam) return [];
      if (visitors.has(fromCharacter.id)) return [];
      visitors.add(fromCharacter.id);
      return [{ ...mission, fromCharacter, toCharacter }];
    });
}

function fillSelect(select, pairs) {
  select.textContent = '';
  for (const [value, label] of pairs) {
    const option = document.createElement('option');
    option.value = value;
    option.textContent = label;
    select.appendChild(option);
  }
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers: { 'Content-Type': 'application/json', ...(options.headers || {}) }
    });
  } catch (cause) {
    const failure = new Error('서버에 연결할 수 없습니다');
    failure.kind = 'network';
    throw failure;
  }
  const text = await response.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch (cause) {
    data = {};
  }
  if (!response.ok) {
    const failure = new Error(data.error || `요청을 처리하지 못했습니다 (${response.status})`);
    failure.status = response.status;
    failure.kind = response.status === 404 ? 'missing-route' : 'http';
    throw failure;
  }
  return data;
}

function toast(message) {
  const node = $('toast');
  node.textContent = message;
  node.hidden = false;
  const handle = ++toastHandle;
  window.setTimeout(() => {
    if (handle === toastHandle) node.hidden = true;
  }, 2600);
}

function selectedTask() {
  return state.tasks.find((task) => String(task.id) === String(state.selected)) || null;
}

function selectedCharacter() {
  return characters().find((row) => row.id === state.character) || null;
}

/* ---------- summary, office rooms, status ---------- */

function renderSummary() {
  const summary = state.summary;
  $('statTotal').textContent = summary.total;
  $('statActive').textContent = summary.active;
  const counts = state.counts || {};
  $('statActiveNote').textContent = `계획 ${counts['계획중'] || 0} · 작업 ${counts['작업중'] || 0}`;
  $('statDone').textContent = summary.done;
  $('statReview').textContent = summary.review;
  $('statBlocked').textContent = summary.blocked;
  $('statHigh').textContent = `우선순위 높음 ${summary.high}건`;
  $('statRework').textContent = `수정 중 ${summary.rework}건`;
  $('doneBar').value = summary.total ? Math.round((summary.done / summary.total) * 100) : 0;
  const stages = live()?.tasks ? stageCounts(state.office) : null;
  $('hudSummary').title = stages ? '최근 엔진 업무 기준' : '업무 보드 기준';
  $('hudSummary').innerHTML=[['직원',characters().length+'명'],['대기',stages?.대기 ?? counts.대기 ?? 0],['진행',stages?.진행 ?? summary.active],['검수',stages?.검수 ?? summary.review],['승인',live()?approvalAlerts(state.office).length:'—'],['완료',stages?.완료 ?? summary.done]].map(([label,value])=>`<span class="hud-stat" data-label="${label}">${label} <b>${Number.isFinite(value)?value:escapeHtml(String(value))}</b></span>`).join('');
}

function roomMarkup(room) {
  const active = state.filter.team === room.id;
  const tone = statusTone(room.state);
  return `
    <button type="button" class="room${active ? ' is-active' : ''}" data-team="${room.id}" data-tone="${tone}" aria-pressed="${active}">
      <span class="room-head">
        <span class="room-name">${escapeHtml(room.name)}</span>
        <span class="room-badge" data-tone="${tone}">${escapeHtml(room.state)}</span>
      </span>
      <span class="room-scene" aria-hidden="true">
        <span class="desk"></span>
        <span class="agent"><span class="head"></span><span class="body"></span><span class="legs"></span></span>
        <span class="plant"></span>
      </span>
      <span class="room-stats">${[`업무 ${room.total}`, `진행 ${room.active}`, `완료 ${room.done}`, `차단 ${room.blocked}`]
        .map((label) => `<span>${label}</span>`).join('')}</span>
    </button>`;
}

function renderOffice() {
  if (!state.tasks.length) {
    $('officeGrid').innerHTML = `
      <div class="empty empty-office">
        <h3>아직 등록된 업무가 없습니다</h3>
        <p>업무를 등록하면 팀 방과 픽셀 사옥의 층 상태가 함께 채워집니다.</p>
      </div>`;
    $('officeDetail').hidden = true;
    return;
  }
  $('officeGrid').innerHTML = state.rooms.map(roomMarkup).join('');
  const team = state.filter.team === 'all' ? null
    : state.rooms.find((room) => room.id === state.filter.team);
  $('officeDetail').hidden = !team;
  $('filterClear').hidden = !team;
  if (!team) return;
  $('officeDetailTitle').textContent = `${team.name} · ${team.state}`;
  $('officeDetailBody').textContent = [
    `업무 ${team.total}건`, `진행 ${team.active}`, `완료 ${team.done}`,
    `검토 ${team.review}`, `차단 ${team.blocked}`,
    team.latest ? `최근 업무 “${team.latest}”` : '등록된 업무 없음'
  ].join(' · ');
}

function renderStatus() {
  const counts = state.counts || {};
  const total = Math.max(state.summary.total, 1);
  $('statusTotal').textContent = `${state.summary.total}건`;
  $('statusList').innerHTML = STATUSES.map((status) => {
    const count = counts[status] || 0;
    return `
      <li data-tone="${statusTone(status)}">
        <span class="status-name">${status}</span>
        <span class="status-count">${count}</span>
        <progress class="meter status-meter" max="${total}" value="${count}" aria-label="${status} ${count}건"></progress>
      </li>`;
  }).join('');
}

function renderRecent() {
  const visible = sortTasks(state.tasks).slice(0, 6);
  if (!visible.length) {
    $('overviewRecent').innerHTML = '<p class="empty-note">등록된 업무가 없습니다. 업무 관리에서 첫 업무를 추가하세요.</p>';
    return;
  }
  $('overviewRecent').innerHTML = visible.map((task) => {
    const team = teamById(task.team);
    return `
      <button type="button" class="recent" data-id="${task.id}" data-tone="${statusTone(task.status)}">
        <span class="recent-title">${escapeHtml(task.title)}</span>
        <span class="recent-meta">${escapeHtml(team ? team.name : task.team)} · ${escapeHtml(task.status)} · ${escapeHtml(formatTime(task.updated_at))}</span>
      </button>`;
  }).join('');
}

function floorSummaryMarkup(floor) {
  const rows = characters().filter((row) => row.floorId === floor.id);
  const counts = { 대기: 0, 계획중: 0, 작업중: 0, 검토중: 0, 차단: 0, 완료: 0, 미확인: 0 };
  for (const row of rows) {
    const status = agentStatus(row, state.office).label;
    if (counts[status] !== undefined) counts[status] += 1;
  }
  const busiest = ['차단', '작업중', '검토중', '계획중', '대기', '완료', '미확인']
    .find((label) => counts[label] > 0) || '미확인';
  const board = floor.boardTeam ? state.rooms.find((room) => room.id === floor.boardTeam) : null;
  return `
    <button type="button" class="floor-row" data-floor="${floor.id}" data-tone="${statusTone(busiest === '미확인' ? '대기' : busiest)}">
      <span class="floor-level">${floor.level}F</span>
      <span class="floor-name">${escapeHtml(floor.name)}</span>
      <span class="floor-note">${rows.length}명 · ${escapeHtml(busiest)}${board ? ` · 업무 ${board.total}` : ' · 보드 없음'}</span>
    </button>`;
}

function renderFloorSummary() {
  $('floorSummary').innerHTML = FLOORS.map(floorSummaryMarkup).join('');
}

/* ---------- tower ---------- */

/* ---------- operations summary (approvals, blockers, queue, handoffs) ---------- */

function remainText(seconds) {
  if (seconds === null || seconds === undefined) return '만료 시각 없음';
  if (seconds <= 0) return '만료됨';
  const minutes = Math.floor(seconds / 60);
  return minutes > 0 ? `${minutes}분 남음` : `${seconds}초 남음`;
}

function opsMarkup() {
  if (!state.office || state.office.available !== true) {
    return '<p class="empty-note">NEXUS 실행 기록 연결 끊김 · 업무 요약 미확인</p>';
  }
  const counts = stageCounts(state.office);
  const alerts = approvalAlerts(state.office);
  const blockers = blockerRows(state.office);
  const queue = queueRows(state.office);
  const handoffs = handoffRows(state.office, 8);
  const blocks = [];
  blocks.push(`<div class="ops-stages" role="list" aria-label="업무 구분 현황">` +
    ['대기', '진행', '검수', '차단', '완료'].map((stage) =>
      `<span class="ops-stage" data-tone="${{ '대기': 'plan', '진행': 'work', '검수': 'review', '차단': 'blocked', '완료': 'done' }[stage]}" role="listitem"><b>${counts[stage]}</b>${stage}</span>`).join('') +
    '</div>');
  blocks.push('<div class="ops-block" data-kind="approval"><h3>승인 요청 알림 <span>' + alerts.length + '건</span></h3>' +
    (alerts.length ? alerts.slice(0, 5).map((row) =>
      `<details class="ops-row" data-tone="review"><summary>${escapeHtml(row.kind)} · 업무 ${escapeHtml(String(row.task).slice(0, 8))} · ${escapeHtml(remainText(row.remaining))}</summary>` +
      `<p>담당자: ${escapeHtml(row.owner || '단일 담당자 미확인')}</p>` +
      `<p>승인 ID: ${escapeHtml(String(row.id).slice(0, 12))}</p>` +
      '<p class="muted">승인은 대표가 직접 처리합니다. 화면에서 대신 승인하지 않습니다.</p></details>').join('')
      : '<p class="empty-note">승인 대기 없음</p>') + '</div>');
  blocks.push('<div class="ops-block" data-kind="blocked"><h3>차단 사유 · 필요한 조치 <span>' + blockers.length + '건</span></h3>' +
    (blockers.length ? blockers.slice(0, 5).map((row) =>
      `<div class="ops-card" data-tone="blocked"><p class="ops-title">${escapeHtml(row.title || String(row.task).slice(0, 8))}</p>` +
      `<p>사유: ${escapeHtml(row.reason)}</p><p>조치: ${escapeHtml(row.action)}</p></div>`).join('')
      : '<p class="empty-note">차단된 업무 없음</p>') + '</div>');
  blocks.push('<div class="ops-block" data-kind="queue"><h3>대기 순번 · 시작 예상 <span>' + queue.length + '건</span></h3>' +
    (queue.length ? '<ol class="ops-queue">' + queue.slice(0, 8).map((row) =>
      `<li><span class="ops-rank">${row.position}</span><span>${escapeHtml(row.step || '단계 미확인')} · ${escapeHtml(row.owner || '담당자 미확인')}` +
      `<em>${escapeHtml(row.hint)}</em></span></li>`).join('') + '</ol>'
      : '<p class="empty-note">대기 중인 단계 없음</p>') + '</div>');
  blocks.push('<div class="ops-block" data-kind="handoff"><h3>부서 간 업무 전달 기록 <span>' + handoffs.length + '건</span></h3>' +
    (handoffs.length ? handoffs.map((row) =>
      `<p class="ops-handoff">${escapeHtml(row.from)} → ${escapeHtml(row.to)} · ${escapeHtml(row.status)} · ${escapeHtml(String(row.task).slice(0, 8))}</p>`).join('')
      : '<p class="empty-note">부서 간 인계 기록 없음</p>') + '</div>');
  blocks.push(`<p class="ops-note">${escapeHtml(stageLine(state.office))} · 저장된 업무·이벤트 기록에서만 계산</p>`);
  return blocks.join('');
}

function renderOps() {
  const html = opsMarkup();
  for (const id of ['opsPanel', 'opsPanelTower']) {
    const host = document.getElementById(id);
    if (host) host.innerHTML = html;
  }
  const badge = document.getElementById('opsAlert');
  if (badge) {
    const count = state.office?.available === true ? approvalAlerts(state.office).length : 0;
    badge.textContent = count ? `승인 요청 ${count}` : '승인 요청 0';
    badge.dataset.tone = count ? 'review' : 'idle';
  }
}

function renderFloorInfo(floor, rows, statuses) {
  const board = floor.boardTeam ? state.rooms.find((room) => room.id === floor.boardTeam) : null;
  const running = rows.filter((row) => statuses[row.id].label === '작업중').length;
  const blocked = rows.filter((row) => statuses[row.id].label === '차단').length;
  const theme = teamTheme(floor.teamId);
  const parts = [
    `<p class="floor-summary-line">${floor.level}층 · ${escapeHtml(floor.name)} · ${escapeHtml(floor.purpose)}</p>`,
    `<p class="floor-summary-line">팀 공간 · ${escapeHtml(theme.motto)}</p>`,
    `<p class="floor-summary-line">직원 ${rows.length}명 · 실제 작업 ${running}명 · 차단 ${blocked}명</p>`,
    board
      ? `<p class="floor-summary-line">수동 업무 ${board.total}건 · 진행 ${board.active} · 검토 ${board.review} · 차단 ${board.blocked}</p>`
      : '<p class="floor-summary-line">이 팀은 수동 업무 보드에 없습니다. 타워에만 표시됩니다.</p>'
  ];
  if (!state.office || state.office.available !== true) {
    parts.push('<p class="floor-summary-line muted">NEXUS 실행 기록 연결 끊김 · 업무 상태 미확인</p>');
  }
  const people = rows.length ? `<ul class="floor-people">${rows.map((row) => {
    const status = statuses[row.id];
    return `<li>
      <button type="button" class="person-chip" data-agent="${escapeHtml(row.id)}" data-tone="${status.tone}">
        <span class="person-name">${escapeHtml(row.name)}</span>
        <span class="person-role">${escapeHtml(row.rank)} · ${escapeHtml(row.role)}</span>
        <span class="person-state" data-tone="${status.tone}">${escapeHtml(status.label)}</span>
      </button>
    </li>`;
  }).join('')}</ul>` : '<p class="empty-note">표시할 직원 프로필이 없습니다.</p>';
  $('floorInfo').innerHTML = parts.join('') + people;
}

function renderTowerDetail(statuses) {
  const character = selectedCharacter();
  if ($('employeeTalk').dataset.person !== character?.id) $('employeeTalk').close();
  $('towerAgentPanel').hidden = !character;
  document.querySelector('.tower-shell').classList.toggle('has-person',Boolean(character));
  if (!character) return;
  decorateEmployee(character,state.office);
  const status = statuses && statuses[character.id]
    ? statuses[character.id] : agentStatus(character, state.office);
  $('towerAgentName').textContent = character.name;
  const tag = $('towerAgentTag');
  tag.textContent = status.label;
  tag.dataset.tone = status.tone;
  const theme = teamTheme(character.teamId);
  $('towerTeamMotto').textContent = `${theme.name} · ${theme.motto}`;
  const list = $('towerDetailList');
  list.textContent = '';
  for (const [label, value, known] of detailRows(character, state.office)) {
    const term = document.createElement('dt');
    term.textContent = label;
    const detail = document.createElement('dd');
    detail.textContent = value;
    if (!known) detail.dataset.known = 'false';
    list.appendChild(term);
    list.appendChild(detail);
  }
  const link = $('towerBoardLink');
  const team = boardTeamOf(character);
  link.disabled = !team;
  link.textContent = team ? '이 팀 업무 보기' : '수동 업무 보드 없음';
}

function renderTower() {
  if (!scene) return;
  const floor = FLOORS.find((row) => row.id === state.floor) || FLOORS[0];
  const all = characters();
  const rows = all.filter((row) => row.floorId === floor.id);
  const statuses = {};
  for (const row of all) statuses[row.id] = agentStatus(row, state.office);
  for (const button of $('floorChips').querySelectorAll('button[data-floor]')) {
    button.setAttribute('aria-pressed', String(button.dataset.floor === floor.id));
  }
  $('floorTitle').textContent = `${floor.level}F · ${floor.name}`;
  const running = rows.filter((row) => statuses[row.id].label === '작업중').length;
  const theme = teamTheme(floor.teamId);
  $('floorMeta').textContent = `${floor.purpose} · ${theme.motto} · 직원 ${rows.length}명 · 실제 작업 ${running}명 · ${floor.boardTeam ? '수동 업무 보드 연결' : '수동 업무 보드 없음'}`;
  const staged = missions();
  $('missionNote').textContent = staged.length
    ? `연출 · 인계 ${staged.filter((row) => row.kind === 'handoff').length}건 · 승인 대기 ${staged.filter((row) => row.kind === 'approval').length}건 · 실제 기록과 분리`
    : '연출할 인계·승인 기록이 없습니다. 기록이 없으면 이동을 만들지 않습니다.';
  scene.show({ floorId: floor.id, characters: rows, statuses, missions: staged });
  renderFloorInfo(floor, rows, statuses);
  renderTowerDetail(statuses);
  const data=live();
  appendRecords($('runtimeLog'),data?[
    ...(data.agents||[]).filter(a=>a.current).map(a=>({kind:'현재 업무',raw:{agent:a.id,...a.current}})),
    ...(data.errors||[]).map(raw=>({kind:'오류',raw})),
    ...(data.handoffs||[]).map(raw=>({kind:'인계',raw})),
    ...(data.approvals?.rows||[]).map(raw=>({kind:'승인',raw}))
  ].slice(0,40):[]);
}

/* ---------- staff ---------- */

function avatarMarkup(character) { return `<span class="staff-portrait">${spriteMarkup(character.id)}</span>`; }

function staffMarkup(character) {
  const status = agentStatus(character, state.office);
  return `
    <button type="button" class="staff-card" data-agent="${escapeHtml(character.id)}" data-tone="${status.tone}">
      ${avatarMarkup(character)}
      <span class="staff-body">
        <span class="staff-name">${escapeHtml(character.name)}</span>
        <span class="staff-role">${escapeHtml(character.floorId)} · ${escapeHtml(character.rank)} · ${escapeHtml(character.role)}</span>
        <span class="staff-meta">${escapeHtml(character.personality)} · ${escapeHtml(character.seatLabel)}</span>
      </span>
      <span class="staff-state" data-tone="${status.tone}">${escapeHtml(status.label)}</span>
    </button>`;
}

function renderStaff() {
  const rows = matchingPeople(characters(), $('staffSearch')?.value || '', $('staffTeam')?.value || '');
  $('staffCount').textContent = `${rows.length}명`;
  if (!rows.length) {
    $('staffGrid').innerHTML = '';
    $('staffNote').textContent = state.office
      ? '검색 조건에 맞는 직원이 없습니다.'
      : '직원 명단을 불러오지 못했습니다. 서버 연결을 확인하세요.';
    return;
  }
  $('staffGrid').innerHTML = rows.map(staffMarkup).join('');
  for (const sprite of $('staffGrid').querySelectorAll('[data-sprite-id]')) paintSprite(sprite,sprite.dataset.spriteId);
  const label = CONNECTION_LABELS[connection.kind] || '연결 확인 필요';
  $('staffNote').textContent = connection.kind === 'online'
    ? '37명 고정 프로필 · 이름과 외형은 표시용 · 순서와 스킨은 다시 열어도 같습니다.'
    : `37명 고정 프로필 · 실제 업무 상태 미확인 (${label})`;
}

/* ---------- activity ---------- */

function activityTaskMarkup(task) {
  const team = teamById(task.team);
  return `
    <div class="activity-row" data-tone="${statusTone(task.status)}">
      <span class="activity-title">${escapeHtml(task.title)}</span>
      <span class="activity-meta">${escapeHtml(team ? team.name : task.team)} · ${escapeHtml(task.status)} · ${escapeHtml(formatTime(task.updated_at))}</span>
    </div>`;
}

function renderActivity() {
  const tasks = sortTasks(state.tasks).slice(0, 10);
  $('activityTasks').innerHTML = tasks.length
    ? tasks.map(activityTaskMarkup).join('')
    : '<p class="empty-note">수동 업무 보드에 저장된 기록이 없습니다.</p>';
  const office = state.office;
  const data = office && office.available === true ? office.live : null;
  if (!data) {
    $('activityLive').innerHTML = `<p class="empty-note">NEXUS 실행 기록이 없거나 연결되지 않았습니다. ${escapeHtml(office && office.error ? office.error : '')}</p>`;
    $('activityNote').textContent = '기록이 없는 항목은 추정하지 않고 미확인으로 표시합니다.';
    return;
  }
  const rows = [];
  for (const agent of (data.agents || []).filter((row) => row.state === 'running' || row.state === 'working').slice(0, 6)) {
    rows.push(`<div class="activity-row" data-tone="work">
      <span class="activity-title">${escapeHtml(agent.id)} 실행 중</span>
      <span class="activity-meta">${escapeHtml(agent.current && agent.current.task ? agent.current.task : '업무 ID 없음')} · ${escapeHtml(agent.model_actual || '모델 미확인')}</span>
    </div>`);
  }
  for (const error of (data.errors || []).slice(0, 6)) {
    rows.push(`<div class="activity-row" data-tone="blocked">
      <span class="activity-title">${escapeHtml(error.kind)}</span>
      <span class="activity-meta">${escapeHtml(error.task || '업무 미확인')} · ${escapeHtml(error.reason || '사유 미확인')}</span>
    </div>`);
  }
  for (const handoff of (data.handoffs || []).slice(0, 6)) {
    rows.push(`<div class="activity-row" data-tone="review">
      <span class="activity-title">팀 인계 ${escapeHtml(handoff.from_team)} → ${escapeHtml(handoff.to_team)}</span>
      <span class="activity-meta">${escapeHtml(handoff.status)} · ${escapeHtml(handoff.purpose || '목적 미확인')} · ${escapeHtml(handoff.task_id || '')}</span>
    </div>`);
  }
  $('activityLive').innerHTML = rows.length ? rows.join('')
    : '<p class="empty-note">저장된 실행·오류·인계 기록이 없습니다.</p>';
  $('activityNote').textContent = `${(data.agents || []).length}명 프로필 · 실행 기록 ${(data.agents || []).filter((row) => row.state === 'running' || row.state === 'working').length}건 · 오류 ${(data.errors || []).length}건 · 인계 ${(data.handoffs || []).length}건 · 승인 대기 ${(data.approvals && data.approvals.pending) || 0}건`;
}

/* ---------- board and detail ---------- */

function emptyMarkup() {
  if (!state.tasks.length) {
    return `
      <div class="empty">
        <div class="empty-desk" aria-hidden="true"><span></span><span></span><span></span></div>
        <h3>아직 등록된 업무가 없습니다</h3>
        <p>위 등록 폼에 첫 업무를 적으면 이 보드와 픽셀 사옥의 층 상태가 함께 채워집니다.</p>
        <button type="button" class="pixel-button pixel-button-ghost" data-act="sample">예시 문구 채우기</button>
      </div>`;
  }
  return `
    <div class="empty empty-small">
      <h3>이 필터에 맞는 업무가 없습니다</h3>
      <p>필터를 바꾸면 다른 업무가 보입니다.</p>
      <button type="button" class="pixel-button pixel-button-ghost" data-act="reset">필터 초기화</button>
    </div>`;
}

function taskMarkup(task) {
  const team = teamById(task.team);
  const tone = statusTone(task.status);
  return `
    <article class="task" data-id="${task.id}" data-tone="${tone}" tabindex="0" aria-label="${escapeHtml(task.title)}">
      <span class="task-priority" data-tone="${priorityTone(task.priority)}">${escapeHtml(task.priority)}</span>
      <div class="task-body">
        <h3 class="task-title">${escapeHtml(task.title)}</h3>
        <p class="task-meta">
          <span class="task-team">${escapeHtml(team ? team.name : task.team)}</span>
          <span class="task-status" data-tone="${tone}">${escapeHtml(task.status)}</span>
          <span class="task-time">${escapeHtml(formatTime(task.updated_at))}</span>
        </p>
        ${task.detail ? `<p class="task-detail">${escapeHtml(task.detail)}</p>` : ''}
      </div>
      <div class="task-actions">
        <button type="button" class="mini-button" data-act="done">완료</button>
        <button type="button" class="mini-button" data-act="edit">수정</button>
        <button type="button" class="mini-button mini-button-danger" data-act="delete">삭제</button>
      </div>
    </article>`;
}

function renderBoard() {
  const visible = sortTasks(filterTasks(state.tasks, state.filter));
  $('boardCount').textContent = `${visible.length} / ${state.tasks.length}건`;
  $('taskList').innerHTML = visible.length ? visible.map(taskMarkup).join('') : emptyMarkup();
  for (const button of $('filterRow').querySelectorAll('button[data-filter]')) {
    button.setAttribute('aria-pressed', String(button.dataset.filter === state.filter.status));
  }
}

function renderDetail() {
  const task = selectedTask();
  $('detailPanel').hidden = !task;
  if (!task) return;
  const team = teamById(task.team);
  $('detailTitle').textContent = task.title;
  $('detailMeta').textContent =
    `${team ? team.name : task.team} · 등록 ${formatTime(task.created_at)} · 수정 ${formatTime(task.updated_at)}`;
  $('detailText').textContent = task.detail || '설명이 없습니다.';
  $('detailStatus').value = task.status;
  $('detailPriority').value = task.priority;
}

function setConnection(kind, error) {
  connection.kind = kind;
  connection.error = error || null;
  renderConnection();
}

function connectionError(tasksResult, officeResult) {
  if (tasksResult.status === 'rejected') return tasksResult.reason.message;
  if (officeResult.status === 'rejected') return officeResult.reason.message;
  if (officeResult.status === 'fulfilled') return (officeResult.value && officeResult.value.error) || null;
  return null;
}

function applyConnection(tasksResult, officeResult) {
  window.clearTimeout(connection.timer);
  const kind = navigator.onLine === false ? 'offline-mode' : connectionKind({
    tasksOk: tasksResult.status === 'fulfilled',
    tasksNetwork: tasksResult.status === 'rejected'
      && Boolean(tasksResult.reason && tasksResult.reason.kind === 'network'),
    officeOk: officeResult.status === 'fulfilled',
    officeStatus: officeResult.status === 'rejected' && officeResult.reason
      ? (officeResult.reason.status || 0) : 200,
    officeCode: officeResult.status === 'fulfilled' && officeResult.value
      ? (officeResult.value.code || null) : null
  });
  if (kind === 'online') {
    connection.retries = 0;
    connection.lastOk = Date.now();
  }
  setConnection(kind, connectionError(tasksResult, officeResult));
  if (kind !== 'online') scheduleReconnect(connection.error);
}

function scheduleReconnect(message) {
  window.clearTimeout(connection.timer);
  if (connection.retries >= CONNECTION_LIMIT) return;
  if (document.visibilityState !== 'visible' || navigator.onLine === false) return;
  const delay = Math.min(30000, 2000 * (2 ** connection.retries));
  connection.retries += 1;
  // The failure label stays on screen while the timer waits; only the
  // attempt itself shows "재연결 중". Retries stop after the limit.
  connection.timer = window.setTimeout(() => {
    setConnection('reconnecting', message);
    refreshOffice();
  }, delay);
  renderConnection();
}

async function reconnectNow() {
  window.clearTimeout(connection.timer);
  connection.retries = 0;
  setConnection('connecting', null);
  await load();
}

function renderConnection() {
  document.body.dataset.connection=connection.kind;
  const label = CONNECTION_LABELS[connection.kind] || '연결 확인 필요';
  const tone = CONNECTION_TONES[connection.kind] || 'idle';
  const detail = [
    connection.lastOk ? `마지막 정상 연결 ${formatTime(connection.lastOk / 1000)}` : '정상 연결 기록 없음',
    `표시용 고정 프로필 ${characters().length}명 · 7개 층`,
    connection.error ? `원인 ${connection.error}` : '',
    connection.kind !== 'online' && connection.retries ? `자동 재연결 ${connection.retries}/${CONNECTION_LIMIT}` : ''
  ].filter(Boolean).join(' · ');
  const chip = $('connectionChip');
  chip.textContent = connection.kind === 'online' ? '정상 연결 · NEXUS 기록' : label;
  chip.dataset.tone = tone;
  chip.title = detail;
  const note = $('connectionNote');
  if (note) note.textContent = detail;
  const tower = $('towerLive');
  if (state.office && state.office.available === true) {
    const summary = state.office.live && state.office.live.summary ? state.office.live.summary : {};
    tower.textContent = `NEXUS 기록 연결 · 실행 ${summary.running_tasks ?? '미확인'} · 차단 ${summary.blocked_steps ?? '미확인'}`;
    tower.dataset.tone = 'work';
  } else {
    tower.textContent = `${label} · NEXUS 업무 상태 미확인`;
    tower.dataset.tone = tone;
    if (connection.error) tower.title = connection.error;
  }
}

function renderAll() {
  renderSummary();
  renderOps();
  renderStatus();
  renderOffice();
  renderRecent();
  renderFloorSummary();
  renderTower();
  renderStaff();
  renderActivity();
  renderBoard();
  renderDetail();
  renderConnection();
}

/* ---------- form ---------- */

function formDraft() {
  return {
    title: $('titleInput').value,
    detail: $('detailInput').value,
    team: $('teamSelect').value,
    status: $('statusSelect').value,
    priority: $('prioritySelect').value
  };
}

function setFormMode(task) {
  state.editing = task ? task.id : null;
  state.submitKey = newSubmitKey();
  $('formTitle').textContent = task ? '업무 수정' : '새 업무 등록';
  $('formSubmit').textContent = task ? '수정 저장' : '업무 등록';
  $('formCancel').hidden = !task;
  $('titleInput').value = task ? task.title : '';
  $('detailInput').value = task ? task.detail : '';
  $('teamSelect').value = task ? task.team : 'head';
  $('statusSelect').value = task ? task.status : '대기';
  $('prioritySelect').value = task ? task.priority : '보통';
  $('formError').hidden = true;
  $('formError').textContent = '';
}

function showFormError(errors) {
  const message = Object.values(errors || {}).join(' · ') || '입력 내용을 확인하세요';
  const node = $('formError');
  node.textContent = message;
  node.hidden = false;
}

async function load() {
  const [tasksResult, officeResult] = await Promise.allSettled([
    api('/api/tasks'), api('/api/office')
  ]);
  if (tasksResult.status === 'fulfilled') {
    const data = tasksResult.value;
    state.tasks = Array.isArray(data.tasks) ? data.tasks : [];
    state.summary = data.summary || summarize(state.tasks);
    state.counts = data.counts || summarize(state.tasks).counts;
    state.rooms = Array.isArray(data.teams) && data.teams.length ? data.teams : teamBoard(state.tasks);
  } else {
    state.tasks = [];
    state.summary = summarize([]);
    state.counts = summarize([]).counts;
    state.rooms = teamBoard([]);
    showFormError({ server: tasksResult.reason.message });
  }
  if (officeResult.status === 'fulfilled') {
    state.office = officeResult.value;
    state.officeError = null;
  } else {
    state.office = null;
    state.officeError = officeResult.reason.message;
  }
  applyConnection(tasksResult, officeResult);
  if (state.character && !selectedCharacter()) state.character = null;
  renderAll();
}

async function refreshOffice() {
  if (officeLoading) return;
  officeLoading = true;
  try {
    const office = await api('/api/office');
    state.office = office;
    state.officeError = null;
    const verdict = connectionKind({
      tasksOk: true, officeOk: true,
      officeCode: office && office.code ? office.code : null
    });
    if (verdict === 'online') {
      connection.retries = 0;
      connection.lastOk = Date.now();
      window.clearTimeout(connection.timer);
      setConnection('online', null);
    } else {
      setConnection(verdict, office && office.error ? office.error : null);
    }
  } catch (error) {
    state.officeError = error.message;
    // Keep the last snapshot and label it old; never blank the 37-person
    // roster and never present a cached read as fresh.
    setConnection(state.office ? 'stale'
      : (error.kind === 'network' ? 'offline' : 'api-error'), error.message);
    scheduleReconnect(error.message);
  } finally {
    officeLoading = false;
  }
  if (state.character && !selectedCharacter()) state.character = null;
  renderConnection();
  renderSummary();
  renderOps();
  renderFloorSummary();
  renderStaff();
  renderActivity();
  if (state.view === 'tower') renderTower();
}

async function mutate(path, method, body, message, headers) {
  try {
    await api(path, {
      method,
      body: body === undefined ? undefined : JSON.stringify(body),
      headers
    });
    await load();
    toast(message);
    return true;
  } catch (error) {
    showFormError({ server: error.message });
    toast(error.message);
    return false;
  }
}

async function submitForm(event) {
  event.preventDefault();
  const checked = validateDraft(formDraft());
  if (!checked.ok) return showFormError(checked.errors);
  const editing = state.editing;
  const path = editing ? `/api/tasks/${editing}` : '/api/tasks';
  const done = await mutate(path, editing ? 'PUT' : 'POST', checked.value,
    editing ? '업무를 수정했습니다' : '업무를 등록했습니다',
    editing ? undefined : { 'Idempotency-Key': state.submitKey });
  if (!done) return;
  setFormMode(null);
  state.selected = null;
}

function selectTask(id) {
  state.selected = id;
  renderDetail();
}

async function actOnTask(action, id) {
  const task = state.tasks.find((row) => String(row.id) === String(id));
  if (!task) return;
  if (action === 'delete') {
    if (!window.confirm(`“${task.title}” 업무를 삭제할까요?`)) return;
    if (await mutate(`/api/tasks/${task.id}`, 'DELETE', undefined, '업무를 삭제했습니다')) {
      if (String(state.selected) === String(task.id)) state.selected = null;
      renderDetail();
    }
    return;
  }
  if (action === 'done') {
    await mutate(`/api/tasks/${task.id}`, 'PATCH', { status: '완료' }, '완료로 표시했습니다');
    return;
  }
  if (action === 'edit') {
    setFormMode(task);
    showView('board');
    $('taskForm').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
    $('titleInput').focus();
  }
}

/* ---------- views ---------- */

function showView(view) {
  state.view = view;
  document.body.dataset.view=view;
  for (const section of document.querySelectorAll('[data-view-panel]')) {
    section.hidden = section.dataset.viewPanel !== view;
  }
  for (const button of $('mainNav').querySelectorAll('button[data-view]')) {
    if (button.dataset.view === view) button.setAttribute('aria-current', 'page');
    else button.removeAttribute('aria-current');
  }
  if (scene) scene.setVisible(view === 'tower');
  if (view === 'tower') renderTower();
  if (view === 'board') renderBoard();
  if (view === 'staff') renderStaff();
  if (view === 'activity') renderActivity();
}

function openCharacter(id) {
  const character = characters().find((row) => row.id === id);
  if (!character) return;
  state.character = id;
  state.floor = character.floorId;
  showView('tower');
  renderTower();
  if (scene) scene.select(id);
}

function updateStageNote() {
  const note = $('stagedNote');
  note.textContent = state.staged
    ? '걷기·대화·휴게는 화면 연출입니다. 실제 업무 상태는 NEXUS 실행 기록에서만 읽고, 기록이 없으면 미확인으로 표시합니다.'
    : '일상 연출을 껐습니다. 캐릭터는 책상에 머물고, 실제 업무 상태만 표시합니다.';
}

function buildFloorChips() {
  const host = $('floorChips');
  host.textContent = '';
  for (const floor of FLOORS.slice().sort((left, right) => right.level - left.level)) {
    const button = document.createElement('button');
    const theme = teamTheme(floor.teamId);
    button.type = 'button';
    button.className = 'floor-chip';
    button.dataset.floor = floor.id;
    button.dataset.team = floor.teamId;
    button.setAttribute('aria-pressed', 'false');
    button.setAttribute('aria-label', `${floor.level}층 ${floor.name} · ${theme.motto}`);
    button.innerHTML=`<img src="./pixel-world/icon-${floor.id}.png" alt=""><span><b>${floor.short}</b><br>${escapeHtml(theme.tab)}</span>`;
    button.addEventListener('click', () => {
      state.floor = floor.id;
      state.character = null;
      renderTower();
      if (scene) scene.select(null);
    });
    host.appendChild(button);
  }
}

function bind() {
  mountGameLayout();
  const companion=createCompanion($('assistantWidget'),()=>({running:state.office?.available===true?Number(state.office.live?.summary?.running_tasks)||0:0}));
  window.addEventListener('pagehide',()=>companion.destroy(),{once:true});
  $('mascotToggle').addEventListener('change',event=>scene?.setMascots(event.target.checked));
  const encyclopedia=createEncyclopedia({people:characters,details:person=>detailRows(person,state.office),onLocate:openCharacter});
  fillSelect($('staffTeam'), [['','전체 팀'],...FLOORS.map(f=>[f.teamId,f.name])]);
  $('staffSearch').addEventListener('input',renderStaff);
  $('staffTeam').addEventListener('change',renderStaff);
  $('mapSearch').addEventListener('input',()=>{
    const rows=matchingPeople(characters(),$('mapSearch').value,'');
    $('mapResults').replaceChildren();
    if(!$('mapSearch').value.trim())return;
    for(const p of rows){const b=document.createElement('button');b.type='button';b.textContent=`${p.name} · ${p.floorId} · ${p.role}`;b.addEventListener('click',()=>{openCharacter(p.id);$('mapResults').replaceChildren();});$('mapResults').append(b);}
  });
  $('mapControls').addEventListener('click',async event=>{
    const action=event.target.closest('[data-camera]')?.dataset.camera;if(!action)return;
    if(action==='fullscreen'){
      try {if(document.fullscreenElement)await document.exitFullscreen();else await document.documentElement.requestFullscreen();} catch { toast('이 브라우저에서는 전체 화면을 사용할 수 없습니다.'); }
    } else if(scene) {scene.setCamera(action);if(action==='follow')event.target.setAttribute('aria-pressed',String(event.target.getAttribute('aria-pressed')!=='true'));}
  });
  fillSelect($('teamSelect'), TEAMS.map((team) => [team.id, team.name]));
  fillSelect($('statusSelect'), STATUSES.map((status) => [status, status]));
  fillSelect($('prioritySelect'), PRIORITIES.map((priority) => [priority, priority]));
  fillSelect($('detailStatus'), STATUSES.map((status) => [status, status]));
  fillSelect($('detailPriority'), PRIORITIES.map((priority) => [priority, priority]));
  setFormMode(null);
  buildFloorChips();

  const talk = document.createElement('dialog');
  talk.id = 'employeeTalk';
  talk.setAttribute('aria-labelledby','talkName');
  talk.innerHTML = '<div class="panel-head"><strong id="talkName"></strong><button type="button" aria-label="대화 닫기">×</button></div>' +
    '<div role="log" aria-live="polite"></div><div class="topics"><button>지금 뭐 해요?</button><button>검수 결과는?</button><button>인계 기록은?</button></div>' +
    '<form><input aria-label="직원에게 질문" maxlength="160" placeholder="간단한 질문을 입력하세요" required><button>보내기</button></form>';
  $('towerScene').closest('.tower-shell').append(talk);
  const log = talk.querySelector('[role=log]'), input = talk.querySelector('input');
  function say(who, text) {
    const line = document.createElement('p');
    line.textContent = who + ' · ' + text;
    log.append(line);
    if (log.childElementCount > 12) log.firstChild.remove();
    log.scrollTop = log.scrollHeight;
  }
  talk.querySelector('.panel-head button').onclick = () => talk.close();
  talk.querySelector('.topics').onclick = e => {
    if (e.target.tagName !== 'BUTTON') return;
    input.value = e.target.textContent;
    talk.querySelector('form').requestSubmit();
  };
  talk.querySelector('form').onsubmit = e => {
    e.preventDefault();
    const person = selectedCharacter(), question = input.value.trim();
    if (!question || person?.id !== talk.dataset.person) return;
    const reply = replyTo(person, connection.kind === 'online' ? state.office : null, question);
    say('나',question);
    say(person.name,reply);
    scene.reply(person.id,reply);
    input.value = '';
    input.focus();
  };
  scene = createTowerScene($('towerScene'), {
    onSelect: (id) => {
      state.character = id;
      renderTowerDetail();
    },
    onAction:(id,action)=>{
      if(action==='handoff') $('employeeHandoffs').scrollIntoView({block:'nearest'});
      if(action!=='talk') return;
      const person=characterById(id);
      talk.dataset.person=id;
      $('talkName').textContent=person.name+' · '+person.role;
      log.replaceChildren();
      say(person.name,'무엇이 궁금하세요? 업무나 제 역할을 물어보세요.');
      input.value='';
      talk.showModal();
      input.focus();
    }
  });
  $('towerAgentPanel').addEventListener('click',event=>{const command=event.target.closest('[data-command]')?.dataset.command;if(command&&state.character)scene.command(state.character,command);});
  scene.setStaged(state.staged);
  scene.setLowSpec(state.lowSpec);
  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  scene.setReducedMotion(reduced.matches);
  if (typeof reduced.addEventListener === 'function') {
    reduced.addEventListener('change', (event) => scene.setReducedMotion(event.matches));
  }
  updateStageNote();

  $('taskForm').addEventListener('submit', submitForm);
  $('formCancel').addEventListener('click', () => setFormMode(null));
  $('refreshButton').addEventListener('click', load);
  $('reconnectButton').addEventListener('click', reconnectNow);
  window.addEventListener('offline', () => setConnection('offline-mode', '네트워크 연결이 끊겼습니다'));
  window.addEventListener('online', () => {
    if (connection.kind !== 'online') reconnectNow();
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && connection.kind !== 'online') refreshOffice();
  });

  $('mainNav').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-view]');
    if (button) {showView(button.dataset.view);document.querySelector('.header-menu').open=false;}
  });

  $('pauseButton').addEventListener('click', () => {
    state.paused = !state.paused;
    const button = $('pauseButton');
    button.textContent = state.paused ? '다시 재생' : '일시 정지';
    button.setAttribute('aria-pressed', String(state.paused));
    if (scene) scene.setPaused(state.paused);
  });

  $('stageToggle').addEventListener('change', (event) => {
    state.staged = event.target.checked;
    if (scene) scene.setStaged(state.staged);
    updateStageNote();
  });

  $('lowSpecToggle').addEventListener('change', (event) => {
    state.lowSpec = event.target.checked;
    if (scene) scene.setLowSpec(state.lowSpec);
  });

  $('towerAgentClose').addEventListener('click', () => {
    state.character = null;
    $('towerAgentPanel').hidden = true;
    if (scene) scene.select(null);
  });

  $('towerBoardLink').addEventListener('click', () => {
    const character = selectedCharacter();
    const team = character ? boardTeamOf(character) : null;
    if (!team) {
      toast('이 팀은 수동 업무 보드에 없습니다');
      return;
    }
    state.filter.team = team;
    showView('board');
    renderBoard();
    renderOffice();
  });

  $('officeGrid').addEventListener('click', (event) => {
    const room = event.target.closest('.room');
    if (!room) return;
    state.filter.team = state.filter.team === room.dataset.team ? 'all' : room.dataset.team;
    showView('board');
    renderOffice();
    renderBoard();
  });

  $('floorSummary').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-floor]');
    if (!button) return;
    state.floor = button.dataset.floor;
    state.character = null;
    showView('tower');
  });

  $('floorInfo').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-agent]');
    if (button) openCharacter(button.dataset.agent);
  });

  $('staffGrid').addEventListener('click', (event) => {
    const card = event.target.closest('button[data-agent]');
    if (card) encyclopedia.open(card.dataset.agent);
  });

  $('overviewRecent').addEventListener('click', (event) => {
    const row = event.target.closest('button[data-id]');
    if (!row) return;
    state.filter = { team: 'all', status: 'all' };
    state.selected = row.dataset.id;
    showView('board');
    renderBoard();
    renderDetail();
    $('detailPanel').scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  });

  $('filterRow').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-filter]');
    if (!button) return;
    state.filter.status = button.dataset.filter;
    renderBoard();
  });
  $('filterClear').addEventListener('click', () => {
    state.filter = { team: 'all', status: 'all' };
    renderOffice();
    renderBoard();
  });

  $('taskList').addEventListener('click', (event) => {
    const action = event.target.closest('button[data-act]');
    if (action && action.dataset.act === 'sample') {
      $('titleInput').value = '블로그 12월 1주 초안 검수';
      $('detailInput').value = '제목·소제목·출처 링크가 모두 있는지 확인한다.';
      $('teamSelect').value = 'blog';
      $('titleInput').focus();
      return;
    }
    if (action && action.dataset.act === 'reset') {
      state.filter = { team: 'all', status: 'all' };
      renderOffice();
      renderBoard();
      return;
    }
    const card = event.target.closest('.task');
    if (!card) return;
    if (action) {
      actOnTask(action.dataset.act, card.dataset.id);
      return;
    }
    selectTask(card.dataset.id);
  });
  $('taskList').addEventListener('keydown', (event) => {
    const card = event.target.closest('.task');
    if (!card) return;
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      selectTask(card.dataset.id);
    }
  });

  $('detailClose').addEventListener('click', () => {
    state.selected = null;
    renderDetail();
  });
  $('detailSave').addEventListener('click', () => {
    const task = selectedTask();
    if (!task) return;
    const status = $('detailStatus').value;
    const priority = $('detailPriority').value;
    mutate(`/api/tasks/${task.id}`, 'PATCH', { status, priority }, '상태를 저장했습니다');
  });
  $('detailDone').addEventListener('click', () => {
    const task = selectedTask();
    if (task) mutate(`/api/tasks/${task.id}`, 'PATCH', { status: '완료' }, '완료로 표시했습니다');
  });
  $('detailDelete').addEventListener('click', () => {
    const task = selectedTask();
    if (task) actOnTask('delete', task.id);
  });

  const tick = () => {
    const now = new Date();
    const two = (number) => String(number).padStart(2, '0');
    $('clockChip').textContent = `${two(now.getMonth()+1)}.${two(now.getDate())} ${two(now.getHours())}:${two(now.getMinutes())}`;
  };
  tick();
  window.setInterval(tick, 30000);

  showView('tower');
  load();
  window.setInterval(() => {
    if (document.visibilityState === 'visible') refreshOffice();
  }, 20000);
}

if (typeof document !== 'undefined') bind();
