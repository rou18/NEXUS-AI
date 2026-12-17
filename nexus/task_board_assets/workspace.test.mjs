import test from 'node:test';
import assert from 'node:assert/strict';
import {
  stageCounts, stageLine, approvalAlerts, blockerRows, queueRows,
  handoffRows, employeeWork
} from './workspace.mjs';

const OFFICE = {
  available: true,
  live: {
    stages: { '대기': 1, '진행': 2, '검수': 1, '차단': 1, '완료': 3 },
    tasks: [
      { id: 't1', title: '블로그', stage: '차단', owner: 'T3-3',
        blocked_reason: '출처 인용 누락', next_action: '인용을 보강하세요' }
    ],
    approvals: { rows: [
      { id: 'a1', task: 't1', kind: 'blog_publish', owner: 'T3-3', status: '승인 대기', expires: Date.now() / 1000 + 600 },
      { id: 'a2', task: 't2', kind: 'x', owner: null, status: '승인 완료', expires: 0 }
    ] },
    queue: [
      { task: 't1', step: 'write', owner: 'T3-3', status: 'PENDING', position: 1,
        blocked_by: ['research'], start_hint: '선행 단계 대기: research', priority: 'user' }
    ],
    handoffs: [
      { task_id: 't1', from_team: 'T3', to_team: 'T4', status: 'ACCEPTED', purpose: '검수', updated_at: 10 },
      { task_id: 't2', from_agent: 'T2-1', to_agent: 'T4-1', status: 'DONE', updated_at: 20 }
    ],
    diagnosis: { tasks: [
      { task: 't1', title: '블로그', stage: '차단', cause: 'blocked',
        label: '차단 — 사람 재개 필요', reason: '출처 인용 누락',
        next_action: '인용을 보강하세요', owner: 'T3-3' }
    ] },
    agents: [{ id: 'T3-3', current: { task: 't1', purpose: '원고 작성' } }]
  }
};

test('stage counts and line come only from the snapshot', () => {
  assert.deepEqual(stageCounts(OFFICE), { '대기': 1, '진행': 2, '검수': 1, '차단': 1, '완료': 3 });
  assert.equal(stageLine(OFFICE), '대기 1 · 진행 2 · 검수 1 · 차단 1 · 완료 3');
  assert.deepEqual(stageCounts({ available: false }), { '대기': 0, '진행': 0, '검수': 0, '차단': 0, '완료': 0 });
});

test('only pending approvals raise an alert and used rows are ignored', () => {
  const rows = approvalAlerts(OFFICE);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].owner, 'T3-3');
  assert.ok(rows[0].remaining > 500 && rows[0].remaining <= 600);
  assert.deepEqual(approvalAlerts({ available: false }), []);
});

test('blockers keep the stored reason and required action', () => {
  const rows = blockerRows(OFFICE);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].reason, '출처 인용 누락');
  assert.equal(rows[0].action, '인용을 보강하세요');
});

test('queue exposes the real rank and dependency hint, never an invented ETA', () => {
  const rows = queueRows(OFFICE);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].position, 1);
  assert.deepEqual(rows[0].blockedBy, ['research']);
  assert.match(rows[0].hint, /선행 단계/);
  assert.equal(rows[0].eta, undefined);
});

test('handoffs are team or person records sorted by updated time', () => {
  const rows = handoffRows(OFFICE);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].from, 'T2-1');
  assert.equal(rows[1].from, 'T3');
  assert.equal(rows[1].task, 't1');
});

test('employee work joins exact owner records and never borrows team-level rows', () => {
  const work = employeeWork({ id: 'T3-3' }, OFFICE);
  assert.equal(work.stage, '차단');
  assert.equal(work.blocker.reason, '출처 인용 누락');
  assert.equal(work.queue.position, 1);
  assert.equal(work.approvals.length, 1);
  assert.equal(work.handoffs.length, 0);
  assert.deepEqual(employeeWork({ id: 'T2-1' }, OFFICE).approvals, []);
  assert.equal(employeeWork({ id: 'T9-9' }, { available: false }).line, '상태 API 연결 후 확인할 수 있어요.');
});
