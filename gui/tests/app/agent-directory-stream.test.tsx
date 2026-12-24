// @vitest-environment jsdom
// Agent directory driven by the agents frame (#1544, design §A.3 and §A.4).
// Real connection, capabilities and hooks over a fake transport: counts are
// agent.list requests that reached the transport. The session check always
// answers current, as the session watcher does. Fake timers, no daemon.
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { createBackendConnection, superviseStream } from '../../src/app/backend/connection';
import { createConnectedGuiCapabilities, type GuiCapabilities } from '../../src/app/capabilities';
import { useAgentDirectory } from '../../src/features/agents';
import { useMainAgent } from '../../src/features/chat/impl/main-agent/use-main-agent';

const DOC = `g.${'a'.repeat(26)}`;
const LIST = { name: 'agent.list', callable: true, state: 'available', mutates: false } as const;
const SUBSCRIBE = { name: 'daemon.subscribe', callable: true, state: 'available', mutates: false, mode: 'server-stream' } as const;
type End = 'disconnected' | 'refused' | 'invalid';
type Row = Record<string, unknown>;

function agent(extra: Row = {}): Row {
  return {
    actor: 'worker', agentId: 'a.worker', uri: 'agent:owner:node:worker', displayName: 'Worker', owner: 'owner',
    machine: 'node', main: true, preferredHarness: 'codex', runState: { state: 'idle', certainty: 'observed' },
    activityHints: { agentHomeMtimeMs: 1 }, ...extra,
  };
}

function daemon(input: {
  readonly stream?: boolean;
  readonly list?: boolean;
  readonly refuse?: (params: Row, count: number) => End | undefined;
} = {}) {
  const world = { rows: [agent()] as Row[], fail: false, hold: undefined as Promise<void> | undefined };
  const reads: number[] = [];
  const streams: { params: Row; signal: AbortSignal; emit(type: string, extra?: Row): void; end(reason?: End): void }[] = [];
  const connection = createBackendConnection({
    async invoke<T>(method: string): Promise<T> {
      if (method !== 'agent.list') throw new Error(`unexpected ${method}`);
      reads.push(Date.now());
      const rows = world.rows;
      if (world.hold) await world.hold;
      if (world.fail) throw new Error('daemon unavailable');
      return { ok: true, agents: rows, agentsWithoutRoutine: [] } as T;
    },
    stream(_method, params, signal, receive) {
      const refusal = input.refuse?.(params as Row, streams.length);
      return new Promise<End>(resolve => {
        let seq = 0;
        const handle = {
          params: params as Row, signal,
          emit(type: string, extra: Row = {}) {
            seq += 1;
            receive(new TextEncoder().encode(`event: ${type}\ndata: ${JSON.stringify({ type, seq, epoch: 'e1', phase: 'serving', ...extra })}\n\n`));
          },
          end: (reason: End = 'disconnected') => resolve(reason),
        };
        streams.push(handle);
        const beat = setInterval(() => { if (seq) receive(new TextEncoder().encode(': ping\n\n')); }, 15_000);
        signal.addEventListener('abort', () => { clearInterval(beat); resolve('disconnected'); }, { once: true });
        if (refusal) resolve(refusal);
        else queueMicrotask(() => handle.emit('reset', { reason: 'open' }));
      });
    },
  }, {
    interfaceVersion: 1, driver: 'daemon', phase: 'ready', generation: 'one', catalogDigest: 'pin', principalActor: 'user:owner',
    methods: [...(input.list === false ? [] : [LIST]), ...(input.stream === false ? [] : [SUBSCRIBE])],
  });
  connections.push(connection);
  superviseStream(connection, async () => true);
  return { world, reads, streams, connection, capabilities: createConnectedGuiCapabilities(connection), last: () => streams.at(-1)! };
}

const pass = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });
const directory = (capabilities: GuiCapabilities) => renderHook(
  ({ value }) => useAgentDirectory(value.agents), { initialProps: { value: capabilities } },
);
function show(state: 'visible' | 'hidden') {
  visibility = state;
  document.dispatchEvent(new Event('visibilitychange'));
}

