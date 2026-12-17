import { characterArt } from './sprites.mjs';
// NEXUS TOWER model: 7 floors, 37 deterministic pixel employees.
// No DOM, no fetch: shared by the browser UI and node:test.
import { formatTime } from './board.mjs';
import { pixelFloor, FLOOR_DESKS } from './pixel-world.mjs';

export const GRID = { cols: 28, rows: 15 };

export const FLOORS = [
  { id: 'F7', level: 7, teamId: 'HQ', boardTeam: 'head', name: '대표실 · 총괄실', purpose: '전사 조율', short: '7F' },
  { id: 'F6', level: 6, teamId: 'T6', boardTeam: 'invest', name: '투자팀', purpose: '시장 분석', short: '6F' },
  { id: 'F5', level: 5, teamId: 'T5', boardTeam: null, name: '내부 테스트팀', purpose: '실행 검증', short: '5F' },
  { id: 'F4', level: 4, teamId: 'T4', boardTeam: 'qa', name: 'QA팀', purpose: '독립 검수', short: '4F' },
  { id: 'F3', level: 3, teamId: 'T3', boardTeam: 'blog', name: '블로그팀', purpose: '글 · 리서치', short: '3F' },
  { id: 'F2', level: 2, teamId: 'T2', boardTeam: 'dev', name: '개발팀', purpose: '앱 · 자동화', short: '2F' },
  { id: 'F1', level: 1, teamId: 'T1', boardTeam: 'youtube', name: '유튜브팀', purpose: '영상 제작', short: '1F' }
];

export const FLOOR_BY_TEAM = Object.fromEntries(FLOORS.map((floor) => [floor.teamId, floor]));
export const FLOOR_BY_ID = Object.fromEntries(FLOORS.map((floor) => [floor.id, floor]));
export const BOARD_TO_TEAM = {
  head: 'HQ', invest: 'T6', qa: 'T4', blog: 'T3', dev: 'T2', youtube: 'T1'
};

// Each floor gets its own wall, accent, motto and desk trinkets. The colours
// are hand-picked for the team, not copied from any game texture.
export const TEAM_THEME = {
  HQ: { name: '대표실 · 총괄실', tab: '총괄', wall: '#2b2415', floor: '#211d12', accent: '#ffc857',
        motto: '전사 조율과 승인', stamp: 'HQ' },
  T6: { name: '투자팀', tab: '투자', wall: '#29301d', floor: '#1e2415', accent: '#ffc46b',
        motto: '지표를 읽고 위험을 나눈다', stamp: 'INVEST' },
  T5: { name: '내부 테스트팀', tab: '테스트', wall: '#25223a', floor: '#1b192b', accent: '#b79cff',
        motto: '작은 실행으로 크게 검증', stamp: 'TEST' },
  T4: { name: 'QA팀', tab: 'QA', wall: '#2a1e2b', floor: '#201722', accent: '#ff9bc7',
        motto: '다시 확인하고 인수한다', stamp: 'QA' },
  T3: { name: '블로그팀', tab: '블로그', wall: '#1d2d25', floor: '#15231c', accent: '#4fe0a3',
        motto: '읽히는 글을 함께 쓴다', stamp: 'BLOG' },
  T2: { name: '개발팀', tab: '개발', wall: '#1c2938', floor: '#14202d', accent: '#6cc6ff',
        motto: '작게 만들고 자주 고친다', stamp: 'DEV' },
  T1: { name: '유튜브팀', tab: '유튜브', wall: '#32221f', floor: '#271a18', accent: '#ff8a7a',
        motto: '장면으로 이야기한다', stamp: 'VIDEO' }
};

export function teamTheme(teamId) {
  return TEAM_THEME[teamId] || TEAM_THEME.T2;
}

export function teamIdForBoard(team) {
  return BOARD_TO_TEAM[team] || null;
}

export function facingFor(dx, dy) {
  if (Math.abs(dx) > Math.abs(dy) && dx !== 0) return dx < 0 ? 'left' : 'right';
  if (dy !== 0) return dy < 0 ? 'back' : 'front';
  return 'front';
}

export const DESK_POSITIONS = [
  { x: 2, y: 2 }, { x: 7, y: 2 }, { x: 12, y: 2 },
  { x: 2, y: 6 }, { x: 7, y: 6 }, { x: 12, y: 6 }
];

export const DESK_SEATS = [
  { x: 3, y: 4 }, { x: 8, y: 4 }, { x: 13, y: 4 },
  { x: 3, y: 8 }, { x: 8, y: 8 }, { x: 13, y: 8 }
];

