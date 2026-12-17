import { test } from 'node:test';
import assert from 'node:assert/strict';

import {
  DESK_SEATS, FLOORS, GRID, TEAM_THEME, agentStatus, approvalMissions,
  buildCharacters, chatChance,   conversationLine, detailRows, facingFor, floorPlan, handoffMissions,
  idleSpot, leadOfTeam, pathBetween, personalitySpec, teamIdForBoard, teamTheme
} from './tower.mjs';
import { CONNECTION_LABELS, CONNECTION_TONES, connectionKind } from './board.mjs';
import { OFFLINE_ROSTER } from './roster.mjs';

const TEAM_ROLES = {
  T1: ['시장·트렌드 조사', '대본 작성', '영상·음성 제작', '편집·썸네일', '채널 운영·분석'],
  T2: ['요구사항·설계', '백엔드·플러그인', '프론트·UI', '앱·통합', '빌드·유지보수'],
  T3: ['키워드 분석', '자료 조사', '원고 작성', '편집·SEO', '운영·분석'],
  T4: ['요구사항 역질문', '품질 평가', '결함 재현', '보안·정책', '인수 기준 검수'],
  T5: ['기능 실행', '통합·회귀', '모델·도구 평가', '자원·성능', '개선 실험'],
  T6: ['주식·ETF 분석', '코인·온체인 분석', '거시경제', '퀀트·백테스트', '리스크 관리']
};

function profiles() {
  const rows = [{
    id: 'HQ-0', team_id: 'HQ', team: '총괄 기획', kind: 'head',
    role: '총괄 기획', model_policy: 'local_planner'
  }];
  for (const [teamId, roles] of Object.entries(TEAM_ROLES)) {
    rows.push({
      id: `${teamId}-L`, team_id: teamId, team: teamId, kind: 'lead',
      role: `${teamId} 팀장`, model_policy: 'local_review'
    });
    roles.forEach((role, index) => {
      rows.push({
        id: `${teamId}-${index + 1}`, team_id: teamId, team: teamId,
        kind: 'member', role, model_policy: 'local_general'
      });
    });
  }
  return rows;
}

const officeWith = (agents) => ({
  schema: 1,
  available: true,
  profiles: profiles(),
  live: { agents, errors: [], handoffs: [], measured_growth: [], summary: {} }
});

test('seven floors hold the fixed one head and six teams', () => {
  assert.equal(FLOORS.length, 7);
  assert.deepEqual(FLOORS.map((floor) => floor.level), [7, 6, 5, 4, 3, 2, 1]);
  assert.equal(new Set(FLOORS.map((floor) => floor.id)).size, 7);
  assert.equal(new Set(FLOORS.map((floor) => floor.teamId)).size, 7);
  assert.equal(FLOORS.find((floor) => floor.id === 'F7').teamId, 'HQ');
  assert.ok(FLOORS.some((floor) => floor.teamId === 'T5'));
  assert.equal(GRID.cols, 28);
  assert.equal(GRID.rows, 15);
});

test('buildCharacters makes 37 stable, unique pixel employees', () => {
  const first = buildCharacters(profiles());
  const second = buildCharacters(profiles());
  assert.equal(first.length, 37);
  assert.equal(new Set(first.map((row) => row.id)).size, 37);
  assert.equal(new Set(first.map((row) => row.name)).size, 37);
  assert.equal(new Set(first.map((row) => `${row.skin.shirt}|${row.skin.hairColor}|${row.skin.style}`)).size, 37);
  assert.deepEqual(first.map((row) => [row.id, row.name, row.personality, row.seat]),
    second.map((row) => [row.id, row.name, row.personality, row.seat]));
  assert.equal(first.filter((row) => row.rank === '총괄').length, 1);
  assert.equal(first.filter((row) => row.rank === '팀장').length, 6);
  assert.equal(first.filter((row) => row.rank === '팀원').length, 30);
  assert.equal(first.filter((row) => row.teamId === 'T5').length, 6);
  assert.ok(first.every((row) => !/steve|alex/i.test(row.name)));
  assert.ok(first.every((row) => row.personality.length > 0));
  const hq = first.find((row) => row.teamId === 'HQ');
  assert.deepEqual(hq.seat, { x: 13, y: 5 });
  const dev = first.filter((row) => row.teamId === 'T2');
  assert.deepEqual(dev.map((row) => row.seat), DESK_SEATS);
  assert.equal(new Set(dev.map((row) => row.seatIndex)).size, 6);
});

