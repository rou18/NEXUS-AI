import { paintSprite } from './sprites.mjs';
import { personalityFor } from './personality.mjs';
import { agentStatus } from './tower.mjs';
import { formatTime } from './board.mjs';
import { employeeWork, stamp, stageCounts, stageLine, STAGE_ORDER } from './workspace.mjs';

export function employeeRecords(person, office) {
  if (office?.available !== true) return [];
  const live = office.live || {}, agent = live.agents?.find(a => a.id === person.id);
  if (!agent) return [];
  const rows = [], seen = new Set();
  const add = (raw, kind) => {
    if (!raw || typeof raw !== 'object') return;
    const key = JSON.stringify(raw);
    if (seen.has(key)) return;
    seen.add(key);
    rows.push({ kind, raw });
  };
  add(agent.current, '현재 업무');
  add(agent.last_activity, '최근 기록');
  for (const record of agent.recent_work || []) add(record, '담당 업무');
  for (const row of live.approvals?.rows || []) if (row.owner === person.id) add(row, '승인');
  const ids = new Set([agent.current?.task_id || agent.current?.task, agent.last_activity?.task].filter(Boolean));
  for (const task of live.tasks || []) {
    if (ids.has(task.id) && (task.qa || task.rework_of || task.revision)) add(task, '검수·재작업');
  }
  for (const row of live.errors || []) if (ids.has(row.task)) add(row, '오류');
  for (const row of live.handoffs || []) {
    if (row.from_agent === person.id || row.to_agent === person.id) add(row, '개인 인계');
  }
  return rows;
}

export function recordStatus(row) {
  if (row.raw.failed?.length) return `검사 실패 ${row.raw.failed.length}건`;
  if (row.kind === '검수·재작업') return row.raw.qa ? 'QA ' + row.raw.qa : '재작업';
  if (row.kind === '승인' && row.raw.awaiting_human === false && row.raw.status === '승인 대기') return '승인됨';
  const raw = String(row.raw.status || row.raw.state || row.raw.kind || '').toUpperCase();
  if (row.kind === '승인' && row.raw.status === '승인 대기') return '승인 대기';
  if (row.kind === '오류' || /FAIL|ERROR|BLOCKED/.test(raw)) return '실패·차단';
  if (/COMPLETE|DONE|DELIVERED|SUCCESS/.test(raw)) return '완료';
  if (/RUNNING|WORKING|START|PROGRESS/.test(raw)) return '진행';
  if (/REVIEW|APPROVAL|PENDING/.test(raw)) return '검토·대기';
  return '기록';
}

export function appendRecords(host, rows) {
  if (!host) return;
  host.replaceChildren();
  if (!rows.length) {
    const p = document.createElement('p');
    p.className = 'empty-note';
    p.textContent = '연결된 개인 업무 기록이 없습니다.';
    host.append(p);
    return;
  }
  for (const row of rows) {
    const entry = document.createElement('details'), summary = document.createElement('summary'),
      pre = document.createElement('pre');
    entry.className = 'work-record';
    const task = row.raw.task || row.raw.task_id;
    const title = row.raw.purpose || row.raw.title || row.raw.reason ||
      (task ? `${row.kind} · ${String(task).slice(0, 8)}` : row.kind);
    summary.textContent = `${recordStatus(row)} · ${title}${row.raw.at ? ' · ' + formatTime(row.raw.at) : ''}`;
    pre.textContent = JSON.stringify(row.raw, null, 2);
    entry.append(summary, pre);
    host.append(entry);
  }
}

function lines(host, items) {
  if (!host) return;
  host.replaceChildren();
  if (!items.length) {
    const p = document.createElement('p');
    p.className = 'empty-note';
    p.textContent = '기록이 없습니다.';
    host.append(p);
    return;
  }
  for (const text of items) {
    const p = document.createElement('p');
    p.className = 'employee-line';
    p.textContent = text;
    host.append(p);
  }
}