export const HQ_SEAT = { x: 13, y: 5 };
// In front of the CEO desk, where an approval request waits.
export const APPROVAL_POINT = { x: 8, y: 5 };

const SURNAMES = ['김', '이', '박', '최', '정', '강', '조', '윤', '장', '임'];
const GIVEN = ['서준', '하린', '도윤', '지우'];

export const HAIR_STYLES = ['short', 'bob', 'pony', 'curl'];
const HAIR_STYLE_NAMES = ['짧은 머리', '단발', '포니테일', '곱슬머리'];
const SHIRT_COLORS = ['#6cc6ff', '#4fe0a3', '#ffc857', '#ff8a7a', '#b79cff', '#ffc46b', '#8fd6d0', '#ff9bc7'];
const SHIRT_NAMES = ['하늘', '민트', '노랑', '산호', '라벤더', '주황', '청록', '분홍'];
const HAIR_COLORS = ['#241a17', '#4a2f1c', '#a8802f', '#7a2f24', '#6b6f78', '#24395c', '#20402f', '#3b2a4d'];
const HAIR_COLOR_NAMES = ['검정', '갈색', '금발', '적갈색', '회색', '남색', '초록', '보라'];
const SKIN_COLORS = ['#ffd9b3', '#e8b98c', '#c98f63'];
const SKIN_NAMES = ['밝은 피부', '중간 피부', '어두운 피부'];
const ACCESSORIES = ['glasses', 'headset', 'none'];
const ACCESSORY_NAMES = ['안경', '헤드셋', '없음'];
const PANTS_COLORS = ['#26364a', '#33283f', '#3a2a1d', '#1f3130'];

const PERSONALITIES = {
  '활발함': { spots: ['chat', 'coffee', 'desk', 'corridor'], social: 85, focus: 40, speed: 2.6 },
  '내향적': { spots: ['desk', 'desk', 'plant', 'coffee'], social: 30, focus: 75, speed: 1.7 },
  '꼼꼼함': { spots: ['desk', 'desk', 'coffee', 'plant'], social: 45, focus: 90, speed: 1.8 },
  '창의적': { spots: ['plant', 'meeting', 'chat', 'coffee'], social: 70, focus: 55, speed: 2.2 },
  '분석적': { spots: ['desk', 'meeting', 'coffee', 'plant'], social: 40, focus: 85, speed: 1.9 },
  '낙천적': { spots: ['chat', 'coffee', 'corridor', 'plant'], social: 80, focus: 50, speed: 2.4 },
  '책임감': { spots: ['desk', 'desk', 'coffee', 'meeting'], social: 55, focus: 80, speed: 2.0 },
  '신중함': { spots: ['desk', 'plant', 'coffee', 'meeting'], social: 35, focus: 88, speed: 1.6 },
  '사교적': { spots: ['chat', 'chat', 'coffee', 'meeting', 'corridor'], social: 92, focus: 45, speed: 2.3 }
};

export const PERSONALITY_NAMES = Object.keys(PERSONALITIES);

const LINES = {
  '활발함': ['오늘 업무는 어때요?', '커피 한잔할까요?', '좋은 아이디어가 떠올랐어요!', '잠깐 쉬었다가 하죠.'],
  '내향적': ['오늘은 조용하네요.', '잠깐 쉬었다가 하죠.', '이번 결과물은 어디에 있나요?'],
  '꼼꼼함': ['검수 기준은 확인했나요?', '오늘도 수고하셨습니다.', '이번 주 결과물은 어디에 있나요?'],
  '창의적': ['좋은 아이디어가 떠올랐어요!', '회의실에서 이야기할까요?', '이번 주제는 어때요?'],
  '분석적': ['이번 지표는 확인했나요?', '오늘 업무는 어때요?', '잠깐 쉬었다가 하죠.'],
  '낙천적': ['오늘도 수고하셨습니다!', '커피 한잔할까요?', '점심은 드셨어요?'],
  '책임감': ['이번 결과물은 어디에 있나요?', '회의실에서 이야기할까요?', '오늘도 수고하셨습니다.'],
  '신중함': ['검수 기준은 확인했나요?', '이번 결과물은 어디에 있나요?', '잠깐 쉬었다가 하죠.'],
  '사교적': ['커피 한잔할까요?', '점심은 드셨어요?', '오늘 업무는 어때요?', '회의실에서 이야기할까요?']
};