let connections: { retire(): void }[] = [];
let visibility: 'visible' | 'hidden' = 'visible';
beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(Math, 'random').mockReturnValue(0.5);
  visibility = 'visible';
  vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility);
});
afterEach(() => {
  for (const connection of connections) connection.retire();
  connections = [];
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it('reads once on load and only for the 60 s safety reread over 90 s idle, whatever the number of consumers', async () => {
  const d = daemon();
  directory(d.capabilities);
  directory(d.capabilities);
  renderHook(() => useMainAgent(d.capabilities));
  await pass(1000);
  expect(d.reads).toHaveLength(1);
  expect(d.last().params).toEqual({ agents: true });
  await pass(90_000);
  expect(d.reads).toHaveLength(2);
});

it('turns one agents frame, or a burst of them, into exactly one read', async () => {
  const d = daemon();
  const { result } = directory(d.capabilities);
  const main = renderHook(() => useMainAgent(d.capabilities));
  await pass(1000);
  d.reads.length = 0;
  d.world.rows = [agent({ displayName: 'Renamed' })];
  d.last().emit('agents');
  await pass(200);
  expect(d.reads).toHaveLength(1);
  expect(result.current.rows[0].displayName).toBe('Renamed');
  expect(main.result.current).toMatchObject({ status: 'ready', agent: { name: 'Renamed' } });
  for (let i = 0; i < 5; i += 1) { d.last().emit('agents'); await pass(5); }
  await pass(1000);
  expect(d.reads).toHaveLength(2);
});

it('answers frames that arrive during a read with exactly one more read', async () => {
  const d = daemon();
  const { result } = directory(d.capabilities);
  await pass(1000);
  d.reads.length = 0;
  let release!: () => void;
  d.world.hold = new Promise(resolve => { release = resolve; });
  d.last().emit('agents');
  await pass(200);
  expect(d.reads).toHaveLength(1);
  d.world.rows = [agent({ displayName: 'Later' })];
  for (let i = 0; i < 5; i += 1) d.last().emit('agents');
  await pass(200);
  expect(d.reads).toHaveLength(1);
  d.world.hold = undefined;
  release();
  await pass(1000);
  expect(d.reads).toHaveLength(2);
  expect(result.current.rows[0].displayName).toBe('Later');
});

it('reads once after a reconnect and sees a change made while disconnected', async () => {
  const d = daemon();
  const { result } = directory(d.capabilities);
  await pass(1000);
  d.reads.length = 0;
  const opened = d.streams.length;
  d.world.rows = [agent({ displayName: 'Changed offline' })];
  d.last().end();
  await pass(1500);
  expect(d.streams).toHaveLength(opened + 1);
  expect(d.reads).toHaveLength(1);
  expect(result.current.rows[0].displayName).toBe('Changed offline');
});

it('reads once on the new connection after a daemon restart or a new login', async () => {
  const before = daemon();
  const { result, rerender } = directory(before.capabilities);
  await pass(1000);
  before.connection.retire();
  before.reads.length = 0;
  const after = daemon();
  after.world.rows = [agent({ displayName: 'After restart' })];
  rerender({ value: after.capabilities });
  expect(result.current.rows).toEqual([]);
  await pass(1500);
  expect(after.reads).toHaveLength(1);
  expect(before.reads).toHaveLength(0);
  expect(result.current.rows[0].displayName).toBe('After restart');
});

it('reads nothing while hidden and once on return', async () => {
  const d = daemon();
  const { result } = directory(d.capabilities);
  await pass(1000);
  d.reads.length = 0;
  show('hidden');
  d.world.rows = [agent({ displayName: 'While hidden' })];
  await pass(180_000);
  expect(d.reads).toHaveLength(0);
  show('visible');
  await pass(1500);
  expect(d.reads).toHaveLength(1);
  expect(result.current.rows[0].displayName).toBe('While hidden');
});

it('keeps the 2 s poll without a stream capability', async () => {
  const d = daemon({ stream: false });
  directory(d.capabilities);
  await pass(0);
  expect(d.reads).toHaveLength(1);
  await pass(6100);
  expect(d.reads).toHaveLength(4);
});

it('polls every 10 s, as before, when only the main Agent slot needs the list and there is no stream', async () => {
  const d = daemon({ stream: false });
  renderHook(() => useMainAgent(d.capabilities));
  await pass(30_500);
  expect(d.reads).toHaveLength(4);
});

it('polls every 2 s while the stream stays down and stops once it is back', async () => {
  let down = false;
  const d = daemon({ refuse: () => down ? 'disconnected' : undefined });
  directory(d.capabilities);
  await pass(1000);
  d.reads.length = 0;
  down = true;
  d.last().end();
  await pass(6100);
  expect(d.reads).toHaveLength(3);
  down = false;
  await pass(20_000);
  d.reads.length = 0;
  await pass(30_000);
  expect(d.reads).toHaveLength(0);
});

it('reads at once and polls every 2 s for a directory view opened after the main Agent slot', async () => {
  const d = daemon({ stream: false });
  renderHook(() => useMainAgent(d.capabilities));
  await pass(3000);
  d.reads.length = 0;
  directory(d.capabilities);
  await pass(0);
  expect(d.reads).toHaveLength(1);
  await pass(4100);
  expect(d.reads).toHaveLength(3);
});

it('reads nothing more for a view opened while the stream is live', async () => {
  const d = daemon();
  renderHook(() => useMainAgent(d.capabilities));
  await pass(3000);
  const { result } = directory(d.capabilities);
  await pass(3000);
  expect(result.current.rows).toHaveLength(1);
  expect(d.reads).toHaveLength(1);
});

it('reopens once without the parameter on a daemon that refuses it, keeps chat frames and polls', async () => {
  const d = daemon({ refuse: params => 'agents' in params ? 'invalid' : undefined });
  const chat = vi.fn();
  d.capabilities.watchHistory!(DOC, chat);
  directory(d.capabilities);
  await pass(1000);
  expect(d.streams.filter(s => 'agents' in s.params)).toHaveLength(1);
  expect(d.last().params).toEqual({ conversationId: DOC });
  chat.mockClear();
  d.last().emit('history', { conversationId: DOC, version: 'v1' });
  expect(chat.mock.calls).toEqual([['history']]);
  d.last().end();
  await pass(1000);
  expect(d.last().params).toEqual({ conversationId: DOC });
  expect(d.streams.filter(s => 'agents' in s.params)).toHaveLength(1);
  d.reads.length = 0;
  await pass(6100);
  expect(d.reads.length).toBeGreaterThanOrEqual(3);
});

it('asks again when the reopen without the parameter is refused too', async () => {
  const d = daemon({ refuse: (_params, count) => count < 3 ? 'invalid' : undefined });
  directory(d.capabilities);
  await pass(5000);
  expect(d.streams.map(s => 'agents' in s.params)).toEqual([true, false, true, false]);
  expect(d.last().signal.aborted).toBe(false);
});

it('keeps asking for frames after a refusal that is not about the parameter', async () => {
  const d = daemon({ refuse: (params, count) => count > 1 && params.conversationId ? 'refused' : undefined });
  directory(d.capabilities);
  await pass(1000);
  expect(d.last().params).toEqual({ agents: true });
  const stop = d.capabilities.watchHistory!(DOC, vi.fn());
  await pass(1000);
  expect(d.streams.filter(s => s.params.conversationId && !('agents' in s.params))).toHaveLength(0);
  stop();
  await pass(1000);
  expect(d.last().params).toEqual({ agents: true });
});

it('polls every 2 s after a failed read and stops once a read succeeds', async () => {
  const d = daemon();
  const { result } = directory(d.capabilities);
  await pass(1000);
  d.reads.length = 0;
  d.world.fail = true;
  d.last().emit('agents');
  await pass(4500);
  expect(d.reads).toHaveLength(3);
  expect(result.current).toMatchObject({ status: 'ready', error: expect.any(String) });
  d.world.fail = false;
  await pass(2000);
  expect(d.reads).toHaveLength(4);
  expect(result.current.error).toBeUndefined();
  await pass(30_000);
  expect(d.reads).toHaveLength(4);
});

it('does not call a change missed when the read its frame caused failed and was retried', async () => {
  const seen: unknown[] = [];
  const listen = (event: Event) => seen.push((event as CustomEvent).detail);
  window.addEventListener('mobe:agent-directory-check', listen);
  try {
    const d = daemon();
    directory(d.capabilities);
    await pass(1000);
    d.world.rows = [agent({ displayName: 'Framed' })];
    d.world.fail = true;
    d.last().emit('agents');
    await pass(1000);
    d.world.fail = false;
    await pass(66_000);
    expect(seen).toEqual([{ changed: [] }]);
  } finally {
    window.removeEventListener('mobe:agent-directory-check', listen);
  }
});

it('never asks for frames when the catalog does not serve agent.list', async () => {
  const d = daemon({ list: false });
  expect(d.capabilities.agents).toBeUndefined();
  d.capabilities.watchHistory!(DOC, vi.fn());
  await pass(1000);
  expect(d.streams.some(s => 'agents' in s.params)).toBe(false);
});

it('announces a change the frames missed, and not one a frame explains or a home write', async () => {
  const seen: unknown[] = [];
  const listen = (event: Event) => seen.push((event as CustomEvent).detail);
  window.addEventListener('mobe:agent-directory-check', listen);
  try {
    const d = daemon();
    directory(d.capabilities);
    await pass(1000);
    d.world.rows = [agent({ activityHints: { agentHomeMtimeMs: 2 } })];
    await pass(63_000);
    expect(seen).toEqual([{ changed: [] }]);
    d.world.rows = [agent({ displayName: 'Missed' })];
    await pass(60_000);
    expect(seen).toEqual([{ changed: [] }, { changed: ['agent:owner:node:worker'] }]);
    d.world.rows = [agent({ displayName: 'Late frame' })];
    const count = d.reads.length;
    while (d.reads.length === count) await pass(500);
    d.last().emit('agents');
    await pass(3000);
    expect(seen).toHaveLength(2);
  } finally {
    window.removeEventListener('mobe:agent-directory-check', listen);
  }
});