test('agentStatus maps recorded states and never invents one', () => {
  const [character] = buildCharacters(profiles());
  assert.deepEqual(agentStatus(character, null),
    { label: '미확인', tone: 'unknown', known: false });
  const idle = officeWith([{ id: character.id, state: 'idle', last_activity: { at: 1 } }]);
  assert.deepEqual(agentStatus(character, idle), { label: '대기', tone: 'idle', known: true });
  const running = officeWith([{ id: character.id, state: 'running', last_activity: { at: 1 } }]);
  assert.deepEqual(agentStatus(character, running), { label: '작업중', tone: 'work', known: true });
  const blocked = officeWith([{ id: character.id, state: 'blocked', last_activity: { at: 1 } }]);
  assert.deepEqual(agentStatus(character, blocked), { label: '차단', tone: 'blocked', known: true });
  const unrecorded = officeWith([{ id: character.id, state: 'idle' }]);
  assert.deepEqual(agentStatus(character, unrecorded), { label: '미확인', tone: 'unknown', known: false });
  const odd = officeWith([{ id: character.id, state: 'teleporting', last_activity: { at: 1 } }]);
  assert.equal(agentStatus(character, odd).label, '미확인');
  assert.equal(agentStatus(character, odd).known, false);
  const missing = officeWith([]);
  assert.equal(agentStatus(character, missing).known, false);
  const waiting = officeWith([{
    id: character.id, state: 'idle',
    current: { task: 'task-3', status: 'BLOCKED', purpose: '승인 대기' }
  }]);
  assert.deepEqual(agentStatus(character, waiting),
    { label: '차단', tone: 'blocked', known: true });
});

test('detailRows separates live records from staged daily life', () => {
  const character = buildCharacters(profiles()).find((row) => row.id === 'T2-1');
  const offline = detailRows(character, { available: false, profiles: profiles(), live: null });
  const map = Object.fromEntries(offline.map(([label, value, known]) => [label, [value, known]]));
  assert.match(map['실제 업무 상태'][0], /^미확인/);
  assert.equal(map['실제 업무 상태'][1], false);
  assert.equal(map['현재 담당 업무'][0], '미확인');
  assert.equal(map['실제 사용 모델'][0], '미확인');
  assert.equal(map['일상 활동'][0], '연출 · 실제 업무 기록 아님');
  assert.equal(map['스킨'][1], true);
  assert.ok(offline.every(([, value]) => typeof value === 'string' && value.length > 0));
  assert.ok(!offline.some(([, value]) => /%|명성|경험치/.test(value)));

  const live = officeWith([{
    id: 'T2-1', state: 'running', model_actual: 'local_code',
    current: { task: 'task-9', step: 'step-2', purpose: '코드 작성' },
    last_activity: { at: 1764859200, task: 'task-9' }
  }]);
  live.live.errors = [{ task: 'task-9', kind: 't5_editor_rejected', reason: '빌드 실패' }];
  live.live.handoffs = [{ task_id: 'task-9', from_team: 'T2', to_team: 'T5', status: 'COMPLETED' }];
  live.live.measured_growth = [{ agent: 'T2-1', phase: '실행', status: 'APPROVED', at: 1764859100 }];
  const online = Object.fromEntries(
    detailRows(character, live).map(([label, value]) => [label, value])
  );
  assert.equal(online['실제 업무 상태'].split(' · ')[0], '작업중');
  assert.equal(online['현재 담당 업무'], 'task-9 · 코드 작성');
  assert.equal(online['실제 사용 모델'], 'local_code');
  assert.equal(online['최근 오류'], '빌드 실패');
  assert.match(online['검수 결과'], /^COMPLETED · T2 → T5$/);
  assert.match(online['성장 기록'], /^실행 · APPROVED$/);
});

test('each floor plan is walkable and its seats reach the shared rooms', () => {
  const characters = buildCharacters(profiles());
  for (const floor of FLOORS) {
    const plan = floorPlan(floor.id);
    assert.ok(plan, floor.id);
    assert.ok(plan.rooms.length >= 4);
    const solid = plan.props.filter((prop) => prop.solid);
    for (const prop of solid) {
      for (let x = prop.x; x < prop.x + prop.w; x += 1) {
        for (let y = prop.y; y < prop.y + prop.h; y += 1) {
          assert.ok(!plan.walkable.has(`${x},${y}`), `${floor.id} solid tile ${x},${y}`);
        }
      }
    }
    const seats = characters.filter((row) => row.floorId === floor.id).map((row) => row.seat);
    assert.ok(seats.length >= 1);
    for (const seat of seats) {
      for (const spot of ['coffee', 'rest', 'meeting', 'corridor']) {
        const path = pathBetween(plan, seat, plan.waypoints[spot]);
        assert.ok(path && path.length > 0, `${floor.id} ${spot} from ${seat.x},${seat.y}`);
      }
    }
  }
});

