import { describe, expect, it, vi } from 'vitest';
import { BrowserBootstrapError, connectBrowserBackend, requestSessionStatus, watchBrowserSession } from '../../src/app/backend';

const ORIGIN = 'http://127.0.0.1:4173';
const VIEW = 'view-proof';
const GRANT = 'launch-grant-value';
const DIGEST = 'sha256:catalog';
const METHODS = [
  { name: 'agent.list', callable: true, state: 'available', mutates: false },
  { name: 'agent.create', callable: true, state: 'available', mutates: true },
] as const;

it('retires the old connection and refreshes in place without replaying a business request', async () => {
  vi.useFakeTimers();
  let stop = () => {};
  try {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon' }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, current: true })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, current: false })))
      .mockResolvedValueOnce(sessionResponse({ generation: 'generation-2', csrf: 'csrf-2' }));
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });
    const initial = await connectBrowserBackend(configured);
    configured.location.hash = '';
    const changed = vi.fn();
    const connected = vi.fn();
    const failed = vi.fn();
    stop = watchBrowserSession(initial, { changing: changed, connected, failed }, configured);
    initial.connection.beginTransition?.('logout');
    expect(changed).toHaveBeenCalledOnce();
    expect(changed).toHaveBeenCalledWith('logout');
    await vi.advanceTimersByTimeAsync(1000);
    expect(connected).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1000);
    expect(changed).toHaveBeenCalledOnce();
    expect(connected).toHaveBeenCalledOnce();
    expect(connected.mock.calls[0][0].session.generation).toBe('generation-2');
    expect(failed).not.toHaveBeenCalled();
    await expect(initial.connection.client.agent.create({ name: 'no-replay' } as never)).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED' });
    expect(fetcher.mock.calls.map(([url]) => String(url))).toEqual([
      `${ORIGIN}/daemon/session`, `${ORIGIN}/daemon/session/status`, `${ORIGIN}/daemon/session/status`, `${ORIGIN}/daemon/session`,
    ]);
    expect(JSON.parse(String(fetcher.mock.calls[3][1]?.body))).toEqual({});
    stop();
    await expect(connected.mock.calls[0][0].connection.client.agent.list({})).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED' });
  } finally { stop(); vi.useRealTimers(); }
});

class MemoryStorage {
  readonly values = new Map<string, string>();
  getItem(key: string): string | null { return this.values.get(key) ?? null; }
  setItem(key: string, value: string): void { this.values.set(key, value); }
  removeItem(key: string): void { this.values.delete(key); }
}

it.each(['503', 'network', 'rotation'])('ends recovery after 30 seconds of %s without replaying writes', async mode => {
  vi.useFakeTimers();
  let stop = () => {};
  try {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(sessionResponse({ driver: 'daemon' }))
      .mockImplementation(async () => {
        if (mode === 'network') throw new TypeError('offline');
        return mode === 'rotation'
          ? new Response(JSON.stringify({ ok: true, current: true }))
          : new Response('{}', { status: 503 });
      });
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });
    const initial = await connectBrowserBackend(configured);
    configured.location.hash = '';
    const changing = vi.fn(), connected = vi.fn(), failed = vi.fn();
    stop = watchBrowserSession(initial, { changing, connected, failed }, configured);
    if (mode === 'rotation') initial.connection.beginTransition?.('initialize');
    else await vi.advanceTimersByTimeAsync(1000);
    await vi.advanceTimersByTimeAsync(29_999);
    expect(failed).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(failed).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ code: 'SESSION_RECOVERY_TIMEOUT' }));
    expect(changing).toHaveBeenCalledTimes(mode === 'rotation' ? 1 : 0);
    expect(fetcher.mock.calls.filter(([url]) => new URL(String(url)).pathname === '/daemon/session')).toHaveLength(1);
    expect(connected).not.toHaveBeenCalled();
    const calls = fetcher.mock.calls.length;
    await vi.advanceTimersByTimeAsync(60_000);
    expect(fetcher).toHaveBeenCalledTimes(calls);
    expect(fetcher.mock.calls.every(([url]) => !String(url).includes('/daemon/request/'))).toBe(true);
    await expect(initial.connection.client.agent.create({ name: 'no-replay' } as never)).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED' });
  } finally { stop(); vi.useRealTimers(); }
});

