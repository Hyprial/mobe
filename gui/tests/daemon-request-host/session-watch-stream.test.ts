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
import { BrowserDrafts } from '../../src/app/browser-drafts';
import { ConnectedChatController } from '../../src/features/chat-channels';
import { createContractMockFetch } from '../../contract-mock';
import { createContractMock } from '../../contract-mock/respond';

const ORIGIN = 'http://127.0.0.1:4173';
const DIGEST = 'sha256:catalog';
const SUBSCRIBE = { name: 'daemon.subscribe', callable: true, state: 'available', mutates: false, mode: 'server-stream' } as const;
const BASE = [
  { name: 'agent.list', callable: true, state: 'available', mutates: false },
  { name: 'agent.create', callable: true, state: 'available', mutates: true },
] as const;

type Status = { ok: true; current: boolean; reason?: 'evicted' } | 401 | 503;
type StreamReply = 'open' | 'refused' | 'disconnected';

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

function harness(input: {
  readonly stream?: boolean;
  readonly driver?: 'daemon' | 'contract-mock';
  readonly status?: (generation: string) => Status | Promise<Status>;
  readonly streamReply?: () => StreamReply;
  readonly streamPhase?: () => string;
  readonly handshake?: (count: number, reply: Response) => Response | Promise<Response> | undefined;
  readonly request?: (method: string, headers: Headers) => Response | Promise<Response>;
  readonly chat?: boolean;
} = {}) {
  const catalog = [
    ...BASE,
    ...(input.stream === false ? [] : [SUBSCRIBE]),
    ...(input.chat ? ([['message.send', true], ['message.send.key_lookup', false], ['targets', false]] as const).map(([name, mutates]) => ({
      name, callable: true, state: 'available', mutates,
    })) : []),
  ];
  const paths: string[] = [];
  const opens: string[] = [];
  const streams: { emit(frame: Record<string, unknown>): void; close(): void }[] = [];
  let handshakes = 0;
  const session = (generation: string) => new Response(JSON.stringify({
    schemaVersion: 1, ok: true, requestId: 'session-request', driver: input.driver ?? 'daemon', phase: 'ready',
    view: 'view-proof', generation, csrf: `csrf-${generation}`,
    principal: { owner: 'owner', node: 'node', actor: 'user:owner' },
    catalog: {
      digest: DIGEST, declarationDigest: 'sha256:declaration', backendEpoch: 'epoch', backendPhase: 'serving',
      httpContractVersion: 1, catalogVersion: '1', methodCount: catalog.length, methods: catalog,
    },
  }), { status: 200, headers: { 'content-type': 'application/json' } });
  const fetcher = vi.fn<typeof fetch>(async (url, init) => {
    const path = new URL(String(url)).pathname;
    paths.push(path);
    if (path === '/daemon/request/daemon.subscribe') opens.push(new Headers(init?.headers).get('x-mobe-generation') ?? '');
    if (path === '/daemon/session') {
      const reply = session(`generation-${++handshakes}`);
      return input.handshake?.(handshakes, reply) ?? reply;
    }
    if (path === '/daemon/session/status') {
      const generation = new Headers(init?.headers).get('x-mobe-generation') ?? '';
      const status = await (input.status?.(generation) ?? { ok: true, current: true });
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
          const data: Record<string, unknown> = { seq: 1, epoch: 'epoch', phase: input.streamPhase?.() ?? 'serving', ...frame };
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
    return input.request?.(method, new Headers(init?.headers)) ?? new Response(JSON.stringify({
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
beforeEach(() => { vi.useFakeTimers(); stops = []; sessionStorage.clear(); });
afterEach(() => {
  for (const stop of stops) stop();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it('does not cycle credentials between eighty visible pages after LRU eviction', async () => {
  const mock = createContractMockFetch(createContractMock({
    version: 1, openapiVersion: '3.1.0', contractVersion: '1', digest: DIGEST, methods: {}, skipped: {},
    envelope: { sessionInvite: { preview: '', confirm: '' }, statusByCode: {}, statusDefault: 500, source: {} },
  }, { scenario: 'success' }), {
    origin: ORIGIN, launchGrant: 'launch-grant-value',
  });
  const fetcher = vi.fn<typeof fetch>(mock);
  const first = harness();
  Object.assign(first.options, { fetch: fetcher });
  const { initial } = await start(first);
  const pages = [initial];
  for (let index = 1; index < 80; index++) {
    const page = harness();
    Object.assign(page.options, { fetch: fetcher });
    page.options.location.hash = '';
    page.options.storage.setItem('mobe.gui.session-view', initial.session.view);
    pages.push((await start(page)).initial);
  }
  const handshakes = () => fetcher.mock.calls.filter(([url]) => new URL(String(url)).pathname === '/daemon/session').length;
  expect(handshakes()).toBe(80);
  await vi.advanceTimersByTimeAsync(6000);
  expect(handshakes()).toBe(80);
  expect(pages.map(page => page.session.generation).every(generation => generation.startsWith('0.'))).toBe(true);
});

it('checks status again after a transient failure before classifying an idle eviction', async () => {
  let checks = 0;
  const h = harness({ stream: false, status: () => ++checks === 1 ? 503 : { ok: true, current: false, reason: 'evicted' } });
  await start(h);
  await vi.advanceTimersByTimeAsync(4000);
  expect(h.statusReads()).toBeGreaterThan(1);
  expect(h.handshakes()).toBe(1);
});

it('does not probe a healthy session on trusted keystrokes', async () => {
  const h = harness();
  const events = vi.spyOn(document, 'addEventListener');
  await start(h);
  const onKey = events.mock.calls.find(([type]) => type === 'keydown')?.[1] as EventListener;
  for (let index = 0; index < 10; index++) {
    onKey({ isTrusted: true } as Event);
    await vi.advanceTimersByTimeAsync(0);
  }
  expect(h.statusReads()).toBe(0);
  expect(h.handshakes()).toBe(1);
});

it('tries one handshake per foreground event, including after a transient failure', async () => {
  const visible = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
  const h = harness({
    stream: false,
    status: () => ({ ok: true, current: false, reason: 'evicted' }),
    handshake: count => count === 2 ? new Response('{}', { status: 503 }) : undefined,
  });
  const { failed, connected, initial } = await start(h);
  await vi.advanceTimersByTimeAsync(2000);
  expect(h.handshakes()).toBe(1);
  const showPage = () => {
    visible.mockReturnValue('hidden');
    document.dispatchEvent(new Event('visibilitychange'));
    visible.mockReturnValue('visible');
    document.dispatchEvent(new Event('visibilitychange'));
  };
  showPage();
  await vi.advanceTimersByTimeAsync(5000);
  expect(h.handshakes()).toBe(2);
  expect(failed).not.toHaveBeenCalled();
  showPage();
  await vi.advanceTimersByTimeAsync(5000);
  expect(h.handshakes()).toBe(3);
  expect(connected).not.toHaveBeenCalled();
  expect(initial.session.generation).toBe('generation-3');
});

it('uses the renewed generation for a stream status check while the old poll is pending', async () => {
  vi.spyOn(Math, 'random').mockReturnValue(0.5);
  const events = vi.spyOn(document, 'addEventListener');
  const oldPoll = deferred<Status>();
  const statusGenerations: string[] = [];
  const h = harness({
    status: generation => {
      statusGenerations.push(generation);
      if (generation === 'generation-2') return { ok: true, current: true };
      return statusGenerations.length === 1 ? { ok: true, current: false, reason: 'evicted' } : oldPoll.promise;
    },
    streamReply: () => h.opens.length === 2 ? 'disconnected' : 'open',
  });
  const { initial, failed } = await start(h);
  h.streams[0].close();
  await vi.advanceTimersByTimeAsync(1000);
  expect(statusGenerations).toEqual(['generation-1', 'generation-1']);
  const onKey = events.mock.calls.find(([type]) => type === 'keydown')?.[1] as EventListener;
  onKey({ isTrusted: true } as Event);
  await vi.advanceTimersByTimeAsync(0);
  expect(initial.session.generation).toBe('generation-2');
  oldPoll.resolve(401);
  await vi.advanceTimersByTimeAsync(250);
  expect(statusGenerations).toEqual(['generation-1', 'generation-1', 'generation-2']);
  expect(h.opens).toEqual(['generation-1', 'generation-2', 'generation-2']);
  expect(failed).not.toHaveBeenCalled();
});

it('cancels the old eviction poll when an in-place renewal opens a healthy stream', async () => {
  const events = vi.spyOn(document, 'addEventListener');
  const h = harness({ status: generation => generation === 'generation-1'
    ? { ok: true, current: false, reason: 'evicted' } : 503 });
  const { failed } = await start(h);
  h.streams[0].close();
  await vi.advanceTimersByTimeAsync(100);
  expect(h.statusReads()).toBe(1);
  const onKey = events.mock.calls.find(([type]) => type === 'keydown')?.[1] as EventListener;
  onKey({ isTrusted: true } as Event);
  await vi.advanceTimersByTimeAsync(31_000);
  expect(failed).not.toHaveBeenCalled();
  expect(h.statusReads()).toBe(1);
  expect(h.opens).toEqual(['generation-1', 'generation-2']);
});

it('uses the phase-changing handshake for catalog recovery without replaying a pending send', async () => {
  const events = vi.spyOn(document, 'addEventListener');
  const receipt = deferred<Response>();
  const h = harness({
    chat: true,
    status: () => ({ ok: true, current: false, reason: 'evicted' }),
    streamPhase: () => h.handshakes() === 1 ? 'serving' : 'reconciled',
    handshake: async (count, reply) => {
      if (count === 1) return reply;
      const body = await reply.json();
      body.catalog.backendPhase = 'reconciled';
      return Response.json(body);
    },
    request: method => method === 'message.send' ? receipt.promise : new Response('{}'),
  });
  const { initial, changing, connected } = await start(h);
  const drafts = new BrowserDrafts(sessionStorage, false);
  const address = ['group', 'conversation'] as const;
  const original = drafts.connect(initial.session)!.store;
  original.allow([], [{ conversationId: address[1] }]);
  original.save(address, 'unsent');
  changing.mockImplementation((reason, clearInputs) => clearInputs ? drafts.clear() : drafts.change(reason));
  connected.mockImplementation((next: typeof initial) => {
    const replacement = drafts.connect(next.session)!.store;
    replacement.allow([], [{ conversationId: address[1] }]);
    return replacement.read(address);
  });
  const caps = createConnectedGuiCapabilities(initial.connection);
  const sent = caps.chatSend!.send({ to: ['agent:owner:node:worker'], message: 'possibly sent' });
  h.streams[0].close();
  await vi.advanceTimersByTimeAsync(100);
  expect(h.paths.filter(path => path.endsWith('/message.send'))).toHaveLength(1);
  const onKey = events.mock.calls.find(([type]) => type === 'keydown')?.[1] as EventListener;
  onKey({ isTrusted: true } as Event);
  await vi.advanceTimersByTimeAsync(1000);
  expect(h.handshakes()).toBe(2);
  expect(changing).toHaveBeenCalledExactlyOnceWith('reconnect');
  expect(connected).toHaveBeenCalledExactlyOnceWith(expect.anything(), true);
  expect(connected.mock.calls[0][0].session).toMatchObject({ generation: 'generation-2', catalog: { backendPhase: 'reconciled' } });
  expect(connected.mock.results[0]).toEqual({ type: 'return', value: { text: 'unsent' } });
  expect(initial.session.generation).toBe('generation-1');
  receipt.resolve(Response.json({
    schemaVersion: 1, ok: false, method: 'message.send', requestId: 'unknown', dispatch: 'unknown',
    code: 'SESSION_REQUIRED', message: 'the session ended after dispatch',
  }, { status: 401 }));
  await expect(sent).resolves.toMatchObject({ status: 'unknown' });
  await vi.advanceTimersByTimeAsync(1000);
  expect(h.paths.filter(path => path.endsWith('/message.send'))).toHaveLength(1);
  expect(h.handshakes()).toBe(2);
});

it.each(['trusted action', 'foreground return'])('installs only the new principal when a rebind overtakes a %s renewal', async trigger => {
  const events = vi.spyOn(document, 'addEventListener');
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  const issued = deferred<void>();
  const delayed = deferred<void>();
  let evicted = true;
  const statusGenerations: string[] = [];
  const h = harness({
    stream: false,
    status: generation => {
      statusGenerations.push(generation);
      return { ok: true, current: false, ...(evicted ? { reason: 'evicted' } : {}) };
    },
    handshake: async (count, reply) => {
      if (count === 1) return reply;
      const body = await reply.json();
      if (count === 2) {
        issued.resolve();
        await delayed.promise;
      } else body.principal = { owner: 'other', actor: 'user:other', node: 'node' };
      return Response.json(body);
    },
  });
  const { changing, connected } = await start(h);
  await vi.advanceTimersByTimeAsync(1000);
  expect(h.handshakes()).toBe(1);
  const onKey = events.mock.calls.find(([type]) => type === 'keydown')?.[1] as EventListener;
  if (trigger === 'trusted action') onKey({ isTrusted: true } as Event);
  else document.dispatchEvent(new Event('visibilitychange'));
  await issued.promise;
  evicted = false;
  await vi.advanceTimersByTimeAsync(1100);
  expect(changing).toHaveBeenCalledExactlyOnceWith('reconnect', true);
  expect(connected).not.toHaveBeenCalled();
  delayed.resolve();
  await vi.advanceTimersByTimeAsync(20);
  expect(connected).toHaveBeenCalledExactlyOnceWith(expect.anything(), false);
  expect(connected.mock.calls[0][0].session.principal.owner).toBe('other');
  expect(new Set(statusGenerations)).toEqual(new Set(['generation-1']));
});

it('does not renew a hidden evicted session on a late catalog hint', async () => {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
  const receipt = deferred<Response>();
  const h = harness({
    stream: false,
    status: () => ({ ok: true, current: false, reason: 'evicted' }),
    request: () => receipt.promise,
  });
  const { initial, changing, connected, failed } = await start(h);
  const read = initial.connection.client.agent.list({});
  await vi.advanceTimersByTimeAsync(1000);
  expect(h.statusReads()).toBe(1);
  receipt.resolve(Response.json({
    schemaVersion: 1, ok: true, method: 'agent.list', requestId: 'late-hint', dispatch: 'dispatched', result: {},
  }, { headers: {
    'x-mobe-catalog-digest': DIGEST, 'x-mobe-backend-epoch': 'epoch', 'x-mobe-backend-phase': 'reconciled',
  } }));
  await expect(read).resolves.toEqual({});
  await vi.advanceTimersByTimeAsync(35_000);
  expect(h.handshakes()).toBe(1);
  expect(h.statusReads()).toBeGreaterThan(1);
  expect(changing).not.toHaveBeenCalled();
  expect(connected).not.toHaveBeenCalled();
  expect(failed).not.toHaveBeenCalled();
});

it('keeps the recovery retry and deadline when replacement connection construction fails', async () => {
  const h = harness({
    stream: false,
    status: () => ({ ok: true, current: false }),
    handshake: async (count, reply) => {
      if (count === 1) return reply;
      const body = await reply.json();
      body.catalog.methods[0].state = ' ';
      return Response.json(body);
    },
  });
  const { changing, connected, failed } = await start(h);
  await vi.advanceTimersByTimeAsync(2000);
  expect(h.handshakes()).toBe(2);
  await vi.advanceTimersByTimeAsync(28_999);
  expect(h.handshakes()).toBeGreaterThan(2);
  expect(failed).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  expect(changing).toHaveBeenCalledExactlyOnceWith('reconnect');
  expect(connected).not.toHaveBeenCalled();
  expect(failed).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ code: 'SESSION_RECOVERY_TIMEOUT' }));
});

it('keeps a healthy stream beyond 30 seconds after a transient status failure', async () => {
  vi.spyOn(Math, 'random').mockReturnValue(0.5);
  const h = harness({ status: () => 503 });
  const { initial, changing, failed } = await start(h);
  h.streams[0].close();
  await vi.advanceTimersByTimeAsync(250);
  expect(h.opens).toEqual(['generation-1', 'generation-1']);
  await vi.advanceTimersByTimeAsync(31_000);
  expect(h.statusReads()).toBe(1);
  expect(failed).not.toHaveBeenCalled();
  expect(changing).not.toHaveBeenCalled();
  await expect(initial.connection.client.agent.create({} as never)).resolves.toEqual({});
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

it.each(['not-dispatched', 'unknown'] as const)('never replays a %s write when an evicted tab reconnects', async dispatch => {
  const visible = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
  const h = harness({
    stream: false,
    status: () => ({ ok: true, current: false, reason: 'evicted' }),
    request: method => new Response(JSON.stringify({
      schemaVersion: 1, ok: false, method, requestId: 'evicted-write', dispatch,
      code: 'SESSION_REQUIRED', message: 'a live GUI session is required',
    }), { status: 401, headers: { 'content-type': 'application/json' } }),
  });
  const { initial, connected } = await start(h);
  await expect(initial.connection.client.agent.create({} as never)).rejects.toMatchObject({ dispatch });
  await vi.advanceTimersByTimeAsync(2000);
  expect(h.handshakes()).toBe(1);
  visible.mockReturnValue('visible');
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.advanceTimersByTimeAsync(3000);
  expect(connected).not.toHaveBeenCalled();
  expect(initial.session.generation).toBe('generation-2');
  expect(h.paths.filter(path => path === '/daemon/request/agent.create')).toHaveLength(1);
});

it.each(['before', 'after'] as const)('keeps an unknown chat send settled %s in-place renewal', async timing => {
  const target = 'agent:owner:node:worker';
  let release!: (response: Response) => void;
  const receipt = new Promise<Response>(resolve => { release = resolve; });
  const writes: Headers[] = [];
  const h = harness({
    chat: true,
    status: () => h.handshakes() === 1 ? { ok: true, current: false, reason: 'evicted' } : { ok: true, current: true },
    request: (method, headers) => {
      if (method !== 'message.send') return new Response(JSON.stringify({
        schemaVersion: 1, ok: true, method, requestId: 'read', dispatch: 'dispatched', result: {},
      }), { headers: { 'x-mobe-catalog-digest': DIGEST } });
      writes.push(headers);
      return receipt;
    },
  });
  const { initial, connected, changing } = await start(h);
  const caps = createConnectedGuiCapabilities(initial.connection);
  const controller = new ConnectedChatController({
    identity: caps.chatSession!.actor, send: caps.chatSend!,
    targets: async kind => kind === 'agent' ? [{ targetKind: 'agent', targetUri: target, actor: target, deliverable: true }] : [],
    history: async () => ({ entries: [], nextCursor: null }),
  });
  await controller.start();
  controller.select(target);
  controller.setDraft(target, 'possibly sent');
  const sent = controller.send(target, 'possibly sent');
  await vi.advanceTimersByTimeAsync(0);
  expect(writes).toHaveLength(1);
  const unknown = () => release(new Response(JSON.stringify({
    schemaVersion: 1, ok: false, method: 'message.send', requestId: 'unknown', dispatch: 'unknown',
    code: 'SESSION_REQUIRED', message: 'the session ended after dispatch',
  }), { status: 401 }));
  if (timing === 'before') { unknown(); await sent; }
  h.streams[0].close();
  await vi.advanceTimersByTimeAsync(0);
  document.dispatchEvent(new Event('visibilitychange'));
  await vi.advanceTimersByTimeAsync(20);
  expect(h.opens).toContain('generation-2');
  expect(initial.session.generation).toBe('generation-2');
  expect(initial.connection.descriptor.generation).toBe(caps.chatSession!.generation);
  expect(connected).not.toHaveBeenCalled();
  expect(changing).not.toHaveBeenCalled();
  if (timing === 'after') { unknown(); await sent; }
  expect(controller.getSnapshot().recoveryPending).toBe(true);
  expect(controller.getSnapshot().entries[target]?.operation).toMatchObject({ status: 'unknown', canRetry: false });
  await controller.send(target, 'possibly sent');
  expect(writes).toHaveLength(1);
  expect(writes[0].get('x-mobe-generation')).toBe('generation-1');
  expect(writes[0].get('x-mobe-csrf')).toBe('csrf-generation-1');
  await initial.connection.client.agent.create({} as never);
  const nextWrite = h.fetcher.mock.calls.find(([url]) => String(url).endsWith('/agent.create'));
  expect(new Headers(nextWrite?.[1]?.headers).get('x-mobe-generation')).toBe('generation-2');
  expect(new Headers(nextWrite?.[1]?.headers).get('x-mobe-csrf')).toBe('csrf-generation-2');
  controller.close();
});

it.each(['background rebind', 'changed declaration digest'])('fully reconnects and clears drafts after a %s', async scenario => {
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
  const background = scenario === 'background rebind';
  const h = harness({ stream: false, status: () => ({ ok: true, current: false, ...(!background ? { reason: 'evicted' } : {}) }) });
  const reply = h.options.fetch;
  h.options.fetch = vi.fn<typeof fetch>(async (...args) => {
    const response = await reply(...args);
    if (!String(args[0]).endsWith('/daemon/session') || h.handshakes() === 1) return response;
    const body = await response.json();
    if (background) body.principal = { owner: 'other', actor: 'user:other', node: 'node' };
    else body.catalog.declarationDigest = 'sha256:changed';
    return Response.json(body);
  });
  const drafts = new BrowserDrafts(sessionStorage, false);
  const initial = await connectBrowserBackend(h.options);
  h.options.location.hash = '';
  const address = ['group', 'conversation'] as const;
  const previous = drafts.connect(initial.session)!.store;
  previous.allow([], [{ conversationId: address[1] }]);
  previous.save(address, 'unsent');
  const connected = vi.fn((next: typeof initial) => {
    const fresh = drafts.connect(next.session)!.store;
    fresh.allow([], [{ conversationId: address[1] }]);
    return fresh.read(address);
  });
  stops.push(watchBrowserSession(initial, {
    changing: (reason, clearInputs) => clearInputs ? drafts.clear() : drafts.change(reason),
    connected,
    failed: vi.fn(),
  }, h.options));
  if (!background) {
    vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
    document.dispatchEvent(new Event('visibilitychange'));
  }
  await vi.advanceTimersByTimeAsync(1500);
  expect(connected).toHaveBeenCalledOnce();
  expect(connected.mock.calls[0][0].connection).not.toBe(initial.connection);
  expect(connected.mock.results[0]).toEqual({ type: 'return', value: undefined });
  expect(initial.session.generation).toBe('generation-1');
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

it.each([true, false])('reports the host code when the session is gone (stream: %s)', async stream => {
  const h = harness({ stream, streamReply: () => 'refused', status: () => 401 });
  const { failed, connected } = await start(h);
  await vi.advanceTimersByTimeAsync(1200);
  expect(failed).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ code: 'SESSION_REQUIRED', status: 401 }));
  await vi.advanceTimersByTimeAsync(5000);
  expect(h.statusReads()).toBe(1);
  expect(h.handshakes()).toBe(1);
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
