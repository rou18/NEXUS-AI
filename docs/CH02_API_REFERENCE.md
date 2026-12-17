# NEXUS browser client development reference

This describes the existing backend, not authorization or proof of live connectivity.

Client interface for this step: export class NexusClient with constructor(fetch), getStatus(), getAgents(), getEvents(), and lastCursor initially 0. Trusted acceptance tests check this interface in the isolated container.

- Use browser-compatible ESM exports. No node:fetch or node-fetch module exists in this project. Accept a fetch function as an argument and use it for every request.
- GET /v1/status returns an object with stopped, tasks, jobs. It has no ready/connected status flag. HTTP response.ok determines request success.
- GET /v1/agents returns {agents:[...]}. No cursor query is accepted on this endpoint.
- GET /v1/events?after=0&limit=100 returns {events:[{seq:1,...}],next_cursor:1,has_more:false}. Events are ordered by seq. Use after, not cursor. Do not POST to events.
- Keep the last accepted next_cursor across failures and reconnects. Detect missing sequence numbers when reading the unfiltered global stream. Never silently call a gap complete. Do not advance the cursor on a failed response.
- For this client, reject getEvents on a sequence gap. Check EVERY event against the expected next integer before updating lastCursor. For example, after accepting seq 1, a page starting at seq 3 must reject and keep lastCursor at 1. The next request must still use after=1.
- The running previous sequence starts at the saved cursor, NOT cursor+1. Compare each event to previous+1, then advance the temporary previous value. Starting at cursor+1 incorrectly rejects the first valid event. Commit the cursor only after validating the entire page.
- Never assign this.lastCursor inside the event loop. If a page contains seq 2 then seq 4 after saved cursor 1, reject and keep saved cursor 1, not 2. A later valid page [2,3] must succeed from after=1.
- A later poll from the saved cursor is a reconnect. Polling is explicit; constructors start no requests or timers. Report unknown/error when a request fails.
- Authentication belongs to a trusted same-origin server, which is not implemented yet. Do not embed keys or control tokens. No CORS bypass. Injected fixture tests prove client behavior only, never live server connectivity.
- Tests are ESM: import test from 'node:test'; import assert from 'node:assert/strict'; import the actual exported client from './api.mjs'. Use async fake fetch returning {ok:true,json:async()=>fixture}. Cover routes, saved cursor on reconnect, gaps and HTTP errors. Do not duplicate the implementation in tests.
- Error tests MUST use await assert.rejects(...) and check that the cursor is unchanged. A try/catch with assertions only in catch passes incorrectly if no error occurs. Include a two-request test: valid seq 1, then missing seq 2 (receive seq 3).
- Use a RegExp or object as the second argument: await assert.rejects(() => client.getEvents(), /sequence gap/i). A plain string is a diagnostic message, not an expected error matcher, and can trigger ERR_AMBIGUOUS_ARGUMENT. Reconnect fixtures must return successive pages, not repeat the same events on every request.

Source: docs/API.md and nexus/api.py. Existing approval checks remain unchanged.
