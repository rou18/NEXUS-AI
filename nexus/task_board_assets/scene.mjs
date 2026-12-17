import { createMascots } from './mascots.mjs';
import { paintSprite } from './sprites.mjs';
import { renderPixelMap } from './pixel-world.mjs';
import {personalityFor,dialogueFor,holdPhase,safeLanding} from './personality.mjs';
// Pixel tower renderer: tile movement, idle routines and staged conversations.
// Only the selected floor is rendered; hidden floors have no DOM and no timer.
import {
  FLOOR_BY_TEAM, GRID, chatChance, conversationLine, facingFor, floorPlan,
  idleSpot, pathBetween, personalitySpec, spotPoint
} from './tower.mjs';

const ROOM_FALLBACK = 'unknown';

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

export function createTowerScene(root, { onSelect = () => {}, onAction = () => {} } = {}) {
  const controls = new AbortController();
  const menu=element('div','actor-menu');menu.hidden=true;menu.setAttribute('role','menu');document.body.append(menu);
  const state = {
    floorId: null,
    plan: null,
    characters: [],
    actors: [],
    statuses: {},
    paused: false,
    staged: true,
    lowSpec: false,
    reduced: false,
    visible: false,
    raf: 0,
    last: 0,
    lastFrame: 0,
    selected: null,
    talkTick: 0,
    seed: 0,
    missions: new Map(),
    done: new Set(),
    couriers: [],
    approvalEl: null
  };
  const camera = { zoom: null, x: 0, y: 0, follow: false };
  // A floor switch rebuilds the DOM; the actors' real tile and motion are kept
  // per floor so returning to a floor never teleports the staff back to a desk.
  const floorMemory = new Map();
  let drag = null;
  let grab = null;
  let pets = null;
  let petsEnabled = true;
  let plate = null;
  let actorsLayer = null;

  function place(actor) {
    if (state.plan?.pixelArt) actor.el.style.zIndex = String(Math.round((actor.tile.y + 1) * 160));
    if (camera.follow && state.selected === actor.id && !grab?.active) centerActor(actor);
    // The tile is the floor cell; the feet sit on its bottom edge.
    actor.el.style.left = `${((actor.tile.x + 0.5) / GRID.cols) * 100}%`;
    actor.el.style.top = `${((actor.tile.y + 1) / GRID.rows) * 100}%`;
    if(!actor.bubble.hidden)positionBubble(actor);
  }

  function box(node, x, y, w, h, frame) {
    node.style.left = `${((x - frame.x) / frame.w) * 100}%`;
    node.style.top = `${((y - frame.y) / frame.h) * 100}%`;
    node.style.width = `${(w / frame.w) * 100}%`;
    node.style.height = `${(h / frame.h) * 100}%`;
  }

  function buildPlate(plan) {
    plate.textContent = '';
    plate.dataset.team = plan.teamId;
    if (plan.pixelArt) renderPixelMap(plate, plan);
    for (const room of (plan.pixelArt ? [] : plan.rooms)) {
      const node = element('div', `floor-room floor-room-${room.kind}`);
      node.dataset.kind = room.kind;
      node.dataset.room = room.id;
      box(node, room.x, room.y, room.w, room.h, { x: 0, y: 0, w: GRID.cols, h: GRID.rows });
      node.appendChild(element('span', 'floor-room-label', room.name));
      for (const prop of plan.props.filter((row) => row.room === room.id)) {
        const item = element('div', `prop prop-${prop.kind}`);
        item.dataset.kind = prop.kind || ROOM_FALLBACK;
        item.title = prop.label || '';
        box(item, prop.x, prop.y, prop.w, prop.h, room);
        if (prop.label) item.appendChild(element('span', 'prop-label', prop.label));
        node.appendChild(item);
      }
      plate.appendChild(node);
    }
    const banner = element('div', 'team-banner');
    banner.dataset.team = plan.teamId;
    banner.appendChild(element('span', 'team-banner-name', plan.theme.name));
    banner.appendChild(element('span', 'team-banner-motto', plan.theme.motto));
    plate.appendChild(banner);
    if (plan.teamId === 'HQ') {
      const zone = element('div', 'approval-zone');
      zone.hidden = true;
      zone.appendChild(element('span', 'approval-badge', '승인 대기'));
      zone.appendChild(element('span', 'approval-note', '사장실 앞 · 연출'));
      // Hang the badge above the CEO desk, not over the waiting character.
      box(zone, 2, 1, 4, 1.5, { x: 0, y: 0, w: GRID.cols, h: GRID.rows });
      plate.appendChild(zone);
      state.approvalEl = zone;
    } else {
      state.approvalEl = null;
    }
    const glow = element('div', 'floor-glow');
    plate.appendChild(glow);
  }

  function blockedFor(actor) {
    const blocked = [];
    for (const other of [...state.actors, ...state.couriers]) {
      if (other === actor || other.away) continue;
      blocked.push({ x: Math.round(other.tile.x), y: Math.round(other.tile.y) });
      if (other.path.length) {
        const last = other.path[other.path.length - 1];
        blocked.push({ x: Math.round(last.x), y: Math.round(last.y) });
      }
    }
    return blocked;
  }

  function sendTo(actor, point, arrival, now) {
    if (!point) {
      actor.mode = arrival;
      actor.next = now + 2500;
      return;
    }
    const path = pathBetween(state.plan, actor.tile, point, blockedFor(actor));
    actor.arrival = arrival;
    if (path && path.length) {
      actor.path = path;
      actor.el.classList.add('is-walking');
    } else {
      actor.mode = arrival;
      actor.path = [];
      actor.next = now + 2500;
    }
  }

  function modeClasses(actor) {
    const el = actor.el;
    el.classList.toggle('is-working', actor.mode === 'work');
    el.classList.toggle('is-planning', actor.mode === 'plan');
    el.classList.toggle('is-blocked', actor.mode === 'blocked');
    el.classList.toggle('is-review', actor.mode === 'review');
    el.classList.toggle('is-idle', actor.mode === 'idle');
    el.classList.toggle('is-seated', actor.mode === 'work' || actor.mode === 'review');
  }

  function applyMode(actor, now) {
    modeClasses(actor);
    if (actor.mode === 'work') actor.next = now + 2200;
    else if (actor.mode === 'review') actor.next = now + 2600;
    else if (actor.mode === 'plan') actor.next = now + 3600;
    else if (actor.mode === 'blocked') actor.next = now + 3600;
    else actor.next = now + 2200 + (actor.seed % 2600);
  }

  function arrived(actor, now) {
    actor.el.classList.remove('is-walking');
    if (actor.arrival === 'mission-elevator') {
      actor.arrival = null;
      actor.mode = 'idle';
      actor.boardingAt = now + 900;
      showBubble(actor, '엘리베이터 탑승', now, 1800);
      const mission = state.missions.get(actor.missionId);
      if (mission) mission.phase = 'boarding';
      return;
    }
    if (actor.arrival === 'mission-target') {
      actor.arrival = null;
      actor.mode = 'idle';
      const mission = state.missions.get(actor.missionId);
      if (mission) deliverMission(actor, mission, now);
      return;
    }
    if (actor.arrival) {
      actor.mode = actor.arrival;
      actor.arrival = null;
    }
    applyMode(actor, now);
  }

  function statusMode(status) {
    if (!status) return 'idle';
    if (status.label === '작업중') return 'work';
    if (status.label === '계획중') return 'plan';
    if (status.label === '차단') return 'blocked';
    if (status.label === '검토중') return 'review';
    return 'idle';
  }

  function desiredPoint(actor, mode) {
    if (mode === 'work' || mode === 'review') return { ...actor.char.seat };
    if (mode === 'plan') return { ...state.plan.waypoints.board };
    if (mode === 'blocked') return { ...actor.char.seat };
    return null;
  }

  function applyStatus(actor, status, now) {
    const label = status ? status.label : '미확인';
    const tone = status ? status.tone : 'unknown';
    const changed = actor.label !== label;
    actor.label = label;
    actor.tone = tone;
    actor.el.dataset.tone = tone;
    actor.el.setAttribute(
      'aria-label',
      `${actor.char.name} · ${actor.char.role} · ${label}`
    );
    if(changed && label==='완료')speak(actor,'complete',now);
    if(grab?.actor===actor || actor.missionId || actor.away)return;
    if (!changed || !state.visible) return;
    const mode = statusMode(status);
    if (mode === 'idle') {
      actor.mode = 'idle';
      actor.path = [];
      actor.arrival = null;
      applyMode(actor, now);
      return;
    }
    sendTo(actor, desiredPoint(actor, mode), mode, now);
  }

  function avatarMarkup(character) {
    const avatar = element('span', 'png-sprite');
    avatar.setAttribute('aria-hidden', 'true');
    paintSprite(avatar, character.id);
    return avatar;
  }
  function animateActor(actor, now) {
    const el=actor.el;
    const action=el.classList.contains('is-grabbed')?'walk':el.classList.contains('is-walking')?'walk':el.classList.contains('is-working')?'work':
      (el.classList.contains('is-receiving')||el.classList.contains('is-delivering'))?'deliver':el.classList.contains('is-seated')?'sit':
      !actor.bubble.hidden?'meeting':actor.idleAction||'idle';
    // Seating changes presentation only: keep the BFS tile and foot-depth intact.
    el.classList.toggle('is-desk-seated', !actor.courier && action!=='walk' &&
      Math.abs(actor.tile.x-actor.char.seat.x)<.01 && Math.abs(actor.tile.y-actor.char.seat.y)<.01);
    paintSprite(el.querySelector('.png-sprite'),actor.char.id,el.dataset.facing,action,
      state.paused||state.reduced||state.lowSpec?0:Math.floor(now/180)%4);
  }

  function buildActor(character, status, now, options = {}) {
    const el = element('button', 'actor');
    el.type = 'button';
    el.dataset.id = character.id;
    el.dataset.style = String(character.skin.style);
    el.dataset.accessory = character.skin.accessory;
    el.dataset.tone = status ? status.tone : 'unknown';
    el.dataset.facing = 'front';
    el.classList.add(
      `skin-shirt-${character.skin.shirt}`,
      `skin-hair-${character.skin.hairColor}`,
      `skin-pants-${character.skin.style % 4}`,
      `skin-tone-${character.skin.tone}`,
      `skin-style-${character.skin.style}`,
      `skin-acc-${character.skin.accessory}`
    );
    if (options.courier) el.classList.add('is-courier');
    el.setAttribute('aria-label', `${character.name} · ${character.role} · ${status ? status.label : '미확인'}`);
    el.appendChild(avatarMarkup(character));
    const desk = !options.courier && state.plan.props.find(p=>p.desk===character.seatIndex);
    if (desk) {
      for (const art of [desk.art, `personal-${state.floorId}-${desk.desk}`]) {
        const front=element('img','seat-front');front.src=`./pixel-world/${art}.png`;front.alt='';
        front.setAttribute('aria-hidden','true');el.append(front);
      }
    }
    el.appendChild(element('span','ground-shadow'));
    el.appendChild(element('span', 'actor-dot'));
    el.appendChild(element('span', 'actor-name', character.name));

    const bubble = element('span', 'bubble');
    bubble.hidden = true;
    bubble.appendChild(element('span', 'bubble-tag', options.courier ? '이동 연출' : '연출'));
    const bubbleText = element('span', 'bubble-text');
    bubble.appendChild(bubbleText);
    el.appendChild(bubble);

    if (!options.courier) {
      el.addEventListener('click', (event) => {
        event.stopPropagation();
        if(performance.now()<(actor.suppressClickUntil||0))return;
        speak(actor,'click',performance.now());
        select(character.id);
      });
    }

    const actor = {
      id: options.courier ? `${character.id}:${options.missionId}` : character.id,
      char: character,
      personality: personalityFor(character.id,character.personality),
      dialogueTurn: {},
      el,
      bubble,
      bubbleText,
      tile: options.tile ? { ...options.tile } : { x: character.seat.x, y: character.seat.y },
      path: [],
      mode: options.mode || 'idle',
      arrival: null,
      next: now + (options.courier ? 200 : 1200 + (character.seatIndex * 370) % 1800),
      seed: character.seatIndex * 97 + character.id.length * 31,
      label: status ? status.label : '미확인',
      tone: status ? status.tone : 'unknown',
      bubbleUntil: 0,
      talkUntil: 0,
      courier: Boolean(options.courier),
      missionId: options.missionId || null,
      boardingAt: 0,
      receiveUntil: 0,
      removeAt: 0,
      away: false
    };
    place(actor);
    modeClasses(actor);
    return actor;
  }

  function buildActors(characters, statuses, now) {
    releaseGrab('cancel');
    actorsLayer.textContent = '';
    state.couriers = [];
    state.characters = characters;
    state.statuses = statuses;
    state.actors = characters.map((character) => buildActor(character, statuses[character.id], now));
    for (const actor of state.actors) {
      actorsLayer.appendChild(actor.el);
      const status = statuses[actor.id];
      const mode = statusMode(status);
      if (mode === 'plan' || mode === 'blocked') {
        sendTo(actor, desiredPoint(actor, mode), mode, now);
      } else if (mode === 'work' || mode === 'review') {
        actor.mode = mode;
        applyMode(actor, now);
      }
    }
    if (state.selected) select(state.selected);
  }

  function rememberFloor() {
    if (!state.floorId) return;
    const now = performance.now();
    const actors = new Map();
    for (const actor of state.actors) {
      actors.set(actor.id, {
        tile: { ...actor.tile }, path: actor.path.map((point) => ({ ...point })),
        mode: actor.mode, arrival: actor.arrival,
        wait: Math.max(0, (actor.next || now) - now),
        seed: actor.seed, away: actor.away, missionId: actor.missionId
      });
    }
    floorMemory.set(state.floorId, { actors, selected: state.selected });
  }

  function restoreFloor(floorId) {
    const memory = floorMemory.get(floorId);
    if (!memory) return;
    const now = performance.now();
    for (const actor of state.actors) {
      const saved = memory.actors.get(actor.id);
      if (!saved) continue;
      actor.tile = { ...saved.tile };
      actor.path = saved.path.map((point) => ({ ...point }));
      actor.mode = saved.mode;
      actor.arrival = saved.arrival;
      actor.next = now + saved.wait;
      actor.seed = saved.seed;
      actor.away = saved.away;
      actor.missionId = saved.missionId;
      place(actor);
      modeClasses(actor);
    }
  }

  function rebuild(floorId, plan, characters, statuses) {
    releaseGrab('cancel');
    if (state.floorId && state.floorId !== floorId) rememberFloor();
    menu.hidden=true;
    state.floorId = floorId;
    state.plan = plan;
    state.selected = null;
    state.characters = [];
    state.actors = [];
    state.couriers = [];
    state.approvalEl = null;
    root.textContent = '';
    camera.x=0;camera.y=0;root.style.setProperty('--pan-x','0px');root.style.setProperty('--pan-y','0px');
    root.dataset.floor = floorId;
    root.classList.toggle('is-pixel-world', Boolean(plan.pixelArt));
    const stage = element('div', 'stage');
    plate = element('div', 'floor-plate');
    actorsLayer = element('div', 'actors');
    actorsLayer.setAttribute('aria-label', '픽셀 직원');
    stage.appendChild(plate);
    stage.appendChild(actorsLayer);
    root.appendChild(stage);
    fitPixelMap();
    buildPlate(plan);
    buildActors(characters, statuses, performance.now());
    restoreFloor(floorId);
    pets=createMascots(plate,plan);pets.setVisible(petsEnabled);
  }

  function select(id) {
    state.selected = id || null;
    for (const actor of state.actors) {
      const active = actor.id === state.selected;
      actor.el.classList.toggle('is-selected', active);
      if (active) actor.el.focus({ preventScroll: true });
    }
    if(camera.follow)centerSelected();
    onSelect(state.selected);
  }

  function showBubble(actor, text, now, duration) {
    if(actor.lastBubble===text && now-(actor.lastBubbleAt||0)<15000)return;
    actor.lastBubble=text;actor.lastBubbleAt=now;
    actor.bubbleText.textContent = text.length>48?text.slice(0,47)+'…':text;
    actor.bubble.title=text;
    actor.bubble.hidden = false;
    actor.bubbleUntil = now + duration;
    // Nearby speakers yield their bubble instead of overlapping this one.
    for(const other of [...state.actors,...state.couriers]){
      if(other!==actor&&Math.abs(other.tile.x-actor.tile.x)<5&&Math.abs(other.tile.y-actor.tile.y)<3){other.bubble.hidden=true;other.bubbleUntil=0;}
    }
    positionBubble(actor);
  }
  function positionBubble(actor){
    actor.bubble.style.transform='translateX(-50%)';
    const bounds=root.getBoundingClientRect(),rect=actor.bubble.getBoundingClientRect();
    const scale=Number(root.style.getPropertyValue('--pixel-scale'))||1;
    const shift=rect.left<bounds.left?(bounds.left-rect.left)/scale:rect.right>bounds.right?(bounds.right-rect.right)/scale:0;
    const down=Math.max(0,(bounds.top+4-rect.top)/scale);
    actor.bubble.style.transform=`translate(calc(-50% + ${Math.round(shift)}px),${Math.ceil(down)}px)`;
  }

  function speak(actor,event,now){
    const turn=actor.dialogueTurn[event]||0;actor.dialogueTurn[event]=turn+1;
    showBubble(actor,dialogueFor(actor.personality,event,turn),now,event==='warn'?1000:2800);
  }

  function releaseGrab(reason='drop'){
    if(!grab)return;
    const held=grab;grab=null;const actor=held.actor,now=performance.now();
    if(root.hasPointerCapture?.(held.pointerId))root.releasePointerCapture(held.pointerId);
    if(!held.active)return;
    actor.tile=safeLanding(state.plan,held.point,held.origin,blockedFor(actor));
    actor.el.classList.remove('is-grabbed','is-struggling');actor.el.dataset.held='false';
    actor.el.dataset.landing=`${actor.tile.x},${actor.tile.y}`;
    actor.el.dataset.release=reason;actor.suppressClickUntil=now+350;actor.grabAfter=now+actor.personality.cooldownMs;
    actor.path=[];actor.boardingAt=0;actor.arrival=null;actor.mode=statusMode(state.statuses[actor.id]);
    place(actor);speak(actor,reason==='escape'?'escape':'drop',now);
    const mission=state.missions.get(actor.missionId);
    if(mission && ['departing','boarding'].includes(mission.phase)){
      mission.phase='departing';sendTo(actor,state.plan.waypoints.elevator,'mission-elevator',now);
    }else{
      const goal=desiredPoint(actor,actor.mode);
      if(goal)sendTo(actor,goal,actor.mode,now);else{actor.next=now+2200;applyMode(actor,now);}
    }
    animateActor(actor,now);
  }

  function grabTick(now){
    if(!grab?.active)return;
    const actor=grab.actor,phase=holdPhase(actor.personality,now-grab.started,grab.roll);
    animateActor(actor,now);
    if(phase==='warn'&&!grab.warned){grab.warned=true;actor.el.classList.add('is-struggling');speak(actor,'warn',now);}
    if(phase==='escape'||phase==='release')releaseGrab(phase==='escape'?'escape':'timeout');
  }
  function command(id,action){
    menu.hidden=true;const actor=state.actors.find(a=>a.id===id&&!a.away);if(!actor)return;
    const now=performance.now();
    if(action==='talk'){select(id);speak(actor,'talk',now);onAction(id,action);return;}
    if(action==='grab'){
      if(grab||now<(actor.grabAfter||0))return;
      grab={actor,pointerId:null,origin:{...actor.tile},point:{...actor.tile},active:true,started:now,roll:Math.random()};
      actor.suppressClickUntil=Infinity;actor.el.classList.add('is-grabbed');actor.el.dataset.held='true';speak(actor,'grab',now);return;
    }
    select(id);
    if(action==='move'){camera.follow=true;centerActor(actor);}
    onAction(id,action);
  }

  function maybeTalk(now) {
    if (!state.staged || state.paused) return;
    const idle = state.actors.filter((actor) => actor.mode === 'idle' && !actor.path.length
      && now > actor.bubbleUntil && now > actor.talkUntil
      && (actor.label === '대기' || actor.label === '미확인'));
    if (idle.length < 2) return;
    for (let index = 0; index < idle.length; index += 1) {
      for (let other = index + 1; other < idle.length; other += 1) {
        const left = idle[index];
        const right = idle[other];
        const distance = Math.abs(left.tile.x - right.tile.x) + Math.abs(left.tile.y - right.tile.y);
        if (distance > 1.8) continue;
        state.seed += 1;
        if (Math.random() > 0.55) continue;
        const chance = Math.min(0.9, left.personality.social/110);
        if (Math.random() > chance) continue;
        speak(left,'talk',now);
        left.talkUntil = now + 12000;
        right.talkUntil = now + 12000;
        return;
      }
    }
  }

  function missionFloor(teamId) {
    return FLOOR_BY_TEAM[teamId] || null;
  }

  function hideApproval() {
    if (state.approvalEl) state.approvalEl.hidden = true;
  }

  function markDone(mission) {
    state.done.add(mission.id);
    while (state.done.size > 40) {
      const oldest = state.done.values().next().value;
      state.done.delete(oldest);
    }
  }

  function removeCourier(actor) {
    if (!actor) return;
    actor.el.remove();
    const index = state.couriers.indexOf(actor);
    if (index >= 0) state.couriers.splice(index, 1);
  }

  function startMission(actor, mission, now) {
    mission.phase = 'departing';
    actor.missionId = mission.id;
    actor.path = [];
    actor.el.classList.add('is-walking');
    showBubble(actor, mission.kind === 'approval'
      ? '승인 요청 · 사장실로 이동'
      : `업무 인계 · ${mission.fromTeam} → ${mission.toTeam}`, now, 5200);
    const path = pathBetween(state.plan, actor.tile, state.plan.waypoints.elevator, blockedFor(actor));
    if (path && path.length) {
      actor.path = path;
      actor.arrival = 'mission-elevator';
    } else {
      actor.arrival = 'mission-elevator';
      arrived(actor, now);
    }
    return true;
  }

  function missionPoint(mission) {
    const recipient = state.actors.find(a => a.id === mission.toAgent);
    const target = mission.kind === 'approval' ? state.plan.approvalPoint
      : recipient?.path.at(-1) || recipient?.tile || mission.toCharacter?.seat;
    if (!target) return null;
    const occupied = blockedFor(null);
    if (mission.kind === 'approval') {
      const chairs = state.plan.props.filter(p => p.kind === 'chair' && p.y === target.y);
      const free = chairs.find(p => !occupied.some(o => o.x === p.x && o.y === p.y));
      if (free) return {x:free.x,y:free.y};
    }
    // The sprite is two cells wide. Leave room beside the recipient instead
    // of drawing the visitor over their head or an adjacent desk.
    const spaced = occupied.flatMap(p => [p, {x:p.x-1,y:p.y}, {x:p.x+1,y:p.y},
      {x:p.x,y:p.y-1}, {x:p.x,y:p.y+1}]);
    // Tall furniture can hide a visitor even on walkable tiles behind it.
    for (const prop of state.plan.props) {
      if (!prop.solid || !prop.artH) continue;
      const top = prop.y + prop.h - Math.ceil(prop.artH / 16);
      for (let y = top; y < prop.y; y++) {
        for (let x = prop.x; x < prop.x + prop.w; x++) spaced.push({x, y});
      }
    }
    return safeLanding(state.plan, target, state.plan.waypoints.elevator, spaced);
  }

  function spawnCourier(mission, now) {
    if (!state.plan || !state.visible || state.paused || state.lowSpec) return false;
    if (state.couriers.some((row) => row.missionId === mission.id)) return true;
    if (mission.kind === 'handoff' && state.couriers.some(c => state.missions.get(c.missionId)?.kind === 'handoff')) return false;
    const from = mission.fromCharacter;
    const target = mission.kind === 'handoff' ? mission.toCharacter : null;
    if (!from || (mission.kind === 'handoff' && !target)) return false;
    const recipient = target && state.actors.find(a => a.id === target.id);
    if (target && (!recipient || recipient.away || recipient.missionId || recipient === grab?.actor)) return false;
    const waiting = mission.phase === 'waiting';
    const point = missionPoint(mission);
    if (!point) return false;
    const courier = buildActor(from, { label: '연출', tone: 'review' }, now, {
      courier: true, missionId: mission.id, tile: waiting ? point : state.plan.waypoints.elevator
    });
    if (waiting) {
      actorsLayer.appendChild(courier.el);
      state.couriers.push(courier);
      deliverMission(courier, mission, now);
      return true;
    }
    const path = pathBetween(state.plan, courier.tile, point, blockedFor(courier));
    if (!path || !path.length) {
      removeCourier(courier);
      return false;
    }
    courier.path = path;
    courier.arrival = 'mission-target';
    courier.el.classList.add('is-walking');
    courier.el.dataset.facing = 'left';
    actorsLayer.appendChild(courier.el);
    state.couriers.push(courier);
    mission.phase = 'arriving';
    return true;
  }

  function deliverMission(courier, mission, now) {
    if (mission.kind === 'approval') {
      courier.el.dataset.waiting = 'approval';
      courier.el.dataset.facing = 'front';
      courier.idleAction = 'sit';
      if (state.approvalEl) state.approvalEl.hidden = false;
      showBubble(courier, '승인 필요 · 사장실 대기', now, 999999);
      mission.phase = 'waiting';
      // A pending request must reappear after a temporary snapshot gap.
      return;
    }
    const target = mission.toCharacter;
    const recipient = target ? state.actors.find((row) => row.id === target.id) : null;
    if (recipient) {
      showBubble(recipient, `업무 인계 받음 · ${mission.purpose || mission.task}`, now, 5200);
      recipient.el.classList.add('is-receiving');
      recipient.receiveUntil = now + 3200;
    }
    courier.el.classList.add('is-delivering');
    if (!recipient) showBubble(courier, '전달 완료', now, 2600);
    mission.phase = 'delivered';
    mission.doneAt = now;
    markDone(mission);
    courier.removeAt = now + 2400;
  }

  function advanceMission(mission, now) {
    if (!state.staged || state.paused || !state.visible) return;
    if (mission.phase === 'delivered') return;
    const from = missionFloor(mission.fromTeam);
    const to = missionFloor(mission.toTeam);
    if (!from || !to) return;
    if (mission.kind === 'handoff' && ['transit','arriving','delivered'].includes(mission.phase) &&
        state.floorId === from.id && now - mission.departedAt > 3200) {
      const source = state.actors.find(a => a.missionId === mission.id);
      if (source) returnHome(source, now);
    }
    // Hidden floors have no animation loop. Opening the destination first,
    // or switching during departure, must still show the recorded visit.
    if (state.floorId === to.id) {
      if (mission.phase === 'waiting') {
        if (!state.couriers.some(c => c.missionId === mission.id)) spawnCourier(mission, now);
        return;
      }
      if (['new','departing','boarding'].includes(mission.phase)) {
        mission.phase = 'transit';
        mission.departedAt = now;
      }
    }
    if (mission.phase === 'departing' && state.floorId === from.id) {
      const owner = state.actors.some((row) => row.missionId === mission.id && !row.away);
      if (!owner) mission.phase = 'new';
    }
    if (state.floorId === from.id && mission.phase === 'new') {
      // Only the exact employee recorded on the mission can start it. A team
      // lead is never substituted for a missing individual.
      const source = state.actors.find((row) => row.char.id === mission.fromAgent
        && !row.away);
      const incoming = [...state.missions.values()].some(m => m.kind === 'handoff' &&
        m.toAgent === mission.fromAgent && m.phase !== 'delivered');
      if (source && !source.missionId && source !== grab?.actor && !receiving(source)
          && (mission.kind === 'approval' || !incoming)) startMission(source, mission, now);
    }
    if (state.floorId === to.id && mission.phase === 'arriving'
        && !state.couriers.some((row) => row.missionId === mission.id)) {
      mission.phase = 'transit';
    }
    if (state.floorId === to.id && mission.phase === 'transit') spawnCourier(mission, now);
  }

  function returnHome(actor, now) {
    actor.missionId = null;
    actor.away = false;
    actor.el.classList.remove('is-away','is-walking');
    actor.boardingAt = 0;
    actor.path = [];
    actor.mode = statusMode(state.statuses[actor.id]);
    actor.tile = {...state.plan.waypoints.elevator};
    place(actor);
    sendTo(actor, actor.char.seat, actor.mode, now);
  }

  function syncMissions(missions, now) {
    const incoming = Array.isArray(missions) ? missions : [];
    const fresh = new Map();
    for (const mission of incoming.slice(0, 8)) {
      if (!mission || typeof mission.id !== 'string' || !mission.id) continue;
      let current = state.missions.get(mission.id);
      if (state.done.has(mission.id)) {
        // A delivered mission stays in the map while its real record remains,
        // so switching floors never replays the same handoff.
        if (current) fresh.set(mission.id, current);
        continue;
      }
      if (!current) {
        current = { ...mission, phase: 'new' };
        state.missions.set(mission.id, current);
      }
      fresh.set(mission.id, current);
    }
    for (const [id, mission] of state.missions) {
      if (fresh.has(id)) continue;
      state.missions.delete(id);
      for (const courier of state.couriers.slice()) {
        if (courier.missionId === id) removeCourier(courier);
      }
      if (mission.kind === 'approval') hideApproval();
    }
    for (const actor of state.actors) {
      const trip = state.missions.get(actor.missionId);
      const receivingHere = [...fresh.values()].some(m => m.kind === 'handoff' && m.toAgent === actor.id && m.phase !== 'delivered');
      const away = [...fresh.values()].find(m => m.fromAgent === actor.id &&
        ['transit','arriving','waiting'].includes(m.phase) &&
        (m.kind === 'approval' || !receivingHere && now - m.departedAt <= 3200));
      if (away || actor.away || actor.missionId && (!trip || !['departing','boarding'].includes(trip.phase))) {
        actor.path = [];
        actor.arrival = null;
        actor.boardingAt = 0;
        actor.away = Boolean(away);
        actor.el.classList.toggle('is-away', actor.away);
        actor.el.classList.remove('is-walking');
        actor.missionId = away?.id || null;
        if (!away) returnHome(actor, now);
      } else if (trip?.phase === 'boarding' && !actor.boardingAt) {
        actor.boardingAt = now + 900;
      }
    }
    for (const mission of fresh.values()) advanceMission(mission, now);
    if (state.approvalEl) {
      const waiting = [...state.missions.values()]
        .some((row) => row.kind === 'approval' && row.phase === 'waiting');
      state.approvalEl.hidden = !waiting;
    }
  }

  function receiving(actor) {
    return state.couriers.some(c => {
      const trip = state.missions.get(c.missionId);
      return trip?.kind === 'handoff' && trip.toAgent === actor.id;
    });
  }

  function step(actor, dt, now) {
    if(grab?.active&&grab.actor===actor)return;
    if (actor.bubbleUntil && now > actor.bubbleUntil) {
      actor.bubble.hidden = true;
      actor.bubbleUntil = 0;
    }
    if (actor.receiveUntil && now >= actor.receiveUntil) {
      actor.receiveUntil = 0;
      actor.el.classList.remove('is-receiving');
    }
    if (actor.removeAt && now >= actor.removeAt) {
      removeCourier(actor);
      return;
    }
    if (actor.boardingAt && now >= actor.boardingAt) {
      actor.boardingAt = 0;
      actor.away = true;
      actor.el.classList.add('is-away');
      const mission = state.missions.get(actor.missionId);
      if (mission) {
        mission.phase = 'transit';
        mission.departedAt = now;
      }
      actor.path = [];
      return;
    }
    if (actor.away) return;
    if (actor.courier) {
      const mission = state.missions.get(actor.missionId);
      if (mission && (mission.phase === 'waiting' || mission.phase === 'delivered')) return;
    }
    if (actor.path.length) {
      const next = actor.path[0];
      const dx = next.x - actor.tile.x;
      const dy = next.y - actor.tile.y;
      const distance = Math.hypot(dx, dy);
      const travel = personalitySpec(actor.char.personality).speed * (.8+actor.personality.activity/200) * dt;
      if (distance <= travel) {
        actor.tile = { x: next.x, y: next.y };
        actor.path.shift();
      } else {
        actor.tile.x += (dx / distance) * travel;
        actor.tile.y += (dy / distance) * travel;
      }
      actor.el.dataset.facing = facingFor(dx, dy);
      place(actor);
      if (!actor.path.length) arrived(actor, now);
      return;
    }
    if (now < actor.next) return;
    if (receiving(actor)) return;
    if (!state.staged) {
      actor.next = now + 3800;
      return;
    }
    if (actor.mode !== 'idle') {
      actor.next = now + 2600;
      return;
    }
    const spot = idleSpot(actor.char, Math.floor((now + actor.seed) / 1000));
    const point = spotPoint(state.plan, spot, actor.char);
    actor.next = now + 6500-actor.personality.activity*35;
    const path = pathBetween(state.plan, actor.tile, point, blockedFor(actor));
    if (!path || !path.length) return;
    actor.path = path;
    actor.arrival = 'idle';
    actor.idleAction = ['rest','coffee'].includes(spot)?'rest':spot==='desk'?'sit':spot==='meeting'?'meeting':'idle';
    if(actor.idleAction==='rest')speak(actor,'rest',now);
    actor.el.classList.add('is-walking');
  }

  function tick(now) {
    state.raf = requestAnimationFrame(tick);
    grabTick(now);
    for(const actor of [...state.actors,...state.couriers])if(actor.bubbleUntil&&now>actor.bubbleUntil){actor.bubble.hidden=true;actor.bubbleUntil=0;}
    if (!state.visible || state.paused || document.hidden || !state.plan) {
      state.last = now;
      return;
    }
    if (now - state.lastFrame < (state.lowSpec?70:1000/30)) return;
    state.lastFrame = now;
    const dt = state.last ? Math.min(0.12, (now - state.last) / 1000) : 0;
    state.last = now;
    if (dt <= 0) return;
    for (const actor of state.actors) { step(actor, dt, now); animateActor(actor, now); }
    if (state.staged) {
      pets?.tick(now,dt,state.actors,state.lowSpec);
      for (const courier of state.couriers.slice()) { step(courier, dt, now); animateActor(courier, now); }
      for (const mission of state.missions.values()) advanceMission(mission, now);
    }
    if (now - state.talkTick > 2400) {
      state.talkTick = now;
      maybeTalk(now);
    }
  }

  function show({ floorId, characters, statuses, missions = [] }) {
    const plan = floorPlan(floorId);
    if (!plan) return;
    const now = performance.now();
    const ids = characters.map((row) => row.id).join('|');
    const previous = state.characters.map((row) => row.id).join('|');
    if (state.floorId !== floorId) {
      rebuild(floorId, plan, characters, statuses);
    } else if (ids !== previous) {
      buildActors(characters, statuses, now);
    } else {
      state.statuses = statuses;
      for (const actor of state.actors) applyStatus(actor, statuses[actor.id], now);
    }
    syncMissions(missions, now);
    // API refreshes and floor changes must paint even while animation is paused.
    for (const actor of [...state.actors,...state.couriers]) animateActor(actor, now);
  }

  function setVisible(value) {
    menu.hidden=true;
    if(!value)releaseGrab('cancel');
    state.visible = Boolean(value);
    state.last = 0;
    root.dataset.inactive = state.visible ? 'false' : 'true';
  }

  function setPaused(value) {
    if(value)releaseGrab('cancel');
    state.paused = Boolean(value);
    root.dataset.paused = state.paused ? 'true' : 'false';
  }

  function setStaged(value) {
    state.staged = Boolean(value);
    root.dataset.staged = state.staged ? 'true' : 'false';
    if (!state.staged) {
      for (const actor of state.actors) {
        actor.bubble.hidden = true;
        actor.bubbleUntil = 0;
      }
      for (const courier of state.couriers.slice()) removeCourier(courier);
    }
  }

  function setLowSpec(value) {
    state.lowSpec = Boolean(value);
    root.classList.toggle('is-low-spec', state.lowSpec);
  }

  function setReducedMotion(value) {
    state.reduced = Boolean(value);
    root.classList.toggle('is-reduced-motion', state.reduced);
  }

  function centerActor(actor) {
    const scale=Number(root.style.getPropertyValue('--pixel-scale')) || 1;
    camera.x=(224-(actor.tile.x+0.5)*16)*scale;
    camera.y=(120-(actor.tile.y+1)*16)*scale;
    root.style.setProperty('--pan-x',`${camera.x}px`);root.style.setProperty('--pan-y',`${camera.y}px`);
  }
  function centerSelected(){const actor=state.actors.find(a=>a.id===state.selected);if(actor)centerActor(actor);}
  function fitPixelMap() {
    if (!state.plan?.pixelArt) { root.style.height = ''; root.style.paddingTop = ''; return; }
    const heightFit=Math.floor(Math.max(272,window.innerHeight-160)/272);
    const fit = Math.max(1, Math.min(4, heightFit, Math.floor((root.clientWidth - 4) / 448)));
    const scale = camera.zoom || fit;
    root.style.setProperty('--pixel-scale', scale);
    root.style.height = `${272 * fit + 4}px`;
    root.style.paddingTop = `${32 * scale}px`;
    if(camera.follow)centerSelected();
  }
  function setCamera(action) {
    const scale=Number(root.style.getPropertyValue('--pixel-scale')) || 1;
    if(action==='in')camera.zoom=Math.min(5,scale+1);
    if(action==='out')camera.zoom=Math.max(1,scale-1);
    if(action==='follow')camera.follow=!camera.follow;
    if(action==='fit'){camera.zoom=null;camera.x=0;camera.y=0;}
    root.style.setProperty('--pan-x',`${camera.x}px`);root.style.setProperty('--pan-y',`${camera.y}px`);
    fitPixelMap();
  }
  root.addEventListener('pointerdown',event=>{
    menu.hidden=true;
    if(grab?.active&&grab.pointerId===null){releaseGrab();return;}
    if(event.button!==0||grab)return;
    const target=event.target.closest('.actor');
    if(target){
      const actor=state.actors.find(a=>a.el===target);
      if(!actor||actor.away||performance.now()<(actor.grabAfter||0))return;
      grab={actor,pointerId:event.pointerId,startX:event.clientX,startY:event.clientY,origin:{...actor.tile},point:{...actor.tile},active:false};
      root.setPointerCapture(event.pointerId);return;
    }
    drag={x:event.clientX,y:event.clientY,baseX:camera.x,baseY:camera.y};root.setPointerCapture(event.pointerId);
  }, {signal: controls.signal});
  root.addEventListener('pointermove',event=>{
    if(grab&&(grab.pointerId===null||event.pointerId===grab.pointerId)){
      if(!grab.active&&Math.hypot(event.clientX-grab.startX,event.clientY-grab.startY)<7)return;
      const actor=grab.actor;
      if(!grab.active){grab.active=true;grab.started=performance.now();grab.roll=Math.random();actor.suppressClickUntil=Infinity;actor.el.classList.add('is-grabbed');actor.el.dataset.held='true';speak(actor,'grab',grab.started);}
      const rect=root.querySelector('.stage').getBoundingClientRect(),scale=rect.width/448;
      grab.point={x:(event.clientX-rect.left)/scale/16-.5,y:(event.clientY-rect.top)/scale/16};
      actor.tile={x:Math.max(.5,Math.min(26.5,grab.point.x)),y:Math.max(2,Math.min(14,grab.point.y))};
      place(actor);actor.el.style.zIndex='6000';event.preventDefault();return;
    }
    if(!drag)return;
    camera.x=drag.baseX+event.clientX-drag.x;camera.y=drag.baseY+event.clientY-drag.y;
    root.style.setProperty('--pan-x',`${camera.x}px`);root.style.setProperty('--pan-y',`${camera.y}px`);
  }, {signal: controls.signal});
  root.addEventListener('pointerup',()=>{if(grab&&!grab.active){const actor=grab.actor;releaseGrab();speak(actor,'click',performance.now());select(actor.id);actor.suppressClickUntil=performance.now()+350;}else releaseGrab();drag=null;}, {signal: controls.signal});
  root.addEventListener('pointercancel',()=>{releaseGrab('cancel');drag=null;}, {signal: controls.signal});
  root.addEventListener('lostpointercapture',()=>{releaseGrab('cancel');drag=null;},{signal:controls.signal});
  window.addEventListener('blur',()=>{releaseGrab('cancel');drag=null;},{signal:controls.signal});
  root.addEventListener('keydown',event=>{if(event.key==='Escape')releaseGrab('cancel');},{signal:controls.signal});
  root.addEventListener('contextmenu',event=>{
    const actor=state.actors.find(a=>a.el===event.target.closest('.actor'));if(!actor)return;
    event.preventDefault();menu.replaceChildren();const name=element('strong','',actor.char.name+' · '+actor.char.team);menu.append(name);
    for(const [action,label] of [['grab','잡기 · 화면 상호작용'],['talk','대화하기'],['move','위치 추적'],['handoff','실제 인계 기록 보기'],['detail','상세 보기']]){
      const button=element('button','',label);button.type='button';button.setAttribute('role','menuitem');button.addEventListener('click',()=>command(actor.id,action));menu.append(button);
    }
    menu.hidden=false;menu.style.left=`${Math.max(4,Math.min(event.clientX,innerWidth-220))}px`;menu.style.top=`${Math.max(4,Math.min(event.clientY,innerHeight-245))}px`;
  },{signal:controls.signal});
  document.addEventListener('pointerdown',event=>{if(!menu.contains(event.target))menu.hidden=true;},{signal:controls.signal});
  document.addEventListener('keydown',event=>{if(event.key==='Escape'){menu.hidden=true;releaseGrab('cancel');}},{signal:controls.signal});
  const resize = new ResizeObserver(fitPixelMap);
  resize.observe(root);
  const onVisibility = () => {
    if(document.hidden)releaseGrab('cancel');
    state.last = 0;
  };
  document.addEventListener('visibilitychange', onVisibility);
  state.raf = requestAnimationFrame(tick);

  return {
    command,
    reply(id, text) {
      const actor = state.actors.find(a => a.id === id && !a.away);
      if (actor) showBubble(actor, text, performance.now(), 4800);
    },
    setCamera,
    setMascots(value){petsEnabled=Boolean(value);pets?.setVisible(petsEnabled);},
    show,
    select,
    setVisible,
    setPaused,
    setStaged,
    setLowSpec,
    setReducedMotion,
    destroy() {
      releaseGrab('cancel');
      controls.abort();
      menu.remove();
      resize.disconnect();
      cancelAnimationFrame(state.raf);
      document.removeEventListener('visibilitychange', onVisibility);
      root.textContent = '';
    }
  };
}