const TEAM_ART = {
  HQ: [],
  T1: [
    { kind: 'camera', label: '촬영 카메라', x: 16, y: 2, w: 2, h: 2 },
    { kind: 'editing', label: '편집 장비', x: 16, y: 6, w: 2, h: 2 },
    { kind: 'mic', label: '녹음 부스', x: 15, y: 9, w: 2, h: 1 }
  ],
  T2: [
    { kind: 'rack', label: '서버 랙', x: 16, y: 2, w: 2, h: 2 },
    { kind: 'board', label: '코드 검토 보드', x: 16, y: 6, w: 2, h: 2 }
  ],
  T3: [
    { kind: 'shelf', label: '책장', x: 16, y: 2, w: 2, h: 2 },
    { kind: 'research', label: '자료 조사 책상', x: 16, y: 6, w: 2, h: 1 }
  ],
  T4: [
    { kind: 'testrig', label: '테스트 컴퓨터', x: 16, y: 2, w: 2, h: 2 },
    { kind: 'errorboard', label: '오류 현황 보드', x: 16, y: 6, w: 2, h: 2 }
  ],
  T5: [
    { kind: 'bench', label: '실험 장비', x: 16, y: 2, w: 2, h: 2 },
    { kind: 'perfmon', label: '성능 측정 모니터', x: 16, y: 6, w: 2, h: 1 }
  ],
  T6: [
    { kind: 'chart', label: '시장 차트 모니터', x: 16, y: 2, w: 2, h: 2 },
    { kind: 'analysis', label: '분석 책상', x: 16, y: 6, w: 2, h: 1 }
  ]
};

// Each floor has a different interior wall, so the six team offices are not the
// same room repainted. Desk seats stay fixed; only the surrounding studio,
// server room, library, lab, test bench or analysis wall changes.
const TEAM_PARTITION = {
  T1: { id: 'videoStudioWall', kind: 'wall', label: '촬영 스튜디오 벽', x: 15, y: 4, w: 1, h: 5 },
  T2: { id: 'serverRoomWall', kind: 'wall', label: '서버실 벽', x: 10, y: 1, w: 1, h: 4 },
  T3: { id: 'libraryWall', kind: 'wall', label: '자료실 책벽', x: 1, y: 1, w: 3, h: 1 },
  T4: { id: 'qaRoomWall', kind: 'wall', label: '검수실 유리벽', x: 15, y: 4, w: 1, h: 5 },
  T5: { id: 'testRoomWall', kind: 'wall', label: '테스트 베드 벽', x: 5, y: 1, w: 1, h: 2 },
  T6: { id: 'analysisRoomWall', kind: 'wall', label: '분석실 벽', x: 10, y: 4, w: 1, h: 5 }
};

// Every team has a different room division: a wide lounge and short meeting
// room, a long meeting room, a tall library, a test bay, or a chart wall.
const TEAM_LAYOUT = {
  T1: { rest: { x: 20, y: 1, w: 8, h: 5 }, meeting: { x: 20, y: 6, w: 8, h: 5 } },
  T2: { rest: { x: 20, y: 1, w: 8, h: 4 }, meeting: { x: 20, y: 5, w: 8, h: 6 } },
  T3: { rest: { x: 20, y: 1, w: 8, h: 6 }, meeting: { x: 20, y: 7, w: 8, h: 4 } },
  T4: { rest: { x: 20, y: 1, w: 8, h: 3 }, meeting: { x: 20, y: 4, w: 8, h: 7 } },
  T5: { rest: { x: 20, y: 1, w: 8, h: 7 }, meeting: { x: 20, y: 8, w: 8, h: 3 } },
  T6: { rest: { x: 20, y: 1, w: 8, h: 2 }, meeting: { x: 20, y: 3, w: 8, h: 8 } }
};

function restProps(room, isHq) {
  const props = [];
  const top = room.y;
  if (!isHq && room.h >= 4) {
    props.push({ id: 'sofa', kind: 'sofa', label: '휴게 소파',
                  x: room.x, y: top + 2, w: 3, h: 1, solid: true, room: 'rest' });
  }
  props.push({ id: 'coffee', kind: 'coffee', label: '커피 머신',
                x: room.x + room.w - 2, y: top, w: 2, h: 1, solid: true, room: 'rest' });
  if (room.h >= 3) {
    props.push({ id: 'restPlant', kind: 'plant', label: '화분',
                  x: room.x + room.w - 1, y: top + 1, w: 1, h: 1, solid: true, room: 'rest' });
  }
  return props;
}