export function workFacts(person, office) {
  const work = employeeWork(person, office);
  const live = office?.available ? office.live : null;
  const latestId = work.agent?.recent_work?.[0]?.task || work.agent?.last_activity?.task;
  const last = live?.tasks?.find(t => t.id === latestId);
  const task = work.current || last;
  const facts = [];
  for (const record of work.agent?.recent_work || []) {
    if (record.checks) facts.push(`${record.title} · ${record.task.slice(0,8)} · 검사 ${record.checks}건 중 실패 ${record.failed.length}건`);
  }
  for (const row of new Set([task, last])) {
    if (!row || !(row.qa || row.revision || row.rework_of)) continue;
    const info = [row === work.current ? '현재 업무' : '최근 업무', row.id.slice(0, 8)];
    if (row.qa) info.push('QA ' + ({PASS:'통과', FAIL:'실패', BLOCKED:'차단'}[row.qa] || row.qa));
    if (row.revision || row.rework_of) info.push(row.revision ? `재작업 ${row.revision}차` : '재작업');
    facts.push(info.join(' · '));
  }
  const growth = live?.measured_growth?.find(row => row.agent === person.id);
  const lessons = live?.teams?.[person.teamId]?.verified_lessons;
  const experience = [];
  if (growth) experience.push(`개인 성장 기록 · ${growth.phase} · ${growth.status}`);
  if (lessons > 0) experience.push(`팀에서 검증한 경험 ${lessons}건`);
  return {work, facts, experience};
}

export function replyTo(person, office, question) {
  const q = question.toLowerCase().replace(/\s/g, '');
  const profile = personalityFor(person.id, person.personality);
  const {work, facts, experience} = workFacts(person, office);
  if (/누구|이름|소개|역할|직무/.test(q)) return `${person.team}에서 ${person.role}을 맡은 ${person.name}입니다.`;
  if (/자리|몇층|어디/.test(q)) return `제 자리는 ${person.floorLevel}층 ${person.seatLabel}이에요.`;
  if (/성격|취향/.test(q)) return `다들 저를 ${profile.secondary}라고 불러요.`;
  if (/^(안녕|반가|하이|hello|좋은아침)/.test(q)) return `반가워요! ${person.name}입니다. 궁금한 게 있으세요?`;
  if (/고마|수고|고생/.test(q)) return '고맙습니다! 잠깐 쉬어 가세요.';
  if (!office?.available) return '지금은 기록에 연결할 수 없어요. 제 역할이나 자리를 물어보세요.';
  if (/재작업|검수|qa/.test(q)) return facts.join(' / ') || '연결된 검수·재작업 기록이 없어요.';
  if (/성장|경험|배운/.test(q)) return experience.join(' / ') || '확인된 성장·경험 기록이 없어요.';
  if (/최근|마지막|지난/.test(q)) {
    const record = work.agent?.recent_work?.[0] || work.agent?.last_activity;
    return record ? [record.title || record.assignment,record.status,record.task].filter(Boolean).join(' · ') : '최근 기록이 없어요.';
  }
  if (/승인|결재/.test(q)) return work.approvals.length ? `승인 대기 ${work.approvals.length}건 · ${work.approvals[0].kind}` : '제가 기다리는 승인은 없어요.';
  if (/인계|전달/.test(q)) return work.handoffs.length ? `최근 인계 · ${work.handoffs[0].from} → ${work.handoffs[0].to} · ${work.handoffs[0].status}` : '제 이름으로 남은 인계가 없어요.';
  if (/차단|막혔|막힌|왜/.test(q)) return work.blocker ? `${work.blocker.reason} · ${work.blocker.action}` : '기록된 차단 사유가 없어요.';
  if (/업무|뭐해|뭐하|뭐하고|하는일|상태|진행|바빠/.test(q)) {
    const title = work.current?.title || '';
    return work.current ? [work.stage, work.agent.current.purpose, title.length > 52 ? title.slice(0,51)+'…' : title]
      .filter(Boolean).join(' · ') : work.line;
  }
  return '지금 하는 일, 승인, 인계, 검수, 경험이나 제 소개를 물어보세요.';
}

