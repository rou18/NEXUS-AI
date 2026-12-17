// office/scene.test.mjs

import test from 'node:test';
import assert from 'node:assert/strict';
import { layoutAgents, selectAgent, controlRequest } from './scene.mjs';

// Test for layoutAgents with empty agents array
test('layoutAgents with empty agents array', () => {
  const agents = [];
  const result = layoutAgents(agents);
  assert.deepStrictEqual(result, []);
});

// Test for layoutAgents with populated agents array
const agentsFixture = [
  { id: '1', role: 'Manager', status: 'active' },
  { id: '2', role: 'Developer', status: 'inactive' }
];
test('layoutAgents with populated agents array', () => {
  const result = layoutAgents(agentsFixture);
  assert.deepStrictEqual(result, [
    { id: '1', role: 'Manager', status: 'active', x: 40, y: 70 },
    { id: '2', role: 'Developer', status: 'inactive', x: 200, y: 70 }
  ]);
});

// Test for selectAgent with known ID
const agentFixture = { id: '1', role: 'Manager', status: 'active' };
test('selectAgent with known ID', () => {
  const agents = [agentFixture];
  const result = selectAgent(agents, '1');
  assert.deepStrictEqual(result, agentFixture);
});

// Test for selectAgent with unknown ID
test('selectAgent with unknown ID', () => {
  const agents = [agentFixture];
  const result = selectAgent(agents, '2');
  assert.strictEqual(result, null);
});

// Test for controlRequest with create action
const createData = { goal: 'New Task' };
test('controlRequest with create action', () => {
  const result = controlRequest('create', createData);
  assert.deepStrictEqual(result, { path: '/v1/tasks', body: { goal: 'New Task' } });
});

// Test for controlRequest with stop action
test('controlRequest with stop action', () => {
  const result = controlRequest('stop');
  assert.deepStrictEqual(result, { path: '/v1/stop', body: {} });
});

// Test for controlRequest with resume action
const resumeData = { id: '1' };
test('controlRequest with resume action', () => {
  const result = controlRequest('resume', resumeData);
  assert.deepStrictEqual(result, { path: '/v1/tasks/1/resume', body: {} });
});

// Test for controlRequest with approve action
const approveData = { id: '1', hash: 'abc123' };
test('controlRequest with approve action', () => {
  const result = controlRequest('approve', approveData);
  assert.deepStrictEqual(result, { path: '/v1/approvals/1', body: { hash: 'abc123' } });
});

// Test for controlRequest with unsupported action
test('controlRequest with unsupported action', () => {
  assert.throws(() => controlRequest('unknown'), /Unsupported action/);
});

// Test for controlRequest with missing required fields
const missingGoalData = {};
test('controlRequest with missing required goal field', () => {
  assert.throws(() => controlRequest('create', missingGoalData), /Goal is required for create action/);
});

const missingIdData = {};
test('controlRequest with missing required id field', () => {
  assert.throws(() => controlRequest('resume', missingIdData), /ID is required for resume action/);
});

const missingHashData = { id: '1' };
test('controlRequest with missing required hash field', () => {
  assert.throws(() => controlRequest('approve', missingHashData), /ID and hash are required for approve action/);
});