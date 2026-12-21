// @vitest-environment jsdom
// Session watch driven by the daemon.subscribe stream (#1542, design §A.2).
// While a stream is open the watcher must not poll /daemon/session/status;
// stream ends and page return each cost one status read.
// Without a stream capability the 1 s poll remains. Catalog hints from a
// receipt hand off to the handshake on a 0 ms timer, after the receipt.
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { connectBrowserBackend, watchBrowserSession } from '../../src/app/backend';
import { agentChanges } from '../../src/app/backend/connection';
import { createConnectedGuiCapabilities } from '../../src/app/capabilities';

const ORIGIN = 'http://127.0.0.1:4173';
const DIGEST = 'sha256:catalog';
const SUBSCRIBE = { name: 'daemon.subscribe', callable: true, state: 'available', mutates: false, mode: 'server-stream' } as const;
const BASE = [
  { name: 'agent.list', callable: true, state: 'available', mutates: false },
  { name: 'agent.create', callable: true, state: 'available', mutates: true },
] as const;

type Status = { ok: true; current: boolean } | 401 | 503;
type StreamReply = 'open' | 'refused' | 'disconnected';

function harness(input: {
  readonly stream?: boolean;
  readonly driver?: 'daemon' | 'contract-mock';
  readonly status?: () => Status | Promise<Status>;
  readonly streamReply?: () => StreamReply;
  readonly handshake?: (count: number) => Response | undefined;
  readonly expiresAt?: number;
  readonly request?: (method: string) => Response;
} = {}) {
  const methods = input.stream === false ? BASE : [...BASE, SUBSCRIBE];
  const paths: string[] = [];
  const opens: string[] = [];
  const streams: { emit(frame: Record<string, unknown>): void; close(): void }[] = [];
  let handshakes = 0;
  const session = (generation: string) => new Response(JSON.stringify({
    schemaVersion: 1, ok: true, requestId: 'session-request', driver: input.driver ?? 'daemon', phase: 'ready',
    view: 'view-proof', generation, csrf: `csrf-${generation}`,
    expiresAt: input.expiresAt ?? Date.now() + 3_600_000,
    principal: { owner: 'owner', node: 'node', actor: 'user:owner' },
    catalog: {
      digest: DIGEST, declarationDigest: 'sha256:declaration', backendEpoch: 'epoch', backendPhase: 'serving',
      httpContractVersion: 1, catalogVersion: '1', methodCount: methods.length, methods,
    },
  }), { status: 200, headers: { 'content-type': 'application/json' } });
  const fetcher = vi.fn<typeof fetch>(async (url, init) => {
    const path = new URL(String(url)).pathname;
    paths.push(path);
    if (path === '/daemon/request/daemon.subscribe') opens.push(new Headers(init?.headers).get('x-mobe-generation') ?? '');
    if (path === '/daemon/session') {
      handshakes += 1;
      return input.handshake?.(handshakes) ?? session(`generation-${handshakes}`);
    }
    if (path === '/daemon/session/status') {
      const status = await (input.status?.() ?? { ok: true, current: true });
      if (status === 401) {
        return new Response(JSON.stringify({
          schemaVersion: 1, ok: false, requestId: 'gui-refused', code: 'SESSION_REQUIRED', message: 'refused', dispatch: 'not-dispatched',
        }), { status });
      }
      return status === 503 ? new Response('{}', { status: 503 }) : new Response(JSON.stringify(status));
    }
    if (path === '/daemon/request/daemon.subscribe') {
      const reply = input.streamReply?.() ?? 'open';
      if (reply === 'refused') return new Response('{}', { status: 403 });
      if (reply === 'disconnected') return new Response('{}', { status: 503 });
      let controller!: ReadableStreamDefaultController<Uint8Array>;
      const body = new ReadableStream<Uint8Array>({ start(c) { controller = c; } });
      const signal = init?.signal;
      let closed = false;
      const handle = {
        emit(frame: Record<string, unknown>) {
          const data: Record<string, unknown> = { seq: 1, epoch: 'epoch', phase: 'serving', ...frame };
          controller.enqueue(new TextEncoder().encode(`event: ${String(data.type)}\ndata: ${JSON.stringify(data)}\n\n`));
        },
        close() { if (!closed) { closed = true; controller.close(); } },
      };
      signal?.addEventListener('abort', () => handle.close(), { once: true });
      streams.push(handle);
      queueMicrotask(() => handle.emit({ type: 'reset', reason: 'open' }));
      return new Response(body, {
        status: 200, headers: { 'content-type': 'text/event-stream', 'x-mobe-catalog-digest': DIGEST },
      });
    }
    const method = path.slice('/daemon/request/'.length);
    return input.request?.(method) ?? new Response(JSON.stringify({
      schemaVersion: 1, ok: true, method, requestId: `request-${method}`, dispatch: 'dispatched', result: {},
    }), { status: 200, headers: { 'content-type': 'application/json', 'x-mobe-catalog-digest': DIGEST } });
  });
  const storage = new Map<string, string>();
  const options = {
    fetch: fetcher,
    storage: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => { storage.set(key, value); },
      removeItem: (key: string) => { storage.delete(key); },
    },
    history: { replaceState: vi.fn() },
    location: { origin: ORIGIN, hash: '#grant=launch-grant-value', pathname: '/', search: '' },
  };
  const statusReads = () => paths.filter(path => path === '/daemon/session/status').length;
  return { fetcher, paths, opens, streams, options, statusReads, handshakes: () => handshakes };
}