export function decorateEmployee(person, office) {
  const panel = document.getElementById('towerAgentPanel');
  if (!panel || !person) return;
  const profile = personalityFor(person.id, person.personality);
  const {work, facts, experience} = workFacts(person, office);
  const slots = document.getElementById('employeeInventory');
  if (slots.dataset.owner !== person.id) {
    slots.dataset.owner = person.id;
    slots.replaceChildren();
    const art = ['chest','plant','shelf','lantern','desk','board','rack'];
    for (let i=0; i<7; i++) {
      const slot = document.createElement('span');
      slot.className = 'inventory-slot';
      if (i<4) {
        const img = document.createElement('img');
        img.src = `./pixel-world/${art[(person.seatIndex+i)%art.length]}.png`;
        img.alt = ['소품 상자','책상 장식','업무 참고품','기념품'][i];
        slot.append(img);
      }
      slots.append(slot);
    }
  }
  const evidence = document.getElementById('employeeEvidence');
  evidence.hidden = !facts.length && !experience.length;
  lines(evidence, [...facts, ...experience]);
  const status = agentStatus(person, office);
  panel.dataset.team = person.teamId;
  const terrain = { T1: 'studio', T2: 'grass0', T3: 'planks', T4: 'lab', T5: 'lab', T6: 'rug', HQ: 'darkwood' }[person.teamId] || 'grass0';
  panel.style.setProperty('--employee-terrain', `url('./pixel-world/${terrain}.png')`);
  panel.style.setProperty('--employee-plant', "url('./pixel-world/plant.png')");
  paintSprite(document.getElementById('employeePortrait'), person.id);
  document.getElementById('employeeConnection').textContent = office?.available === true
    ? '● 상태 API 연결' : '○ 오프라인 · 고정 프로필';
  document.getElementById('employeeRole').textContent =
    `${person.team} · ${person.role} · ${person.seatLabel}`;
  document.getElementById('employeePersonality').textContent =
    `${profile.primary} · ${profile.secondary}\n${profile.speech} · 사교 ${profile.social} · 활동 ${profile.activity} · 인내 ${profile.patience} · 장난 ${profile.playfulness}`;
  document.getElementById('employeeGrip').textContent =
    `잡기 저항 ${Math.round(profile.resistance * 100)}% · 최대 ${(profile.maxHoldMs / 1000).toFixed(1)}초 · 화면 연출`;
  document.getElementById('employeeCurrent').textContent = work.current
    ? [work.current.title, work.agent.current.purpose || work.current.purpose, work.current.stage].filter(Boolean).join(' · ')
    : work.line;
  const stage = document.getElementById('employeeStage');
  if (stage) {
    const label = work.stage || '미확인';
    stage.textContent = `업무 구분: ${label}`;
    stage.dataset.tone = work.stage ? { '대기': 'plan', '진행': 'work', '검수': 'review', '차단': 'blocked', '완료': 'done' }[work.stage] : 'unknown';
  }
  const step = document.getElementById('employeeCurrentStep');
  if (step) {
    const own = work.agent?.current;
    step.textContent = own?.step
      ? `현재 단계: ${own.step}${own.purpose ? ' · ' + own.purpose : ''}`
      : '현재 단계: 없음';
  }
  const statusElement = document.getElementById('employeeStatus');
  if (statusElement) {
    statusElement.textContent = `작업 상태: ${status.label}`;
    statusElement.className = `employee-status ${status.tone}`;
  }
  // Approval requests belong to this exact owner, not to the team.
  lines(document.getElementById('employeeApprovals'), work.approvals.map((row) =>
    `승인 요청 · ${row.kind} · 업무 ${String(row.task).slice(0, 8)}`));
  // Blocked work must show both the stored reason and the next action.
  lines(document.getElementById('employeeBlocked'), work.blocker
    ? [`사유: ${work.blocker.reason}`, `필요한 조치: ${work.blocker.action}`]
    : ['차단 없음']);
  // Queue rank is real; the start hint is derived from dependencies, not an ETA.
  lines(document.getElementById('employeeQueue'), work.queue
    ? [`대기 순번 ${work.queue.position}번 · ${work.queue.step || '단계 미확인'} · ${work.queue.start_hint || '시작 조건 기록 없음'}`]
    : ['대기 중인 단계 없음']);
  // Only real per-person handoff records; a team-level record is not a person.
  lines(document.getElementById('employeeHandoffs'), work.handoffs.map((row) =>
    `${row.from} → ${row.to} · ${row.status} · ${String(row.task).slice(0, 8)}`));
  // The leftover panel space summarizes the whole tower instead of staying blank.
  const counts = stageCounts(office);
  lines(document.getElementById('employeeSummary'), [
    stageLine(office),
    `대기 ${counts['대기']} · 진행 ${counts['진행']} · 검수 ${counts['검수']} · 차단 ${counts['차단']}`,
    '모든 수치는 저장된 업무·이벤트 기록에서 계산했습니다.'
  ]);
  appendRecords(document.getElementById('employeeHistory'), employeeRecords(person, office));
  void STAGE_ORDER;
  void stamp;
}

