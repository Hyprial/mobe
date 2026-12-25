import { describe, expect, it } from 'vitest';
import { SubscriptionDecoder } from '@/client/subscription';

const open = { type: 'reset', reason: 'open', seq: 1, epoch: 'e1', phase: 'serving' };
const history = { type: 'history', seq: 2, epoch: 'e1', phase: 'serving', conversationId: 'g.example', version: '版本二' };
const catalog = { type: 'catalog', seq: 3, epoch: 'e1', phase: 'reconciled' };
const agents = { type: 'agents', seq: 2, epoch: 'e1', phase: 'serving' };
const groups = { ...agents, type: 'groups' };
const encode = (text: string) => new TextEncoder().encode(text);
const frame = <T extends { type: string }>(event: T) => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`;

function started(documentId = history.conversationId) {
  const decoder = new SubscriptionDecoder(documentId);
  expect([...decoder.push(encode(frame(open)))]).toEqual([open]);
  return decoder;
}

describe('daemon subscription framing', () => {
  it('delivers complete notices before EOF at every byte boundary, including CRLF and UTF-8 splits', () => {
    const bytes = encode(frame(open) + (': ping\n\n' + frame(history)).replaceAll('\n', '\r\n') + frame(catalog));
    for (let cut = 0; cut <= bytes.length; cut++) {
      const decoder = new SubscriptionDecoder(history.conversationId);
      const events = [...decoder.push(bytes.subarray(0, cut)), ...decoder.push(bytes.subarray(cut))];
      expect(events).toEqual([open, null, history, catalog]);
      decoder.finish();
    }
  });

  it('requires reset(open) on each connection and rejects a conversation event on a catalog-only stream', () => {
    for (const event of [{ ...history, seq: 1 }, { ...open, reason: 'overflow' }, { ...open, seq: 2 }]) {
      expect(() => [...new SubscriptionDecoder(history.conversationId).push(encode(frame(event)))]).toThrow();
    }
    const decoder = new SubscriptionDecoder();
    expect(() => [...decoder.push(encode(frame(open) + frame(history)))]).toThrow();
  });

  it.each(['gap', 'overflow', 'resync', 'expiry'])('accepts a %s reset without inventing a cursor', reason => {
    const event = { ...open, seq: 2, reason };
    expect([...started().push(encode(frame(event)))]).toEqual([event]);
  });

  it.each([
    { ...history, seq: 1 }, { ...history, seq: 3 }, { ...history, seq: '2' },
    { ...history, phase: 'ready' }, { ...history, epoch: '' }, { ...history, version: '' },
    { ...history, conversationId: 'g.other' }, { ...history, message: 'unexpected' },
    { ...catalog, seq: 2, version: 'v1' }, { ...open, seq: 2 }, { ...open, seq: 2, reason: 'other' },
    { ...history, type: 'other' },
  ])('refuses out-of-sequence, out-of-scope and malformed event %#', event => {
    expect(() => [...started().push(encode(frame(event)))]).toThrow();
  });

  it.each([agents, groups])('decodes the $type hint of exactly four fields on any scope', hint => {
    expect([...started().push(encode(frame(hint)))]).toEqual([hint]);
    const catalogOnly = new SubscriptionDecoder();
    expect([...catalogOnly.push(encode(frame(open) + frame(hint)))]).toEqual([open, hint]);
  });

  it.each([
    { ...agents, actor: 'agent:a' }, { ...agents, seq: 1 }, { ...agents, seq: 3 }, { ...agents, phase: 'ready' },
    { ...groups, conversationId: 'g.example' }, { ...groups, seq: 1 },
  ])('refuses a hint with extra fields or out of sequence %#', event => {
    expect(() => [...started().push(encode(frame(event)))]).toThrow();
  });

  it('does not report liveness for an unfinished heartbeat or accept truncated data', () => {
    const decoder = started();
    expect([...decoder.push(encode(': ping\n'))]).toEqual([]);
    expect(() => decoder.finish()).toThrow();
    const partial = started();
    expect([...partial.push(encode(frame(history).slice(0, -1)))]).toEqual([]);
    expect(() => partial.finish()).toThrow();
  });

  it('rejects mismatched event names, extra lines, malformed JSON and invalid UTF-8 without leaking data', () => {
    const wire = frame(history);
    const invalid = encode(wire);
    invalid[invalid.indexOf(0xe7)] = 0xff;
    for (const bytes of [invalid, encode(wire.replace('event: history', 'event: catalog')),
      encode('id: 2\n' + wire), encode('event: history\ndata: secret\n\n'), encode(': ping\rjunk\n\n')]) {
      expect(() => [...started().push(bytes)]).toThrow(/^Invalid subscription frame$/);
    }
  });

  it('limits each frame by wire bytes, not characters or the total size of a chunk', () => {
    const prefix = frame(history);
    const exact = { ...history, version: history.version + 'x'.repeat(4096 - encode(prefix).length) };
    const next = { ...history, seq: 3 };
    expect([...started().push(encode(frame(exact) + frame(next)))]).toEqual([exact, next]);
    expect(() => [...started().push(encode(frame({ ...exact, version: exact.version + 'x' })))]).toThrow();
    expect(() => [...started().push(encode('x'.repeat(4097)))]).toThrow();
  });
});