async function start(h: ReturnType<typeof harness>) {
  const initial = await connectBrowserBackend(h.options);
  h.options.location.hash = '';
  const changing = vi.fn(), connected = vi.fn(), failed = vi.fn();
  const stop = watchBrowserSession(initial, { changing, connected, failed }, h.options);
  stops.push(stop);
  await vi.advanceTimersByTimeAsync(0);
  return { initial, changing, connected, failed, stop };
}

let stops: (() => void)[] = [];
beforeEach(() => { vi.useFakeTimers(); stops = []; });
afterEach(() => {
  for (const stop of stops) stop();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it('(a) reads session status zero times over 90 s idle while the stream is open', async () => {
  const h = harness();
  const { changing, failed } = await start(h);
  expect(h.paths).toContain('/daemon/request/daemon.subscribe');
  await vi.advanceTimersByTimeAsync(90_000);
  expect(h.statusReads()).toBe(0);
  expect(changing).not.toHaveBeenCalled();
  expect(failed).not.toHaveBeenCalled();
});

it('opens one stream per page load and asks for agents frames from the start (#1544)', async () => {
  const h = harness();
  const { initial } = await start(h);
  createConnectedGuiCapabilities(initial.connection);
  const stop = agentChanges(initial.connection)!(vi.fn());
  await vi.advanceTimersByTimeAsync(1000);
  const bodies = h.fetcher.mock.calls.filter(([url]) => String(url).endsWith('/daemon.subscribe')).map(([, init]) => init?.body);
  expect(bodies).toEqual(['{"agents":true}']);
  stop();
});

it.each(['refused', 'disconnected'] as const)('(b) a %s stream end costs exactly one status read', async reply => {
  let opened = 0;
  const h = harness({ streamReply: () => (opened++ === 0 ? reply : 'open') });
  const { changing } = await start(h);
  await vi.advanceTimersByTimeAsync(200);
  expect(h.statusReads()).toBe(1);
  expect(changing).not.toHaveBeenCalled();
});

it('(b) a refused stream with current:false starts recovery and reconnects', async () => {
  let current = true;
  const h = harness({
    streamReply: () => (h.handshakes() === 1 ? 'refused' : 'open'),
    status: () => {
      const reply = { ok: true as const, current };
      current = true;
      return reply;
    },
  });
  current = false;
  const { changing, connected, failed } = await start(h);
  await vi.advanceTimersByTimeAsync(200);
  expect(h.statusReads()).toBe(1);
  expect(changing).toHaveBeenCalledExactlyOnceWith('reconnect');
  await vi.advanceTimersByTimeAsync(1000);
  expect(connected).toHaveBeenCalledOnce();
  expect(connected.mock.calls[0][0].session.generation).toBe('generation-2');
  expect(failed).not.toHaveBeenCalled();
});

it('(c) a catalog hint hands off to the handshake on a 0 ms timer after the receipt', async () => {
  const h = harness({
    request: method => new Response(JSON.stringify({
      schemaVersion: 1, ok: true, method, requestId: `request-${method}`, dispatch: 'dispatched', result: { id: 'accepted' },
    }), {
      status: 200,
      headers: {
        'content-type': 'application/json', 'x-mobe-catalog-digest': DIGEST,
        'x-mobe-backend-epoch': 'next', 'x-mobe-backend-phase': 'serving',
      },
    }),
  });
  const { initial, changing, connected } = await start(h);
  const order: string[] = [];
  connected.mockImplementation(() => { order.push('connected'); });
  const receipt = initial.connection.client.agent.create({} as never).then(result => { order.push('receipt'); return result; });
  await expect(receipt).resolves.toEqual({ id: 'accepted' });
  await vi.advanceTimersByTimeAsync(0);
  expect(changing).toHaveBeenCalledExactlyOnceWith('reconnect');
  expect(connected).toHaveBeenCalledExactlyOnceWith(expect.anything(), true);
  expect(order).toEqual(['receipt', 'connected']);
  const create = h.paths.indexOf('/daemon/request/agent.create');
  expect(h.paths.lastIndexOf('/daemon/session')).toBeGreaterThan(create);
  expect(h.statusReads()).toBe(0);
});

it('(d) keeps the 1 s status poll when the catalog has no stream capability', async () => {
  const h = harness({ stream: false });
  const { initial } = await start(h);
  expect(initial.connection.watchHistory).toBeUndefined();
  await vi.advanceTimersByTimeAsync(3000);
  expect(h.statusReads()).toBe(3);
  expect(h.paths).not.toContain('/daemon/request/daemon.subscribe');
});

it('(e) recovery retries every second and fails at the 30 s deadline', async () => {
  const h = harness({
    streamReply: () => 'refused',
    status: () => ({ ok: true, current: false }),
    handshake: count => (count === 1 ? undefined : new Response('{}', { status: 503 })),
  });
  const { changing, connected, failed } = await start(h);
  await vi.advanceTimersByTimeAsync(200);
  expect(changing).toHaveBeenCalledOnce();
  const before = h.handshakes();
  await vi.advanceTimersByTimeAsync(5000);
  expect(h.handshakes() - before).toBeGreaterThanOrEqual(4);
  expect(h.handshakes() - before).toBeLessThanOrEqual(6);
  await vi.advanceTimersByTimeAsync(24_800);
  expect(failed).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ code: 'SESSION_RECOVERY_TIMEOUT' }));
  expect(connected).not.toHaveBeenCalled();
});

