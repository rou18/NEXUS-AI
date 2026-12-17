// Trusted CH02 acceptance, injected only into the isolated test snapshot.
import test from 'node:test';
import assert from 'node:assert/strict';
import { NexusClient } from './office/api.mjs';

test('accepted API routes use injected transport', async () => {
  const urls = [];
  const client = new NexusClient(async url => {
    urls.push(url);
    return { ok: true, json: async () => ({ source: url }) };
  });
  assert.deepEqual(await client.getStatus(), { source: '/v1/status' });
  assert.deepEqual(await client.getAgents(), { source: '/v1/agents' });
  assert.deepEqual(urls, ['/v1/status', '/v1/agents']);
});

test('accepted cursor survives HTTP failure and gaps, including inside a page', async () => {
  const urls = [];
  const page = seqs => ({ ok: true, json: async () => ({
    events: seqs.map(seq => ({ seq })), next_cursor: seqs.at(-1), has_more: false
  }) });
  const responses = [page([1]), { ok: false, status: 503 }, page([3]), page([2, 4]), page([2, 3])];
  const client = new NexusClient(async url => { urls.push(url); return responses.shift(); });
  await client.getEvents();
  assert.equal(client.lastCursor, 1, 'valid first page must advance to 1');
  for (const reason of ['HTTP error', 'first event gap', 'gap inside page']) {
    await assert.rejects(() => client.getEvents());
    assert.equal(client.lastCursor, 1, `${reason} must preserve the last accepted cursor`);
  }
  await client.getEvents();
  assert.equal(client.lastCursor, 3);
  assert.deepEqual(urls, ['/v1/events?after=0&limit=100', ...Array(4).fill('/v1/events?after=1&limit=100')]);
});
