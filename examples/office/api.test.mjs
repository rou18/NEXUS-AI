import test from 'node:test';
import assert from 'node:assert/strict';
import { NexusClient } from './api.mjs';

const fakeFetch = (fixture) => async () => ({
  ok: true,
  json: async () => fixture,
});

const fakeErrorFetch = async () => ({
  ok: false,
  json: async () => ({ error: 'Failed' }),
});

const statusFixture = {
  stopped: false,
  tasks: 1,
  jobs: 2,
};

const agentsFixture = {
  agents: [{ id: 'agent1' }],
};

const eventsFixture = {
  events: [{ seq: 1 }],
  next_cursor: 1,
  has_more: false,
};

const eventsGapFixture = {
  events: [{ seq: 3 }],
  next_cursor: 3,
  has_more: false,
};

test('getStatus should return status', async () => {
  const client = new NexusClient(fakeFetch(statusFixture));
  const status = await client.getStatus();
  assert.deepStrictEqual(status, statusFixture);
});

test('getAgents should return agents', async () => {
  const client = new NexusClient(fakeFetch(agentsFixture));
  const agents = await client.getAgents();
  assert.deepStrictEqual(agents, agentsFixture);
});

test('getEvents should return events', async () => {
  const client = new NexusClient(fakeFetch(eventsFixture));
  const events = await client.getEvents();
  assert.deepStrictEqual(events, eventsFixture);
});

test('getEvents should throw on sequence gap', async () => {
  const client = new NexusClient(fakeFetch(eventsGapFixture));
  await assert.rejects(() => client.getEvents(), /sequence gap/i);
  assert.strictEqual(client.lastCursor, 0);
});

test('getEvents should handle error response', async () => {
  const client = new NexusClient(fakeErrorFetch);
  await assert.rejects(() => client.getEvents(), /Failed to get events/i);
  assert.strictEqual(client.lastCursor, 0);
});

test('getEvents should reconnect with saved cursor', async () => {
  const client = new NexusClient(fakeFetch(eventsFixture));
  await client.getEvents();
  assert.strictEqual(client.lastCursor, 1);

  const client2 = new NexusClient(fakeFetch(eventsFixture));
  await client2.getEvents();
  assert.strictEqual(client2.lastCursor, 1);
});