it('(e) schedules nothing from expiresAt', async () => {
  const h = harness({ expiresAt: Date.now() + 5000 });
  await start(h);
  await vi.advanceTimersByTimeAsync(20_000);
  expect(h.statusReads()).toBe(0);
});

it.each([true, false])('reports the host code when the session is gone (stream: %s)', async stream => {
  const h = harness({ stream, streamReply: () => 'refused', status: () => 401 });
  const { failed, connected } = await start(h);
  await vi.advanceTimersByTimeAsync(1200);
  expect(failed).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ code: 'SESSION_REQUIRED', status: 401 }));
  await vi.advanceTimersByTimeAsync(5000);
  expect(h.statusReads()).toBe(1);
  expect(connected).not.toHaveBeenCalled();
});

it('(e) does not poll while hidden and reads status once on return', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  const h = harness();
  await start(h);
  visibility.mockReturnValue('hidden');
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.advanceTimersByTimeAsync(10_000);
  expect(h.statusReads()).toBe(0);
  visibility.mockReturnValue('visible');
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.advanceTimersByTimeAsync(200);
  expect(h.statusReads()).toBe(1);
});

it('(b) coalesces a stream end and a page return within one tick into one status read', async () => {
  const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  let release!: (status: Status) => void;
  let opened = 0;
  const h = harness({
    streamReply: () => (opened++ === 0 ? 'refused' : 'open'),
    status: () => new Promise<Status>(resolve => { release = resolve; }),
  });
  await start(h);
  document.dispatchEvent(new Event('visibilitychange'));
  visibility.mockReturnValue('visible');
  await vi.advanceTimersByTimeAsync(200);
  expect(h.statusReads()).toBe(1);
  release({ ok: true, current: true });
  await vi.advanceTimersByTimeAsync(200);
  expect(h.statusReads()).toBe(1);
});