test('every floor has its own team room identity', () => {
  assert.equal(Object.keys(TEAM_THEME).length, 7);
  assert.equal(new Set(FLOORS.map((floor) => teamTheme(floor.teamId).accent)).size, 7);
  for (const floor of FLOORS) {
    const theme = teamTheme(floor.teamId);
    assert.equal(theme.name, floor.name);
    assert.ok(theme.motto.length > 0);
    assert.ok(theme.stamp.length > 0);
  }
  assert.equal(teamIdForBoard('blog'), 'T3');
  assert.equal(teamIdForBoard('head'), 'HQ');
  assert.equal(teamIdForBoard('missing'), null);
  assert.equal(teamTheme('T2').stamp, 'DEV');
});

test('handoff missions come only from real handoff records', () => {
  assert.deepEqual(handoffMissions(null), []);
  const office = officeWith([{ id: 'T2-L', state: 'idle', last_activity: { at: 1 } }]);
  office.live.handoffs = [
    { task_id: 'task-9', from_team: 'T2', to_team: 'T5', purpose: '실행 검증',
      status: 'COMPLETED', updated_at: 30, from_agent: 'T2-L', to_agent: 'T5-L' },
    { task_id: 'task-9', from_team: 'T2', to_team: 'T5', purpose: '실행 검증',
      status: 'COMPLETED', updated_at: 30, from_agent: 'T2-L', to_agent: 'T5-L' },
    { task_id: 'task-team', from_team: 'T2', to_team: 'T5', purpose: '팀 단위',
      status: 'COMPLETED', updated_at: 20, from_agent: null, to_agent: null },
    { task_id: 'task-x', from_team: 'T2', to_team: 'T2', purpose: '같은 팀',
      status: 'COMPLETED', updated_at: 10, from_agent: 'T2-L', to_agent: 'T2-1' },
    { task_id: 'task-y', from_team: 'T9', to_team: 'T5', purpose: '없는 팀',
      status: 'COMPLETED', updated_at: 5, from_agent: 'T9-1', to_agent: 'T5-1' },
    { task_id: 'task-half', from_team: 'T2', to_team: 'T5', purpose: '부분 ID',
      status: 'COMPLETED', updated_at: 4, from_agent: 'T2-L', to_agent: null }
  ];
  const missions = handoffMissions(office);
  assert.equal(missions.length, 2);
  assert.deepEqual(missions[0], {
    id: 'task-9:T2:T5:30', kind: 'handoff', scope: 'agent',
    fromTeam: 'T2', toTeam: 'T5', fromAgent: 'T2-L', toAgent: 'T5-L',
    task: 'task-9', purpose: '실행 검증', status: 'COMPLETED', updated: 30
  });
  assert.deepEqual(missions[1], {
    id: 'task-team:T2:T5:20', kind: 'handoff', scope: 'team',
    fromTeam: 'T2', toTeam: 'T5', fromAgent: null, toAgent: null,
    task: 'task-team', purpose: '팀 단위', status: 'COMPLETED', updated: 20
  });
  assert.deepEqual(handoffMissions({ available: false }), []);
});

test('approval missions come from real approval rows with an exact owner', () => {
  const characters = buildCharacters(profiles());
  const approvals = { rows: [
    { id: 'a1', task: 'task-1', owner: 'T3-1', kind: 'publish', expires: 200, status: '승인 대기' },
    { id: 'a2', task: 'task-2', owner: null, kind: 'publish', expires: 300, status: '승인 대기' },
    { id: 'a3', task: 'task-3', owner: 'HQ-0', kind: 'publish', expires: 400, status: '승인 대기' },
    { id: 'a4', task: 'task-4', owner: 'T3-2', kind: 'publish', expires: 500, status: '승인 완료' },
    { id: 'a5', task: 'task-5', owner: 'T2-1', kind: 'publish', expires: 600, status: '만료' }
  ] };
  const missions = approvalMissions(approvals, characters);
  assert.equal(missions.length, 1);
  assert.deepEqual(missions[0], {
    id: 'approval:a1:200', kind: 'approval', scope: 'agent', fromTeam: 'T3',
    toTeam: 'HQ', fromAgent: 'T3-1', toAgent: 'HQ-0', task: 'task-1',
    purpose: 'publish', status: 'PENDING', updated: 200
  });
  assert.deepEqual(approvalMissions(null, characters), []);
  assert.deepEqual(approvalMissions({ rows: [] }, null), []);
});