it('ignores a handshake arriving after the recovery deadline', async () => {
  vi.useFakeTimers();
  let stop = () => {};
  try {
    let resolve!: (response: Response) => void;
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon' }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, current: false })))
      .mockImplementation(() => new Promise(done => { resolve = done; }));
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });
    const initial = await connectBrowserBackend(configured);
    configured.location.hash = '';
    const connected = vi.fn(), failed = vi.fn();
    stop = watchBrowserSession(initial, { changing: vi.fn(), connected, failed }, configured);
    initial.connection.beginTransition?.('logout');
    await vi.advanceTimersByTimeAsync(30_000);
    expect(failed).toHaveBeenCalledOnce();
    resolve(sessionResponse({ generation: 'late-generation' }));
    await vi.advanceTimersByTimeAsync(60_000);
    expect(connected).not.toHaveBeenCalled();
    expect(failed).toHaveBeenCalledOnce();
    expect(fetcher).toHaveBeenCalledTimes(3);
  } finally { stop(); vi.useRealTimers(); }
});

it('clears a successful recovery deadline and gives a later transition its own budget', async () => {
  vi.useFakeTimers();
  let stop = () => {};
  try {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon' }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, current: false })))
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon', generation: 'generation-2' }))
      .mockImplementation(async () => new Response(JSON.stringify({ ok: true, current: true })));
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });
    const initial = await connectBrowserBackend(configured);
    configured.location.hash = '';
    const connected = vi.fn(), failed = vi.fn();
    stop = watchBrowserSession(initial, { changing: vi.fn(), connected, failed }, configured);
    initial.connection.beginTransition?.('initialize');
    await vi.advanceTimersByTimeAsync(60_000);
    expect(connected).toHaveBeenCalledOnce();
    expect(failed).not.toHaveBeenCalled();
    connected.mock.calls[0][0].connection.beginTransition('logout');
    await vi.advanceTimersByTimeAsync(29_999);
    expect(failed).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(failed).toHaveBeenCalledOnce();
  } finally { stop(); vi.useRealTimers(); }
});

function sessionResponse(
  overrides: Record<string, unknown> = {},
  catalogOverrides: Record<string, unknown> = {},
): Response {
  return new Response(JSON.stringify({
    schemaVersion: 1,
    ok: true,
    requestId: 'session-request',
    driver: 'contract-mock',
    phase: 'ready',
    view: VIEW,
    generation: 'generation-1',
    csrf: 'csrf-1',
    principal: { owner: 'owner', node: 'node', actor: 'user:owner' },
    catalog: {
      digest: DIGEST,
      declarationDigest: 'sha256:declaration',
      backendEpoch: 'epoch',
      httpContractVersion: 1,
      catalogVersion: '1',
      methodCount: METHODS.length,
      methods: METHODS,
      ...catalogOverrides,
    },
    ...overrides,
  }), { status: 200, headers: { 'content-type': 'application/json' } });
}

function dispatch(method: string, result: unknown = {}): Response {
  return new Response(JSON.stringify({
    schemaVersion: 1,
    ok: true,
    method,
    requestId: `request-${method}`,
    dispatch: 'dispatched',
    result,
  }), { status: 200, headers: { 'content-type': 'application/json', 'x-mobe-catalog-digest': DIGEST } });
}

it.each([['next', 'serving'], ['epoch', 'reconciled']])('refreshes once on %s/%s without replaying the write', async (epoch, phase) => {
  vi.useFakeTimers();
  let stop = () => {};
  try {
    const receipt = dispatch('agent.create', { id: 'accepted' });
    receipt.headers.set('x-mobe-backend-epoch', epoch);
    receipt.headers.set('x-mobe-backend-phase', phase);
    const unchanged = dispatch('agent.list');
    unchanged.headers.set('x-mobe-backend-epoch', 'epoch');
    unchanged.headers.set('x-mobe-backend-phase', 'serving');
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon' }, { backendPhase: 'serving' }))
      .mockResolvedValueOnce(unchanged)
      .mockResolvedValueOnce(receipt)
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon', generation: 'next' }, { backendEpoch: epoch, backendPhase: phase }));
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });
    const initial = await connectBrowserBackend(configured);
    configured.location.hash = '';
    const changing = vi.fn(), connected = vi.fn(), failed = vi.fn();
    stop = watchBrowserSession(initial, { changing, connected, failed }, configured);
    await initial.connection.client.agent.list({});
    expect(changing).not.toHaveBeenCalled();
    await expect(initial.connection.client.agent.create({} as never)).resolves.toEqual({ id: 'accepted' });
    await vi.advanceTimersByTimeAsync(0);
    expect(changing).toHaveBeenCalledExactlyOnceWith('reconnect');
    expect(connected).toHaveBeenCalledExactlyOnceWith(expect.anything(), true);
    expect(failed).not.toHaveBeenCalled();
    expect(fetcher.mock.calls.map(([url]) => String(url))).toEqual([
      `${ORIGIN}/daemon/session`, `${ORIGIN}/daemon/request/agent.list`,
      `${ORIGIN}/daemon/request/agent.create`, `${ORIGIN}/daemon/session`,
    ]);
  } finally { stop(); vi.useRealTimers(); }
});

