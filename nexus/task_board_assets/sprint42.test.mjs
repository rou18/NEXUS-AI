import test from 'node:test';
import assert from 'node:assert/strict';
import { replyTo,workFacts,employeeRecords } from './employee-panel.mjs';
import { handoffMissions, approvalMissions } from './tower.mjs';
import { approvalAlerts } from './workspace.mjs';

const person={id:'T2-1',name:'서준',team:'개발팀',teamId:'T2',role:'개발',floorLevel:2,seatLabel:'2번 책상'};
const office={available:true,live:{
  agents:[{id:person.id,current:{task_id:'own',purpose:'화면 검사'},last_activity:{task:'old'}}],
  tasks:[{id:'other',title:'다른 사람',revision:7},{id:'own',stage:'검수',title:'업무 보드',revision:2,qa:'FAIL'},{id:'old',qa:'PASS'}],
  teams:{T2:{verified_lessons:3}},errors:[{task:'own',reason:'연결 실패'}],
  handoffs:[{id:'h1',task_id:'own',from_team:'T2',to_team:'T4',status:'PENDING'}],
  approvals:{rows:[{id:'a1',task:'own',owner:'T2-1',status:'승인 대기',awaiting_human:false}]}
}};
test('answers join employee task IDs and keep team experience separate',()=>{
  const saved=JSON.stringify(office);
  assert.equal(replyTo(person,office,'지금 뭐 해요?'),'검수 · 화면 검사 · 업무 보드');
  assert.match(replyTo(person,office,'검수 결과는?'),/QA 실패.*재작업 2차.*QA 통과/);
  assert.doesNotMatch(workFacts(person,office).facts.join(''),/7차/);
  assert.match(replyTo(person,office,'경험'),/팀에서 검증한 경험 3건/);
  assert.match(replyTo(person,office,'인계'),/없어요/);
  assert.match(replyTo(person,null,'지금 뭐 해요?'),/연결/);
  assert.match(replyTo(person,null,'누구세요?'),/서준/);
  assert.ok(employeeRecords(person,office).some(r=>r.kind==='오류'));
  assert.equal(JSON.stringify(office),saved);
});
test('one stored handoff keeps its identity across status updates',()=>{
  const updated={...office.live.handoffs[0],updated_at:12,status:'COMPLETED'};
  assert.equal(handoffMissions(office)[0].id,handoffMissions({available:true,live:{handoffs:[updated]}})[0].id);
  assert.equal(handoffMissions(office)[0].scope,'team');
  assert.deepEqual(approvalMissions(office.live.approvals,[person]),[]);
  assert.deepEqual(approvalAlerts(office),[]);
});
