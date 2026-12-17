import test from 'node:test';
import assert from 'node:assert/strict';
import { layoutAgents, selectAgent, controlRequest } from './office/scene.mjs';

test('layout preserves real IDs without inventing disconnected agents', () => {
  assert.deepEqual(layoutAgents([]), []);
  const agents = [{id:'worker',role:'worker',status:'idle'}, {id:'critic',role:'critic',status:'active'}];
  const before = structuredClone(agents), layout = layoutAgents(agents);
  assert.deepEqual(layout.map(a=>a.id), ['worker','critic']);
  assert.deepEqual(agents, before);
  for (const a of layout) assert.ok(Number.isFinite(a.x) && Number.isFinite(a.y));
  assert.notDeepEqual([layout[0].x, layout[0].y], [layout[1].x, layout[1].y]);
  assert.equal(selectAgent(agents,'critic').id, 'critic');
  assert.equal(selectAgent(agents,'missing'), null);
  assert.equal(selectAgent([], 'worker'), null);
});

test('controls map to real backend paths; unsupported or incomplete actions reject', () => {
  assert.deepEqual(controlRequest('create',{goal:'new task'}), {path:'/v1/tasks',body:{goal:'new task'}});
  assert.deepEqual(controlRequest('stop'), {path:'/v1/stop',body:{}});
  assert.deepEqual(controlRequest('resume',{id:'a/b'}), {path:'/v1/tasks/a%2Fb/resume',body:{}});
  const hash='a'.repeat(64);
  assert.deepEqual(controlRequest('approve',{id:'approval1',hash}), {path:'/v1/approvals/approval1',body:{hash}});
  for (const [action,data] of [['create',{}],['resume',{}],['approve',{id:'a'}],['priority',{}],['reassign',{}]]) {
    assert.throws(()=>controlRequest(action,data));
  }
});