function catalogHint(response: Response, epoch: string, phase: string): Response {
  response.headers.set('x-mobe-backend-epoch', epoch);
  response.headers.set('x-mobe-backend-phase', phase);
  return response;
}

it.each([
  { principal: { owner: 'other', actor: 'user:other', node: 'node' } },
  { principal: { owner: 'owner', actor: 'user:owner', node: 'other' } },
  { principal: { owner: 'owner', actor: 'user:other', node: 'node' } },
  { phase: 'bootstrap', principal: { owner: null, actor: null, node: null } },
])('does not restore navigation across a principal change %j', async replacement => {
  vi.useFakeTimers();
  let stop = () => {};
  try {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon' }, { backendPhase: 'serving' }))
      .mockResolvedValueOnce(catalogHint(dispatch('agent.list'), 'next', 'serving'))
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon', generation: 'next', ...replacement }));
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });
    const initial = await connectBrowserBackend(configured);
    configured.location.hash = '';
    const connected = vi.fn();
    stop = watchBrowserSession(initial, { changing: vi.fn(), connected, failed: vi.fn() }, configured);
    await initial.connection.client.agent.list({});
    await vi.advanceTimersByTimeAsync(1000);
    expect(connected).toHaveBeenCalledExactlyOnceWith(expect.anything(), false);
  } finally { stop(); vi.useRealTimers(); }
});

it('defers a hint received during a status tick so logout can take priority', async () => {
  vi.useFakeTimers();
  let stop = () => {};
  try {
    let finish!: (response: Response) => void;
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon' }, { backendPhase: 'serving' }))
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
      .mockResolvedValueOnce(catalogHint(dispatch('agent.create', { id: 'accepted' }), 'next', 'serving'));
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });
    const initial = await connectBrowserBackend(configured);
    configured.location.hash = '';
    const changing = vi.fn();
    stop = watchBrowserSession(initial, { changing, connected: vi.fn(), failed: vi.fn() }, configured);
    await vi.advanceTimersByTimeAsync(1000);
    await expect(initial.connection.client.agent.create({} as never)).resolves.toEqual({ id: 'accepted' });
    finish(new Response(JSON.stringify({ ok: true, current: true })));
    await vi.advanceTimersByTimeAsync(0);
    expect(changing).not.toHaveBeenCalled();
    initial.connection.beginTransition?.('logout');
    expect(changing).toHaveBeenCalledExactlyOnceWith('logout');
    expect(fetcher).toHaveBeenCalledTimes(3);
  } finally { stop(); vi.useRealTimers(); }
});

it('drops a catalog handshake overtaken by logout and clears the rotation wait before the next hint', async () => {
  vi.useFakeTimers();
  let stop = () => {};
  try {
    let finish!: (response: Response) => void;
    const handshake = (generation: string) => sessionResponse({ driver: 'daemon', generation }, { backendPhase: 'serving' });
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(handshake('original'))
      .mockResolvedValueOnce(catalogHint(dispatch('agent.list'), 'next', 'serving'))
      .mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, current: true })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, current: false })))
      .mockResolvedValueOnce(handshake('rotated'))
      .mockResolvedValueOnce(catalogHint(dispatch('agent.list'), 'later', 'serving'))
      .mockResolvedValueOnce(handshake('later'));
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });
    const initial = await connectBrowserBackend(configured);
    configured.location.hash = '';
    const changing = vi.fn(), connected = vi.fn(), failed = vi.fn();
    stop = watchBrowserSession(initial, { changing, connected, failed }, configured);
    await initial.connection.client.agent.list({});
    await vi.advanceTimersByTimeAsync(1000);
    initial.connection.beginTransition?.('logout');
    finish(handshake('overtaken'));
    await vi.advanceTimersByTimeAsync(1000);
    expect(changing.mock.calls).toEqual([['reconnect'], ['logout']]);
    expect(connected).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1000);
    expect(connected).toHaveBeenCalledExactlyOnceWith(expect.anything(), false);
    const rotated = connected.mock.calls[0][0] as typeof initial;
    expect(rotated.session.generation).toBe('rotated');
    await rotated.connection.client.agent.list({});
    await vi.advanceTimersByTimeAsync(1000);
    expect(connected.mock.calls[1][0].session.generation).toBe('later');
    expect(failed).not.toHaveBeenCalled();
  } finally { stop(); vi.useRealTimers(); }
});