it('(b) refused with a current session reopens with the 250 ms to 15 s backoff, one status read before each reopen', async () => {
  vi.spyOn(Math, 'random').mockReturnValue(0.5);
  const h = harness({ streamReply: () => 'refused', status: () => ({ ok: true, current: true }) });
  const { changing, failed } = await start(h);
  expect(h.opens).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(249);
  expect(h.opens).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(1);
  expect(h.opens).toHaveLength(2);
  await vi.advanceTimersByTimeAsync(499);
  expect(h.opens).toHaveLength(2);
  await vi.advanceTimersByTimeAsync(1);
  expect(h.opens).toHaveLength(3);
  await vi.advanceTimersByTimeAsync(10_000 - 750);
  expect(h.opens).toHaveLength(6);
  expect(h.statusReads()).toBe(6);
  const sequence = h.paths.filter(path => path === '/daemon/session/status' || path === '/daemon/request/daemon.subscribe');
  expect(sequence).toEqual(Array.from({ length: 12 }, (_, index) => (
    index % 2 === 0 ? '/daemon/request/daemon.subscribe' : '/daemon/session/status')));
  expect(h.opens.every(generation => generation === 'generation-1')).toBe(true);
  expect(changing).not.toHaveBeenCalled();
  expect(failed).not.toHaveBeenCalled();
});

it('(b) refused with a non-current session enters recovery and never reopens the old stream', async () => {
  const h = harness({
    streamReply: () => 'refused',
    status: () => ({ ok: true, current: false }),
    handshake: count => (count === 1 ? undefined : new Response('{}', { status: 503 })),
  });
  const { changing, connected } = await start(h);
  await vi.advanceTimersByTimeAsync(200);
  expect(h.statusReads()).toBe(1);
  expect(changing).toHaveBeenCalledExactlyOnceWith('reconnect');
  await vi.advanceTimersByTimeAsync(10_000);
  expect(changing).toHaveBeenCalledOnce();
  expect(connected).not.toHaveBeenCalled();
  expect(h.handshakes()).toBeGreaterThan(1);
  expect(h.opens).toEqual(['generation-1']);
});

it('(b) a failed status read after a stream end is handled as disconnected and keeps backing off', async () => {
  vi.spyOn(Math, 'random').mockReturnValue(0.5);
  let opened = 0;
  const h = harness({ streamReply: () => (opened++ === 0 ? 'refused' : 'open'), status: () => 503 });
  const { changing, failed } = await start(h);
  await vi.advanceTimersByTimeAsync(250);
  expect(h.statusReads()).toBe(1);
  expect(h.opens).toEqual(['generation-1', 'generation-1']);
  await vi.advanceTimersByTimeAsync(10_000);
  expect(h.statusReads()).toBe(1);
  expect(changing).not.toHaveBeenCalled();
  expect(failed).not.toHaveBeenCalled();
});

it('(b) a stream refused before the watcher attaches is checked and reopened once supervised', async () => {
  let opened = 0;
  const h = harness({ streamReply: () => (opened++ === 0 ? 'refused' : 'open') });
  const initial = await connectBrowserBackend(h.options);
  h.options.location.hash = '';
  await vi.advanceTimersByTimeAsync(0);
  expect(h.opens).toHaveLength(1);
  const changing = vi.fn(), failed = vi.fn();
  stops.push(watchBrowserSession(initial, { changing, connected: vi.fn(), failed }, h.options));
  await vi.advanceTimersByTimeAsync(200);
  expect(h.statusReads()).toBe(1);
  expect(h.opens).toHaveLength(2);
  expect(changing).not.toHaveBeenCalled();
  expect(failed).not.toHaveBeenCalled();
});

it('(b) a terminal catalog frame without a transition is checked and reopened while current', async () => {
  const h = harness({ driver: 'contract-mock' });
  const { changing } = await start(h);
  expect(h.opens).toHaveLength(1);
  h.streams[0].emit({ type: 'catalog', seq: 2 });
  await vi.advanceTimersByTimeAsync(200);
  expect(h.statusReads()).toBe(1);
  expect(h.opens).toHaveLength(2);
  expect(changing).not.toHaveBeenCalled();
});