function meetingProps(room) {
  if (!room || room.h < 3) return [];
  const tableHeight = Math.min(2, room.h - 1);
  const props = [{ id: 'meetingTable', kind: 'table', label: '회의 테이블',
                    x: room.x + 1, y: room.y + 1, w: room.w - 3, h: tableHeight,
                    solid: true, room: 'meeting' }];
  if (room.h >= 4) {
    props.push(
      { id: 'chairA', kind: 'chair', label: '의자', x: room.x, y: room.y + 2, w: 1, h: 1, solid: false, room: 'meeting' },
      { id: 'chairB', kind: 'chair', label: '의자', x: room.x + room.w - 1, y: room.y + 2, w: 1, h: 1, solid: false, room: 'meeting' },
      { id: 'chairC', kind: 'chair', label: '의자', x: room.x, y: room.y + room.h - 1, w: 1, h: 1, solid: false, room: 'meeting' },
      { id: 'chairD', kind: 'chair', label: '의자', x: room.x + room.w - 1, y: room.y + room.h - 1, w: 1, h: 1, solid: false, room: 'meeting' }
    );
  }
  return props;
}

const ELEVATOR_PROP = { id: 'elevator', kind: 'elevator', label: '엘리베이터', x: 25, y: 11, w: 3, h: 3, solid: false, room: 'corridor' };

const HQ_PROPS = [
  { id: 'ceoDesk', kind: 'desk', label: '대표 책상', x: 2, y: 2, w: 3, h: 2, solid: true, room: 'ceo' },
  { id: 'userPlate', kind: 'userplate', label: '대표 · 사용자', x: 2, y: 5, w: 4, h: 1, solid: false, room: 'ceo' },
  { id: 'statusBoard', kind: 'status', label: '전체 업무 현황 모니터', x: 11, y: 1, w: 5, h: 1, solid: true, room: 'hq' },
  { id: 'hqDesk', kind: 'desk', label: '총괄 책상', x: 12, y: 3, w: 3, h: 2, solid: true, room: 'hq' },
  { id: 'hqPlant', kind: 'plant', label: '화분', x: 17, y: 5, w: 1, h: 1, solid: true, room: 'hq' },
  { id: 'hqTable', kind: 'table', label: '회의 테이블', x: 3, y: 8, w: 10, h: 2, solid: true, room: 'meeting' }
];

const PLAN_CACHE = new Map();

export function hash(text) {
  let value = 2166136261;
  const source = String(text ?? '');
  for (let index = 0; index < source.length; index += 1) {
    value ^= source.charCodeAt(index);
    value = Math.imul(value, 16777619);
  }
  return value >>> 0;
}

export function personalitySpec(name) {
  return PERSONALITIES[name] || PERSONALITIES['꼼꼼함'];
}

export function floorOfTeam(teamId) {
  return FLOOR_BY_TEAM[teamId] || null;
}

function validProfile(profile) {
  return Boolean(profile) && typeof profile === 'object'
    && typeof profile.id === 'string' && profile.id.length > 0
    && typeof profile.team_id === 'string' && Boolean(FLOOR_BY_TEAM[profile.team_id])
    && ['head', 'lead', 'member'].includes(profile.kind)
    && typeof profile.role === 'string' && profile.role.length > 0;
}

function rankOf(kind) {
  return kind === 'head' ? '총괄' : kind === 'lead' ? '팀장' : '팀원';
}

export function skinLabel(skin) {
  if (!skin) return '스킨 미확인';
  if (skin.artName) return skin.artName + ' · 128×160 픽셀 스프라이트';
  return `스킨 ${skin.index + 1} · ${SHIRT_NAMES[skin.shirt]} 셔츠 · ${HAIR_STYLE_NAMES[skin.style]} · ${HAIR_COLOR_NAMES[skin.hairColor]}`;
}