it('coalesces concurrent hints and ignores a late receipt from the retired connection', async () => {
  vi.useFakeTimers();
  let stop = () => {};
  try {
    let finishLate!: (response: Response) => void;
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon' }, { backendPhase: 'serving' }))
      .mockImplementationOnce(() => new Promise(resolve => { finishLate = resolve; }))
      .mockImplementationOnce(async () => catalogHint(dispatch('agent.list'), 'next', 'serving'))
      .mockImplementationOnce(async () => catalogHint(dispatch('agent.list'), 'next', 'serving'))
      .mockResolvedValueOnce(sessionResponse(
        { driver: 'daemon', generation: 'next', csrf: 'csrf-next' },
        { backendEpoch: 'next', backendPhase: 'serving' },
      ))
      .mockResolvedValueOnce(dispatch('agent.create'))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, current: true })));
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });
    const initial = await connectBrowserBackend(configured);
    configured.location.hash = '';
    const late = initial.connection.client.agent.create({} as never);
    await Promise.all([initial.connection.client.agent.list({}), initial.connection.client.agent.list({})]);
    const changing = vi.fn(), connected = vi.fn(), failed = vi.fn();
    stop = watchBrowserSession(initial, { changing, connected, failed }, configured);
    await vi.advanceTimersByTimeAsync(0);
    expect(changing).toHaveBeenCalledExactlyOnceWith('reconnect');
    expect(connected).toHaveBeenCalledOnce();
    const next = connected.mock.calls[0][0] as typeof initial;
    expect(next.session).toMatchObject({ view: VIEW, generation: 'next', csrf: 'csrf-next' });
    await expect(initial.connection.client.agent.list({})).rejects.toMatchObject({ code: 'BACKEND_CONNECTION_RETIRED' });
    finishLate(catalogHint(dispatch('agent.create', { id: 'late' }), 'stale', 'restoring'));
    await expect(late).resolves.toEqual({ id: 'late' });
    await next.connection.client.agent.create({} as never);
    expect(new Headers(fetcher.mock.calls[5][1]?.headers).get('x-mobe-csrf')).toBe('csrf-next');
    await vi.advanceTimersByTimeAsync(1000);
    expect(changing).toHaveBeenCalledOnce();
    expect(connected).toHaveBeenCalledOnce();
    expect(failed).not.toHaveBeenCalled();
    expect(fetcher.mock.calls.map(([url]) => new URL(String(url)).pathname)).toEqual([
      '/daemon/session', '/daemon/request/agent.create', '/daemon/request/agent.list', '/daemon/request/agent.list',
      '/daemon/session', '/daemon/request/agent.create', '/daemon/session/status',
    ]);
  } finally { stop(); vi.useRealTimers(); }
});