test('each floor has a different room division', () => {
  const signatures = FLOORS.map((floor) => {
    const plan = floorPlan(floor.id);
    return JSON.stringify(plan.rooms.map((room) => [room.kind, room.x, room.y, room.w, room.h]));
  });
  assert.equal(new Set(signatures).size, 7);
  const walls = FLOORS.filter((floor) => floor.teamId !== 'HQ')
    .map((floor) => floorPlan(floor.id).props.filter((prop) => prop.kind === 'wall')
      .map((prop) => prop.label).join('|'));
  assert.equal(new Set(walls).size, 6);
  for (const floor of FLOORS) {
    const plan = floorPlan(floor.id);
    for (const room of plan.rooms) {
      assert.ok(room.w > 0 && room.h > 0, `${floor.id} ${room.kind}`);
    }
    const waypoints = Object.values(plan.waypoints);
    for (const point of waypoints) {
      assert.ok(plan.walkable.has(`${point.x},${point.y}`),
        `${floor.id} waypoint ${point.x},${point.y}`);
    }
  }
});

test('walking supports front, back, left and right frames', () => {
  assert.equal(facingFor(1, 0), 'right');
  assert.equal(facingFor(-1, 0), 'left');
  assert.equal(facingFor(0, -1), 'back');
  assert.equal(facingFor(0, 1), 'front');
  assert.equal(facingFor(0, 0), 'front');
  assert.equal(facingFor(0.1, 0.4), 'front');
});

test('team leads are found without inventing a member', () => {
  const characters = buildCharacters(profiles());
  assert.equal(leadOfTeam(characters, 'T2').id, 'T2-L');
  assert.equal(leadOfTeam(characters, 'HQ').id, 'HQ-0');
  assert.equal(leadOfTeam(characters, 'T5').id, 'T5-L');
  assert.equal(leadOfTeam(characters, 'missing'), null);
  assert.equal(leadOfTeam(null, 'T2'), null);
});

test('personality drives idle spots, chatter and deterministic dialogue', () => {
  const characters = buildCharacters(profiles());
  const social = characters.find((row) => row.personality === '사교적');
  const quiet = characters.find((row) => row.personality === '내향적');
  assert.ok(social && quiet);
  assert.ok(chatChance(social) > chatChance(quiet));
  const spots = new Set();
  for (let step = 0; step < 12; step += 1) spots.add(idleSpot(quiet, step));
  assert.ok([...spots].every((spot) => personalitySpec('내향적').spots.includes(spot)));
  const first = conversationLine(social, quiet, 3);
  const second = conversationLine(social, quiet, 3);
  assert.deepEqual(first, second);
  assert.equal(first.staged, true);
  assert.ok(first.text.length > 0);
  assert.ok(!JSON.stringify(first).includes('완료율'));
});

test('offline roster keeps the fixed 37 profiles across 7 floors', () => {
  assert.equal(OFFLINE_ROSTER.length, 37);
  assert.equal(new Set(OFFLINE_ROSTER.map((row) => row.id)).size, 37);
  const built = buildCharacters(OFFLINE_ROSTER);
  assert.equal(built.length, 37);
  assert.equal(new Set(built.map((row) => row.floorId)).size, 7);
  assert.ok(built.every((row) => row.role.length > 0 && row.rank.length > 0));
  assert.ok(built.every((row) => row.skin && row.seat));
  assert.deepEqual(buildCharacters(OFFLINE_ROSTER), built);
  const names = new Set(built.map((row) => row.name));
  assert.ok(names.size <= 37 && names.size > 0);
});

test('connection states separate failures from an empty office', () => {
  const cases = [
    [{ tasksOk: true, officeOk: true, officeCode: 'ok' }, 'online'],
    [{ tasksOk: true, officeOk: true, officeCode: 'no-state-db' }, 'no-state'],
    [{ tasksOk: true, officeOk: true, officeCode: 'state-open-error' }, 'db-error'],
    [{ tasksOk: true, officeOk: true, officeCode: 'state-query-error' }, 'db-error'],
    [{ tasksOk: true, officeOk: false, officeStatus: 404 }, 'outdated'],
    [{ tasksOk: true, officeOk: false, officeStatus: 500 }, 'api-error'],
    [{ tasksOk: false, tasksNetwork: true }, 'offline'],
    [{ tasksOk: false, tasksNetwork: false }, 'api-error']
  ];
  for (const [input, expected] of cases) {
    assert.equal(connectionKind(input), expected, JSON.stringify(input));
  }
  for (const kind of Object.keys(CONNECTION_LABELS)) {
    assert.ok(CONNECTION_TONES[kind], kind);
    assert.ok(CONNECTION_LABELS[kind].length > 0, kind);
  }
});