export function buildCharacters(profiles) {
  if (!Array.isArray(profiles)) return [];
  const rows = profiles.filter(validProfile).slice()
    .sort((left, right) => String(left.id).localeCompare(String(right.id)));
  const perFloor = {};
  return rows.map((profile, index) => {
    const floor = FLOOR_BY_TEAM[profile.team_id];
    const local = perFloor[profile.team_id] || 0;
    perFloor[profile.team_id] = local + 1;
    const seed = hash(profile.id);
    const personality = PERSONALITY_NAMES[seed % PERSONALITY_NAMES.length];
    const spec = personalitySpec(personality);
    const shirt = index % SHIRT_COLORS.length;
    const style = Math.floor(index / SHIRT_COLORS.length) % HAIR_STYLES.length;
    // Offset the hair by the style block so 37 looks stay distinct.
    const hairColor = (index + Math.floor(index / SHIRT_COLORS.length)) % HAIR_COLORS.length;
    const tone = index % SKIN_COLORS.length;
    const accessory = Math.floor(index / 3) % ACCESSORIES.length;
    const skin = {
      index, shirt, hairColor, style, tone, accessory,
      artName: characterArt(profile.id)?.name,
      shirtHex: SHIRT_COLORS[shirt],
      hairHex: HAIR_COLORS[hairColor],
      skinHex: SKIN_COLORS[tone],
      pantsHex: PANTS_COLORS[style % PANTS_COLORS.length],
      hairStyle: HAIR_STYLES[style],
      styleName: HAIR_STYLE_NAMES[style],
      accessoryName: ACCESSORY_NAMES[accessory]
    };
    const desk = FLOOR_DESKS[floor.id][local % FLOOR_DESKS[floor.id].length];
    const seat = floor.teamId === 'HQ' ? { ...HQ_SEAT } : { x: desk[0]+1, y: desk[1]+2 };
    return {
      id: profile.id,
      name: `${SURNAMES[index % SURNAMES.length]}${GIVEN[Math.floor(index / SURNAMES.length)] || '지우'}`,
      teamId: profile.team_id,
      team: floor.name,
      floorId: floor.id,
      floorLevel: floor.level,
      rank: rankOf(profile.kind),
      kind: profile.kind,
      role: profile.role,
      specialty: profile.role,
      modelPolicy: typeof profile.model_policy === 'string' ? profile.model_policy : '미확인',
      personality,
      social: spec.social,
      focus: spec.focus,
      speed: spec.speed,
      skin,
      seat,
      seatIndex: local,
      deskNumber: local + 1,
      seatLabel: `${local + 1}번 책상`
    };
  });
}

function findLive(office, id) {
  const live = office && office.available === true ? office.live : null;
  if (!live || !Array.isArray(live.agents)) return null;
  return live.agents.find((agent) => agent && agent.id === id) || null;
}

const LIVE_STATUS = {
  idle: { label: '대기', tone: 'idle' },
  queued: { label: '계획중', tone: 'plan' },
  assigned: { label: '계획중', tone: 'plan' },
  planning: { label: '계획중', tone: 'plan' },
  running: { label: '작업중', tone: 'work' },
  working: { label: '작업중', tone: 'work' },
  merging: { label: '검토중', tone: 'review' },
  review: { label: '검토중', tone: 'review' },
  blocked: { label: '차단', tone: 'blocked' },
  unconfirmed: { label: '미확인', tone: 'unknown' },
  completed: { label: '완료', tone: 'done' },
  done: { label: '완료', tone: 'done' }
};

export function agentStatus(character, office) {
  const agent = findLive(office, character && character.id);
  if (!agent) return { label: '미확인', tone: 'unknown', known: false };
  // A blocked step waits for a human; the office layer reports the task as
  // finished, so the step record itself is the honest blocked signal.
  if (agent.current && agent.current.status === 'BLOCKED') {
    return { label: '차단', tone: 'blocked', known: true };
  }
  // The snapshot layer defaults an absent activity to "idle"; a profile with
  // no activity record was never measured, so it stays unverified.
  if (!agent.last_activity) {
    return { label: '미확인', tone: 'unknown', known: false };
  }
  const mapped = LIVE_STATUS[agent.state];
  if (!mapped) return { label: '미확인', tone: 'unknown', known: false };
  return { label: mapped.label, tone: mapped.tone, known: true };
}

