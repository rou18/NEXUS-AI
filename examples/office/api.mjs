export class NexusClient {
  constructor(fetch) {
    this.fetch = fetch;
    this.lastCursor = 0;
  }

  async getStatus() {
    const response = await this.fetch('/v1/status');
    if (!response.ok) {
      throw new Error('Failed to get status');
    }
    return response.json();
  }

  async getAgents() {
    const response = await this.fetch('/v1/agents');
    if (!response.ok) {
      throw new Error('Failed to get agents');
    }
    return response.json();
  }

  async getEvents() {
    const response = await this.fetch(`/v1/events?after=${this.lastCursor}&limit=100`);
    if (!response.ok) {
      throw new Error('Failed to get events');
    }
    const { events, next_cursor, has_more } = await response.json();

    if (events.length === 0) {
      return { events, next_cursor, has_more };
    }

    let expectedSeq = this.lastCursor + 1;
    for (const event of events) {
      if (event.seq !== expectedSeq) {
        throw new Error('Sequence gap detected');
      }
      expectedSeq++;
    }

    this.lastCursor = next_cursor;
    return { events, next_cursor, has_more };
  }
}