it.each(['logout', 'initialize', 'reconnect'] as const)('a catalog hint preserves the explicit %s rotation wait', async reason => {
  vi.useFakeTimers();
  let stop = () => {};
  try {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon' }, { backendPhase: 'serving' }))
      .mockResolvedValueOnce(catalogHint(dispatch('agent.list'), 'next', 'bootstrap'))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, current: true })))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, current: false })))
      .mockResolvedValueOnce(sessionResponse({ driver: 'daemon', generation: 'next' }));
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });
    const initial = await connectBrowserBackend(configured);
    configured.location.hash = '';
    const changing = vi.fn(), connected = vi.fn(), failed = vi.fn();
    stop = watchBrowserSession(initial, { changing, connected, failed }, configured);
    await initial.connection.client.agent.list({});
    initial.connection.beginTransition?.(reason);
    await vi.advanceTimersByTimeAsync(1000);
    expect(changing).toHaveBeenCalledExactlyOnceWith(reason);
    expect(connected).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1000);
    expect(connected).toHaveBeenCalledOnce();
    expect(failed).not.toHaveBeenCalled();
    expect(fetcher.mock.calls.map(([url]) => new URL(String(url)).pathname)).toEqual([
      '/daemon/session', '/daemon/request/agent.list', '/daemon/session/status', '/daemon/session/status', '/daemon/session',
    ]);
  } finally { stop(); vi.useRealTimers(); }
});

it.each([
  ['old daemon host', 'daemon', undefined],
  ['invalid daemon phase', 'daemon', 'ready'],
  ['contract mock', 'contract-mock', 'serving'],
])('uses the existing status watcher for %s', async (_label, driver, backendPhase) => {
  vi.useFakeTimers();
  let stop = () => {};
  try {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({ driver }, { backendPhase }))
      .mockResolvedValueOnce(catalogHint(dispatch('agent.list'), 'next', 'reconciled'))
      .mockResolvedValueOnce(new Response(JSON.stringify({ ok: true, current: true })));
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });
    const initial = await connectBrowserBackend(configured);
    configured.location.hash = '';
    const changing = vi.fn(), connected = vi.fn(), failed = vi.fn();
    stop = watchBrowserSession(initial, { changing, connected, failed }, configured);
    expect(initial.session.catalog.backendPhase).toBeUndefined();
    await initial.connection.client.agent.list({});
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetcher.mock.calls.map(([url]) => new URL(String(url)).pathname)).toEqual([
      '/daemon/session', '/daemon/request/agent.list', '/daemon/session/status',
    ]);
    expect(changing).not.toHaveBeenCalled();
    expect(connected).not.toHaveBeenCalled();
    expect(failed).not.toHaveBeenCalled();
  } finally { stop(); vi.useRealTimers(); }
});

function options(input: {
  readonly hash?: string;
  readonly storage?: MemoryStorage;
  readonly fetch: typeof fetch;
}) {
  const storage = input.storage ?? new MemoryStorage();
  const replaceState = vi.fn();
  return {
    fetch: input.fetch,
    storage,
    history: { replaceState },
    location: { origin: ORIGIN, hash: input.hash ?? '', pathname: '/', search: '' },
    replaceState,
  };
}