export function detailRows(character, office) {
  const agent = findLive(office, character && character.id);
  const live = office && office.available === true ? office.live : null;
  const status = agentStatus(character, office);
  const current = agent && agent.current && typeof agent.current === 'object' ? agent.current : null;
  const last = agent && agent.last_activity && typeof agent.last_activity === 'object'
    ? agent.last_activity : null;
  const taskId = current?.task_id || current?.task || null;
  const errors = live && Array.isArray(live.errors)
    ? live.errors.filter((row) => row && row.task === taskId) : [];
  const handoffs = live && Array.isArray(live.handoffs)
    ? live.handoffs.filter((row) => row && row.task_id === taskId) : [];
  const growth = live && Array.isArray(live.measured_growth)
    ? live.measured_growth.filter((row) => row && row.agent === character.id) : [];
  const newest = growth.slice().sort((left, right) => (right.at || 0) - (left.at || 0))[0] || null;
  const id = character ? character.id : '';
  return [
    ['소속', character ? `${character.team} · ${character.floorId}` : '미확인', true],
    ['직급', character ? character.rank : '미확인', true],
    ['직무', character ? character.role : '미확인', true],
    ['전문 분야', character ? character.specialty : '미확인', true],
    ['성격', character ? character.personality : '미확인', true],
    ['표시 프로필 ID', id, true],
    ['스킨', character ? skinLabel(character.skin) : '미확인', true],
    ['실제 업무 상태', status.known
      ? status.label + (last && last.at ? ' · ' + formatTime(last.at) : '')
      : '미확인 · NEXUS 기록 연결 끊김', status.known],
    ['현재 담당 업무', current ? [taskId, current.purpose].filter(Boolean).join(' · ') : '미확인',
      Boolean(current)],
    ['실제 사용 모델', agent && typeof agent.model_actual === 'string' && agent.model_actual
      ? agent.model_actual : '미확인', Boolean(agent && agent.model_actual)],
    ['최근 업무 기록', last ? `${formatTime(last.at)} · ${last.task || '기록 없음'}` : '기록 없음',
      Boolean(last)],
    ['최근 오류', errors.length ? String(errors[0].reason || '기록 없음') : '기록 없음', errors.length > 0],
    ['검수 결과', handoffs.length
      ? `${handoffs[0].status} · ${handoffs[0].from_team} → ${handoffs[0].to_team}`
      : '기록 없음', handoffs.length > 0],
    ['결과물 위치', '미확인 · 연결된 기록 없음', false],
    ['성장 기록', newest ? `${newest.phase} · ${newest.status}` : '기록 없음', Boolean(newest)],
    ['일상 활동', '연출 · 실제 업무 기록 아님', true]
  ];
}

export function idleSpot(character, step) {
  const spec = personalitySpec(character.personality);
  const index = hash(`${character.id}:${step}`) % spec.spots.length;
  return spec.spots[index];
}

export function chatChance(character) {
  return 0.15 + personalitySpec(character.personality).social / 250;
}

export function conversationLine(speaker, partner, seed) {
  const pool = LINES[speaker.personality] || LINES['꼼꼼함'];
  const index = hash(`${speaker.id}|${partner.id}|${seed}`) % pool.length;
  return { text: pool[index], staged: true };
}

export function boardTeamOf(character) {
  const floor = character ? FLOOR_BY_TEAM[character.teamId] : null;
  return floor ? floor.boardTeam : null;
}

function rect(room, x, y, w, h) {
  return x >= room.x && y >= room.y && x < room.x + room.w && y < room.y + room.h;
}

export function tileKey(point) {
  return `${Math.round(point.x)},${Math.round(point.y)}`;
}