export function mountGameLayout() {
  const $ = id => document.getElementById(id), shell = document.querySelector('.tower-shell'),
    rail = document.querySelector('.elevator');
  const menu = document.createElement('details');
  menu.className = 'header-menu';
  const ml = document.createElement('summary');
  ml.textContent = '메뉴';
  menu.append(ml);
  $('mainNav').before(menu);
  menu.append($('mainNav'));
  document.querySelector('.brand h1').textContent = 'NEXUS Office';
  document.querySelector('.hud').append($('clockChip'));
  document.querySelector('.brand .mark').replaceChildren();
  const mark = document.createElement('img');
  mark.src = './pixel-world/icon-office.png';
  mark.alt = '';
  document.querySelector('.brand .mark').append(mark);
  document.querySelector('.hud').append($('assistantWidget'));
  document.querySelector('.elevator-label').textContent = '층 이동';
  rail.classList.add('floor-rail');
  shell.prepend(rail);
  const info = document.createElement('details');
  info.className = 'floor-info-popover';
  const label = document.createElement('summary');
  label.textContent = '층 정보';
  info.append(label, $('floorInfo').closest('section'));
  rail.append(info);
  document.querySelector('.tower-title').append(document.querySelector('.tower-controls'));
  document.querySelector('.tower-bar').remove();
  const help = document.createElement('details');
  help.className = 'display-help';
  const hs = document.createElement('summary');
  hs.textContent = '연출 안내';
  help.append(hs, $('stagedNote'));
  $('mapControls').append(help);
  const dock = document.createElement('details');
  dock.id = 'runtimeDock';
  dock.innerHTML = '<summary>실시간 활동 <span>실제 기록만 · 접기/펼치기</span></summary><div id="runtimeLog"></div>';
  document.querySelector('[data-view-panel="tower"]').append(dock);
  dock.append($('missionNote'));
  const panel = $('towerAgentPanel');
  // Keep the operational report accessible without pushing the selected
  // employee and their actions below every other team's blocker list.
  const ops = document.createElement('details');
  const opsTitle = document.createElement('summary');
  opsTitle.textContent = '운영 요약';
  ops.className = 'tower-operations';
  ops.append(opsTitle, $('opsPanelTower').closest('section'));
  panel.after(ops);
  const banner = document.createElement('div');
  banner.className = 'employee-banner';
  banner.setAttribute('aria-hidden', 'true');
  panel.prepend(banner);
  const hero = document.createElement('div');
  hero.className = 'employee-hero';
  hero.innerHTML = '<div class="portrait-crop"><span id="employeePortrait" class="png-sprite"></span></div><div><p id="employeeConnection"></p><p id="employeeRole"></p></div>';
  panel.querySelector('.panel-head').after(hero);
  const content = document.createElement('div');
  content.className = 'employee-content';
  content.innerHTML = [
    '<div id="employeeInventory" aria-label="장식용 소품 슬롯"></div>',
    '<p class="inventory-caption">개인 소품 · 장식용</p>',
    '<h3>성격과 특징</h3><p id="employeePersonality"></p><p id="employeeGrip"></p>',
    '<h3>지금 하는 일</h3><p id="employeeCurrent"></p>',
    '<p id="employeeStage" class="employee-stage"></p>',
    '<p id="employeeCurrentStep" class="employee-current-step"></p>',
    '<p id="employeeStatus" class="employee-status"></p>',
    '<div id="employeeEvidence" hidden></div>',
    '<h3>승인 요청</h3><div id="employeeApprovals"></div>',
    '<h3>차단 사유 · 필요한 조치</h3><div id="employeeBlocked"></div>',
    '<h3>대기 순번 · 시작 예상</h3><div id="employeeQueue"></div>',
    '<h3>부서 간 인계</h3><div id="employeeHandoffs"></div>',
    '<h3>업무 요약</h3><div id="employeeSummary"></div>',
    '<h3>최근 업무 이력</h3><div id="employeeHistory"></div>'
  ].join('');
  $('towerTeamMotto').after(content);
  const more = document.createElement('details');
  more.className = 'employee-more';
  const ms = document.createElement('summary');
  ms.textContent = '프로필 · 원본 상태 더 보기';
  more.append(ms, $('towerDetailList'));
  panel.append(more);
  const commands = document.createElement('div');
  commands.className = 'employee-commands';
  for (const [action, label] of [['move', '위치'], ['talk', '대화'], ['grab', '잡기'], ['handoff', '인계 기록']]) {
    const b = document.createElement('button');
    b.type = 'button';
    b.dataset.command = action;
    b.textContent = label;
    commands.append(b);
  }
  panel.append(commands);
}