describe('browser same-origin bootstrap', () => {
  it('posts the session status probe with the pinned request shape and returns the raw response', async () => {
    const raw = new Response('{}', { status: 503 });
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(raw);
    const response = await requestSessionStatus(
      { view: 'view-1', generation: 'gen-1' },
      { fetch: fetcher, location: { origin: ORIGIN } as Location },
    );
    expect(response).toBe(raw);
    const [url, init] = fetcher.mock.calls[0];
    expect(String(url)).toBe(`${ORIGIN}/daemon/session/status`);
    expect(init).toMatchObject({
      method: 'POST',
      credentials: 'omit',
      redirect: 'error',
      cache: 'no-store',
      headers: { 'content-type': 'application/json', 'x-mobe-view': 'view-1', 'x-mobe-generation': 'gen-1' },
      body: '{}',
    });
    expect(init?.signal).toBeInstanceOf(AbortSignal);
  });

  it('scrubs the fragment grant immediately and carries no bearer to browser calls', async () => {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse())
      .mockResolvedValueOnce(dispatch('agent.list'))
      .mockResolvedValueOnce(dispatch('agent.create'));
    const configured = options({ hash: `#grant=${GRANT}`, fetch: fetcher });

    const bootstrap = await connectBrowserBackend(configured);
    expect(bootstrap.connection.descriptor.verifiedWrites).toEqual(['agent.create']);
    expect(bootstrap.connection.descriptor.principalActor).toBe('user:owner');
    expect(bootstrap.connection.descriptor).not.toHaveProperty('csrf');
    expect(bootstrap.connection.descriptor).not.toHaveProperty('owner');
    expect(configured.replaceState).toHaveBeenCalledWith(null, '', '/');
    expect(configured.storage.values.get('mobe.gui.session-view')).toBe(VIEW);
    expect(JSON.stringify([...configured.storage.values])).not.toContain(GRANT);

    const firstInit = fetcher.mock.calls[0][1];
    expect(String(fetcher.mock.calls[0][0])).toBe(`${ORIGIN}/daemon/session`);
    expect(firstInit).toMatchObject({ method: 'POST', credentials: 'omit', body: JSON.stringify({ grant: GRANT }) });
    const handshakeHeaders = new Headers(firstInit?.headers);
    expect(handshakeHeaders.get('x-mobe-view')).toBeNull();
    expect(handshakeHeaders.get('authorization')).toBeNull();

    await bootstrap.connection.client.agent.list({});
    await bootstrap.connection.client.agent.create({ name: 'reader' } as never);

    const readInit = fetcher.mock.calls[1][1];
    const readHeaders = new Headers(readInit?.headers);
    expect(readInit).toMatchObject({ credentials: 'omit' });
    expect(readHeaders.get('x-mobe-view')).toBe(VIEW);
    expect(readHeaders.get('x-mobe-generation')).toBe('generation-1');
    expect(readHeaders.get('x-mobe-catalog-digest')).toBe(DIGEST);
    expect(readHeaders.get('x-mobe-csrf')).toBeNull();
    expect(readHeaders.get('authorization')).toBeNull();

    const writeHeaders = new Headers(fetcher.mock.calls[2][1]?.headers);
    expect(writeHeaders.get('x-mobe-csrf')).toBe('csrf-1');
    expect(writeHeaders.get('authorization')).toBeNull();
  });

  it('decides CSRF from the session method list, not from the build metadata', async () => {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({}, {
        methods: [
          { name: 'agent.list', callable: true, state: 'available', mutates: true },
          { name: 'agent.create', callable: true, state: 'available', mutates: false },
        ],
      }))
      .mockResolvedValueOnce(dispatch('agent.list'))
      .mockResolvedValueOnce(dispatch('agent.create'));
    const bootstrap = await connectBrowserBackend(options({ hash: `#grant=${GRANT}`, fetch: fetcher }));
    expect(bootstrap.connection.descriptor.verifiedWrites).toEqual(['agent.list']);

    await bootstrap.connection.client.agent.list({});
    await bootstrap.connection.client.agent.create({ name: 'reader' } as never);

    expect(new Headers(fetcher.mock.calls[1][1]?.headers).get('x-mobe-csrf')).toBe('csrf-1');
    expect(new Headers(fetcher.mock.calls[2][1]?.headers).get('x-mobe-csrf')).toBeNull();
  });

  it.each([
    ['a grant handshake', `#grant=${GRANT}`, false],
    ['a refresh handshake', '', true],
  ])('declares the session contract version on %s and accepts a response that carries sessionContract', async (_label, hash, stored) => {
    const storage = new MemoryStorage();
    if (stored) storage.setItem('mobe.gui.session-view', VIEW);
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({ sessionContract: { version: 1, min: 1, max: 1 } }));
    const bootstrap = await connectBrowserBackend(options({ hash, storage, fetch: fetcher }));
    expect(bootstrap.session.view).toBe(VIEW);
    expect(new Headers(fetcher.mock.calls[0][1]?.headers).get('x-mobe-session-contract')).toBe('2');
  });

  it('declares the version on the handshake only', async () => {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse())
      .mockResolvedValueOnce(dispatch('agent.list'));
    const bootstrap = await connectBrowserBackend(options({ hash: `#grant=${GRANT}`, fetch: fetcher }));
    await bootstrap.connection.client.agent.list({});
    expect(new Headers(fetcher.mock.calls[1][1]?.headers).get('x-mobe-session-contract')).toBeNull();
  });

  it('shows the host refusal of an unsupported contract version without guessing', async () => {
    const refusal = new Response(JSON.stringify({
      schemaVersion: 1, ok: false, requestId: 'gui-1', code: 'SESSION_CONTRACT_UNSUPPORTED',
      message: 'unsupported session contract', dispatch: 'not-dispatched', data: { min: 2, max: 3 },
    }), { status: 409, headers: { 'content-type': 'application/json' } });
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(refusal);
    await expect(connectBrowserBackend(options({ hash: `#grant=${GRANT}`, fetch: fetcher })))
      .rejects.toMatchObject({ code: 'SESSION_CONTRACT_UNSUPPORTED', status: 409 });
    expect(fetcher).toHaveBeenCalledTimes(1);
  });

  it('resumes the same view after reload and adopts the rotated generation', async () => {
    const storage = new MemoryStorage();
    storage.setItem('mobe.gui.session-view', VIEW);
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({ generation: 'generation-2', csrf: 'csrf-2' }))
      .mockResolvedValueOnce(dispatch('agent.list'));

    const configured = options({ storage, fetch: fetcher });
    const bootstrap = await connectBrowserBackend(configured);
    expect(configured.replaceState).not.toHaveBeenCalled();
    expect(fetcher.mock.calls[0][1]).toMatchObject({ body: '{}', credentials: 'omit' });
    expect(new Headers(fetcher.mock.calls[0][1]?.headers).get('x-mobe-view')).toBe(VIEW);

    await bootstrap.connection.client.agent.list({});
    expect(new Headers(fetcher.mock.calls[1][1]?.headers).get('x-mobe-generation')).toBe('generation-2');
    expect(storage.getItem('mobe.gui.session-view')).toBe(VIEW);
  });

  it('retries a not-dispatched HTTP_BUSY refresh handshake without retrying unknown dispatch', async () => {
    vi.useFakeTimers();
    try {
      const busy = () => new Response(JSON.stringify({ ok: false, code: 'HTTP_BUSY', message: 'busy', dispatch: 'not-dispatched' }), { status: 502 });
      const storage = new MemoryStorage();
      storage.setItem('mobe.gui.session-view', VIEW);
      const fetcher = vi.fn<typeof fetch>()
        .mockResolvedValueOnce(busy())
        .mockResolvedValueOnce(sessionResponse({ generation: 'generation-2' }));
      const opening = connectBrowserBackend(options({ storage, fetch: fetcher }));
      await vi.advanceTimersByTimeAsync(250);
      const bootstrap = await opening;
      expect(bootstrap.session.generation).toBe('generation-2');
      expect(fetcher).toHaveBeenCalledTimes(2);

      const unknown = vi.fn<typeof fetch>().mockResolvedValueOnce(new Response(
        JSON.stringify({ ok: false, code: 'HTTP_BUSY', message: 'busy', dispatch: 'unknown' }),
        { status: 502 },
      ));
      const unknownStorage = new MemoryStorage();
      unknownStorage.setItem('mobe.gui.session-view', VIEW);
      await expect(connectBrowserBackend(options({ storage: unknownStorage, fetch: unknown })))
        .rejects.toMatchObject({ code: 'HTTP_BUSY', status: 502 });
      expect(unknown).toHaveBeenCalledTimes(1);
    } finally { vi.useRealTimers(); }
  });

  it('fails closed without a launcher grant or retained view', async () => {
    const fetcher = vi.fn<typeof fetch>();
    const configured = options({ fetch: fetcher });
    await expect(connectBrowserBackend(configured)).rejects.toMatchObject({
      code: 'SESSION_REQUIRED',
    } satisfies Partial<BrowserBootstrapError>);
    expect(fetcher).not.toHaveBeenCalled();
  });

  it.each([
    ['SESSION_REQUIRED', 401, VIEW],
    ['ORIGIN_REJECTED', 403, null],
  ])('after a refused refresh with %s (%s) the stored proof is %s', async (code, status, kept) => {
    const storage = new MemoryStorage();
    storage.setItem('mobe.gui.session-view', VIEW);
    const fetcher = vi.fn<typeof fetch>().mockImplementation(async () => new Response(JSON.stringify({
      schemaVersion: 1, ok: false, requestId: 'refused', code, message: 'refused', dispatch: 'not-dispatched',
    }), { status }));
    const configured = options({ storage, fetch: fetcher });
    await expect(connectBrowserBackend(configured)).rejects.toMatchObject({ code, status });
    expect(storage.getItem('mobe.gui.session-view')).toBe(kept);
  });

  it('rejects a refreshed view mismatch and removes the stale proof', async () => {
    const storage = new MemoryStorage();
    storage.setItem('mobe.gui.session-view', 'old-view');
    const configured = options({
      storage,
      fetch: vi.fn<typeof fetch>().mockResolvedValueOnce(sessionResponse({ view: 'other-view' })),
    });
    await expect(connectBrowserBackend(configured)).rejects.toMatchObject({ code: 'SESSION_VIEW_MISMATCH' });
    expect(storage.getItem('mobe.gui.session-view')).toBeNull();
  });

  it('rejects a session response with the wrong envelope schema', async () => {
    const configured = options({
      hash: `#grant=${GRANT}`,
      fetch: vi.fn<typeof fetch>().mockResolvedValueOnce(sessionResponse({ schemaVersion: 2 })),
    });
    await expect(connectBrowserBackend(configured)).rejects.toMatchObject({
      code: 'BOOTSTRAP_INVALID_RESPONSE',
    });
  });

  it('scrubs malformed launch fragments before refusing them', async () => {
    const configured = options({
      hash: '#grant=first&grant=second',
      fetch: vi.fn<typeof fetch>(),
    });
    await expect(connectBrowserBackend(configured)).rejects.toMatchObject({ code: 'LAUNCH_GRANT_INVALID' });
    expect(configured.replaceState).toHaveBeenCalledWith(null, '', '/');
    expect(configured.fetch).not.toHaveBeenCalled();
  });

  it('rejects a method that is absent from the pinned catalog before dispatch', async () => {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({}, {
        methods: [
          { name: 'agent.list', callable: true, state: 'available', mutates: false },
          { name: 'message.query', callable: true, state: 'available', mutates: false },
        ],
      }));
    const bootstrap = await connectBrowserBackend(options({ hash: `#grant=${GRANT}`, fetch: fetcher }));
    expect(bootstrap.connection.methodStatus('agent.create')).toMatchObject({
      available: false,
      code: 'METHOD_NOT_FOUND',
    });
    await expect(bootstrap.connection.client.agent.create({ name: 'blocked' }))
      .rejects.toMatchObject({ code: 'METHOD_NOT_FOUND', dispatch: 'not-dispatched' });
    expect(fetcher).toHaveBeenCalledTimes(1);
    fetcher.mockResolvedValueOnce(dispatch('agent.list', { agents: [], agentsWithoutRoutine: [] }));
    await expect(bootstrap.connection.client.agent.list({})).resolves.toMatchObject({ agents: [] });
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it('rejects a non-callable method while retaining a readable sibling', async () => {
    const fetcher = vi.fn<typeof fetch>()
      .mockResolvedValueOnce(sessionResponse({}, {
        methods: [
          { name: 'agent.list', callable: true, state: 'available', mutates: false },
          { name: 'agent.create', callable: false, state: 'unavailable', mutates: true },
        ],
      }));
    const bootstrap = await connectBrowserBackend(options({ hash: `#grant=${GRANT}`, fetch: fetcher }));
    expect(bootstrap.connection.methodStatus('agent.create')).toMatchObject({
      available: false,
      code: 'METHOD_NOT_CALLABLE',
    });
    await expect(bootstrap.connection.client.agent.create({ name: 'blocked' }))
      .rejects.toMatchObject({ code: 'METHOD_NOT_CALLABLE', dispatch: 'not-dispatched' });
    expect(fetcher).toHaveBeenCalledTimes(1);
    fetcher.mockResolvedValueOnce(dispatch('agent.list', { agents: [], agentsWithoutRoutine: [] }));
    await expect(bootstrap.connection.client.agent.list({})).resolves.toMatchObject({ agents: [] });
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
});

describe('developer tools capability in the session response', () => {
  async function sessionWith(overrides: Record<string, unknown>) {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValueOnce(sessionResponse(overrides));
    return (await connectBrowserBackend(options({ hash: `#grant=${GRANT}`, fetch: fetcher }))).session;
  }

  it('reads devTools.apiDocs when the host reports it', async () => {
    expect((await sessionWith({ devTools: { apiDocs: true } })).devTools).toEqual({ apiDocs: true });
    expect((await sessionWith({ devTools: { apiDocs: false } })).devTools).toEqual({ apiDocs: false });
  });

  it('leaves devTools undefined when the host does not report it', async () => {
    expect((await sessionWith({})).devTools).toBeUndefined();
  });

  it.each([
    ['a string', 'x'],
    ['an array', [true]],
    ['null', null],
    ['a non-boolean apiDocs', { apiDocs: 'yes' }],
    ['a missing apiDocs', {}],
  ])('ignores %s without failing the session', async (_label, devTools) => {
    expect((await sessionWith({ devTools })).devTools).toBeUndefined();
  });
});