export function floorPlan(floorId) {
  if (PLAN_CACHE.has(floorId)) return PLAN_CACHE.get(floorId);
  const floor = FLOOR_BY_ID[floorId];
  if (!floor) return null;
  const isHq = floor.teamId === 'HQ';
  const layout = isHq ? null : (TEAM_LAYOUT[floor.teamId] || TEAM_LAYOUT.T1);
  const rooms = isHq
    ? [
        { id: 'ceo', kind: 'ceo', name: '대표실', x: 1, y: 1, w: 9, h: 6 },
        { id: 'hq', kind: 'office', name: '총괄실', x: 10, y: 1, w: 9, h: 6 },
        { id: 'meeting', kind: 'meeting', name: '회의실', x: 1, y: 7, w: 18, h: 4 },
        { id: 'rest', kind: 'rest', name: '휴게실', x: 20, y: 1, w: 8, h: 10 },
        { id: 'corridor', kind: 'corridor', name: '복도', x: 1, y: 11, w: 26, h: 3 }
      ]
    : [
        { id: 'office', kind: 'office', name: `${floor.name} 사무실`, x: 1, y: 1, w: 18, h: 10 },
        { id: 'rest', kind: 'rest', name: '휴게실', ...layout.rest },
        { id: 'meeting', kind: 'meeting', name: '회의실', ...layout.meeting },
        { id: 'corridor', kind: 'corridor', name: '복도', x: 1, y: 11, w: 26, h: 3 }
      ];
  const restRoom = rooms.find((room) => room.id === 'rest');
  const meetingRoom = rooms.find((room) => room.id === 'meeting');
  const corridorRoom = rooms.find((room) => room.id === 'corridor');
  const props = [];
  if (isHq) {
    props.push(...HQ_PROPS);
  } else {
    DESK_POSITIONS.forEach((position, index) => {
      props.push({
        id: `desk-${index}`, kind: 'desk', label: `${index + 1}번 책상`,
        x: position.x, y: position.y, w: 3, h: 2, solid: true, room: 'office', desk: index
      });
    });
    props.push({ id: 'officePlant', kind: 'plant', label: '화분', x: 1, y: 9, w: 1, h: 1,
                  solid: true, room: 'office' });
  }
  (TEAM_ART[floor.teamId] || []).forEach((item, index) => {
    props.push({ id: `${floor.teamId}-art-${index}`, ...item, solid: true, room: 'office' });
  });
  if (!isHq && TEAM_PARTITION[floor.teamId]) {
    props.push({ ...TEAM_PARTITION[floor.teamId], solid: true, room: 'office' });
  }
  if (!isHq) props.push(...meetingProps(meetingRoom));
  props.push(...restProps(restRoom, isHq), ELEVATOR_PROP);
  const walkable = new Set();
  for (const room of rooms) {
    for (let x = room.x; x < room.x + room.w; x += 1) {
      for (let y = room.y; y < room.y + room.h; y += 1) {
        walkable.add(`${x},${y}`);
      }
    }
  }
  for (const prop of props) {
    if (!prop.solid) continue;
    const room = rooms.find((row) => row.id === prop.room) || null;
    for (let x = prop.x; x < prop.x + prop.w; x += 1) {
      for (let y = prop.y; y < prop.y + prop.h; y += 1) {
        if (room && rect(room, x, y)) walkable.delete(`${x},${y}`);
      }
    }
  }
  const waypoints = isHq
    ? {
        coffee: { x: 24, y: 3 },
        rest: { x: 22, y: 2 },
        plant: { x: 26, y: 5 },
        meeting: { x: 15, y: 9 },
        corridor: { x: 9, y: 12 },
        chat: { x: 23, y: 4 },
        elevator: { x: 26, y: 12 },
        board: { x: 13, y: 2 }
      }
    : {
        coffee: { x: restRoom.x + restRoom.w - 3, y: restRoom.y },
        rest: { x: restRoom.x + 1, y: restRoom.y + Math.min(1, restRoom.h - 1) },
        plant: { x: restRoom.x, y: restRoom.y + Math.min(1, restRoom.h - 1) },
        meeting: { x: meetingRoom.x, y: meetingRoom.y },
        corridor: { x: 9, y: corridorRoom.y + 1 },
        chat: { x: restRoom.x + 2, y: restRoom.y + Math.min(1, restRoom.h - 1) },
        elevator: { x: 26, y: corridorRoom.y + 1 },
        board: { x: 16, y: 8 }
      };
  const plan = {
    floorId, teamId: floor.teamId, name: floor.name, rooms, props, walkable, waypoints,
    desks: DESK_POSITIONS.map((position, index) => ({
      id: `desk-${index}`, x: position.x, y: position.y, seat: { ...DESK_SEATS[index] }
    })),
    hqSeat: { ...HQ_SEAT },
    approvalPoint: isHq ? { ...APPROVAL_POINT } : null,
    teamId: floor.teamId,
    theme: teamTheme(floor.teamId)
  };
  Object.assign(plan, pixelFloor(floorId));
  PLAN_CACHE.set(floorId, plan);
  return plan;
}

export function leadOfTeam(characters, teamId) {
  if (!Array.isArray(characters) || !teamId) return null;
  return characters.find((row) => row && row.teamId === teamId
    && (row.kind === 'lead' || row.kind === 'head')) || null;
}

function validMissionTeam(teamId) {
  return teamId === 'HQ' || Boolean(FLOOR_BY_TEAM[teamId]);
}

