import test from 'node:test';
import assert from 'node:assert/strict';
import {OFFLINE_ROSTER} from './roster.mjs';
import {buildCharacters,floorPlan,pathBetween} from './tower.mjs';
import {personalityFor,dialogueFor,holdPhase,safeLanding} from './personality.mjs';
test('37 fixed personality profiles preserve the original major trait and bounded local behavior',()=>{
 const ids=new Set();for(const c of buildCharacters(OFFLINE_ROSTER)){
  const p=personalityFor(c.id,c.personality);ids.add(p.id);assert.equal(p.primary,c.personality);
  assert.deepEqual(p,personalityFor(c.id,c.personality));
  for(const field of ['social','activity','patience','playfulness'])assert.ok(p[field]>=0&&p[field]<=100);
  assert.ok(p.resistance>=0&&p.resistance<=1&&p.maxHoldMs>=3000&&p.maxHoldMs<=10000);
  for(const event of ['click','talk','grab','drop','warn','escape','rest','complete']){
   assert.ok(dialogueFor(p,event,0));assert.notEqual(dialogueFor(p,event,0),dialogueFor(p,event,1));
  }
 }assert.equal(ids.size,37);
});
test('one resistance choice gives a warning, escape, maximum release and cooldown-compatible deadline',()=>{
 const p=personalityFor('T2-2','꼼꼼함');
 assert.equal(holdPhase(p,0,0),'hold');assert.equal(holdPhase(p,p.resistAfterMs,0),'warn');
 assert.equal(holdPhase(p,p.resistAfterMs+650,0),'escape');
 assert.equal(holdPhase(p,p.maxHoldMs,1),'release');
 assert.equal(holdPhase(p,p.resistAfterMs+650,1),'hold');
});
test('unsafe drops land in the reachable component, avoid furniture and employees, never alter plans',()=>{
 for(const floor of ['F1','F2','F3','F4','F5','F6','F7']){
  const plan=floorPlan(floor),origin=plan.waypoints.corridor,old=[...plan.walkable];
  for(const point of [{x:-100,y:-50},{x:500,y:30},{x:2,y:2}]){
   const land=safeLanding(plan,point,origin,[origin]);assert.ok(plan.walkable.has(`${land.x},${land.y}`));
   assert.notDeepEqual(land,origin);assert.ok(pathBetween(plan,origin,land));
  }assert.deepEqual([...plan.walkable],old);
 }
});
