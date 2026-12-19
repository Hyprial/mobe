import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { watchSubscription } from '@/client/subscription';

const state = { epoch: 'e1', phase: 'serving' };
const frame = (type: string, seq: number, fields: object = {}) => new TextEncoder().encode(
  `event: ${type}\ndata: ${JSON.stringify({ type, seq, ...state, ...fields })}\n\n`,
);
const reset = frame('reset', 1, { reason: 'open' });
const history = frame('history', 2, { conversationId: 'g.example', version: 'v1' });

function setup() {
  const connections: Array<{
    signal: AbortSignal;
    receive: (chunk: Uint8Array) => void;
    close: (outcome: 'disconnected' | 'refused') => void;
  }> = [];
  const notice = vi.fn();
  const interrupted = vi.fn();
  const stop = watchSubscription({
    conversationId: 'g.example', notice, interrupted,
    open: (signal, receive) => new Promise(resolve => {
      connections.push({ signal, receive, close: resolve });
    }),
  });
  return { stop, connections, notice, interrupted };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(Math, 'random').mockReturnValue(0.5);
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('a subscription on one active view and binding', () => {
  it('reconnects after a gap, discards late callbacks, and requires a new reset', async () => {
    const { stop, connections, notice, interrupted } = setup();
    const first = connections[0];
    first.receive(reset);
    first.receive(frame('catalog', 3));
    expect(first.signal.aborted).toBe(true);
    expect(interrupted).toHaveBeenCalledWith('disconnected');
    await vi.advanceTimersByTimeAsync(250);
    expect(connections).toHaveLength(2);
    first.receive(history);
    first.close('refused');
    connections[1].receive(reset);
    connections[1].receive(history);
    await vi.advanceTimersByTimeAsync(0);
    expect(notice.mock.calls.map(([event]) => event.type)).toEqual(['reset', 'reset', 'history']);
    expect(interrupted).toHaveBeenCalledTimes(1);
    stop();
    expect(connections[1].signal.aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('uses the first-frame budget, then only complete frames or heartbeats renew the idle deadline', async () => {
    const { connections, notice, stop } = setup();
    await vi.advanceTimersByTimeAsync(15_000);
    expect(connections[0].signal.aborted).toBe(true);
    await vi.advanceTimersByTimeAsync(250);
    const live = connections[1];
    live.receive(reset);
    await vi.advanceTimersByTimeAsync(44_000);
    live.receive(new TextEncoder().encode(': ping\n\n'));
    await vi.advanceTimersByTimeAsync(44_999);
    live.receive(history.subarray(0, 8));
    expect(live.signal.aborted).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(live.signal.aborted).toBe(true);
    expect(notice).toHaveBeenCalledTimes(1);
    stop();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('backs off repeated short connections and cancels scheduled reconnects', async () => {
    const { connections, stop } = setup();
    for (const delay of [250, 500, 1000, 2000, 4000, 8000, 15000, 15000]) {
      const count = connections.length;
      connections[count - 1].receive(reset);
      connections[count - 1].close('disconnected');
      await vi.advanceTimersByTimeAsync(delay - 1);
      expect(connections).toHaveLength(count);
      await vi.advanceTimersByTimeAsync(1);
      expect(connections).toHaveLength(count + 1);
    }
    connections.at(-1)!.close('disconnected');
    await vi.advanceTimersByTimeAsync(0);
    stop();
    await vi.advanceTimersByTimeAsync(60_000);
    expect(connections).toHaveLength(9);
  });

  it('stops on explicit refusal instead of opening another stream', async () => {
    const { connections, interrupted } = setup();
    connections[0].close('refused');
    await vi.advanceTimersByTimeAsync(60_000);
    expect(interrupted).toHaveBeenCalledWith('refused');
    expect(connections[0].signal.aborted).toBe(true);
    expect(connections).toHaveLength(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('hands a catalog transition to the owner once and drops trailing bytes from that connection', async () => {
    const { connections, notice, interrupted } = setup();
    const current = connections[0];
    current.receive(reset);
    current.receive(new Uint8Array([...frame('catalog', 2, { phase: 'reconciled' }), ...history]));
    current.close('disconnected');
    await vi.advanceTimersByTimeAsync(60_000);
    expect(current.signal.aborted).toBe(true);
    expect(connections).toHaveLength(1);
    expect(notice.mock.calls.map(([event]) => event.type)).toEqual(['reset', 'catalog']);
    expect(interrupted).not.toHaveBeenCalled();
  });
});