// Handoff missions are read from the persisted org_handoffs records. Missing or
// malformed rows are skipped; no handoff is made up for the stage.
export function handoffMissions(office, limit = 4) {
  const data = office && office.available === true ? office.live : null;
  const rows = data && Array.isArray(data.handoffs) ? data.handoffs : [];
  const seen = new Set();
  const missions = [];
  for (const row of rows) {
    if (!row || typeof row.task_id !== 'string' || !row.task_id) continue;
    if (!validMissionTeam(row.from_team) || !validMissionTeam(row.to_team)) continue;
    if (row.from_team === row.to_team) continue;
    const fromAgent = typeof row.from_agent === 'string' && row.from_agent ? row.from_agent : null;
    const toAgent = typeof row.to_agent === 'string' && row.to_agent ? row.to_agent : null;
    if ((fromAgent === null) !== (toAgent === null)) continue;
    const updated = Number(row.updated_at) || 0;
    const id = row.id ? `handoff:${row.id}` : `${row.task_id}:${row.from_team}:${row.to_team}:${updated}`;
    if (seen.has(id)) continue;
    seen.add(id);
    missions.push({
      id, kind: 'handoff', scope: fromAgent ? 'agent' : 'team',
      fromTeam: row.from_team, toTeam: row.to_team,
      fromAgent, toAgent,
      task: row.task_id, purpose: typeof row.purpose === 'string' ? row.purpose : '',
      status: typeof row.status === 'string' ? row.status : '', updated
    });
  }
  missions.sort((left, right) => right.updated - left.updated);
  return missions.slice(0, Math.max(0, limit));
}

// Approval missions come only from real approval rows. A row is pending when
// it is unused, unexpired and has one exact employee from its task step.
export function approvalMissions(approvals, characters, limit = 4) {
  const rows = approvals && Array.isArray(approvals.rows) ? approvals.rows : [];
  const people = new Map((Array.isArray(characters) ? characters : [])
    .filter((row) => row && row.id).map((row) => [row.id, row]));
  const missions = [];
  const seen = new Set();
  for (const row of rows) {
    if (!row?.id || !row.task || row.status !== '승인 대기' || row.awaiting_human === false ||
        row.used || row.reserved || typeof row.owner !== 'string') continue;
    const person = people.get(row.owner);
    if (!person || !person.teamId || person.teamId === 'HQ') continue;
    const expires = Number(row.expires) || 0;
    const id = `approval:${row.id}:${expires}`;
    if (seen.has(id)) continue;
    seen.add(id);
    missions.push({
      id, kind: 'approval', scope: 'agent', fromTeam: person.teamId, toTeam: 'HQ',
      fromAgent: row.owner, toAgent: 'HQ-0', task: String(row.task),
      purpose: typeof row.kind === 'string' ? row.kind : '미확인',
      status: 'PENDING', updated: expires
    });
  }
  missions.sort((left, right) => right.updated - left.updated);
  return missions.slice(0, Math.max(0, limit));
}

export function spotPoint(plan, spot, character) {
  if (!plan) return null;
  if (spot === 'desk') return character && character.seat ? { ...character.seat } : plan.waypoints.corridor;
  return plan.waypoints[spot] ? { ...plan.waypoints[spot] } : plan.waypoints.corridor;
}

export function isWalkable(plan, tile) {
  if (!plan || !tile) return false;
  return plan.walkable.has(`${Math.round(tile.x)},${Math.round(tile.y)}`);
}

export function pathBetween(plan, from, to, blocked = []) {
  if (!plan || !from || !to) return null;
  const start = { x: Math.round(from.x), y: Math.round(from.y) };
  const goal = { x: Math.round(to.x), y: Math.round(to.y) };
  if (!plan.walkable.has(`${start.x},${start.y}`) || !plan.walkable.has(`${goal.x},${goal.y}`)) {
    return null;
  }
  const blockedKeys = new Set(blocked.map((point) => `${Math.round(point.x)},${Math.round(point.y)}`));
  const key = (point) => `${point.x},${point.y}`;
  const previous = new Map([[key(start), null]]);
  const queue = [start];
  let head = 0;
  let found = false;
  while (head < queue.length) {
    const node = queue[head];
    head += 1;
    if (node.x === goal.x && node.y === goal.y) {
      found = true;
      break;
    }
    for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const next = { x: node.x + dx, y: node.y + dy };
      const nextKey = key(next);
      if (previous.has(nextKey) || !plan.walkable.has(nextKey)) continue;
      if (blockedKeys.has(nextKey) && nextKey !== key(goal)) continue;
      previous.set(nextKey, node);
      queue.push(next);
    }
  }
  if (!found) return null;
  const tiles = [];
  let cursor = goal;
  while (cursor) {
    tiles.push(cursor);
    cursor = previous.get(key(cursor));
  }
  tiles.reverse();
  return tiles.slice(1).map((tile) => ({ x: tile.x, y: tile.y }));
}
