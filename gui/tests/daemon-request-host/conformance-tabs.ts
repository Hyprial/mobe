import { describe, expect, it } from 'vitest';
import { GRANT, browserHeaders, call, catalog, cleanups, config, host, listen, methodSuccess, ready, sendJson } from './host-harness';

const digest = 'sha256:tabs';
const methods = [
  { name: 'agent.list', state: 'available', callable: true, mutates: false },
  { name: 'agent.create', state: 'available', callable: true, mutates: true },
  { name: 'daemon.subscribe', state: 'available', callable: true, mutates: false, mode: 'server-stream' },
];

export function registerTabConformance(): void {
  describe.each(['daemon', 'contract-mock'] as const)('v2 tab sessions over HTTP (%s)', (driver) => {
    async function start(overrides?: Parameters<typeof config>[1]) {
      const endpoint = await listen((request, response) => {
        if (request.url === '/readyz') return sendJson(response, 200, ready({ catalog: {
          fresh: true, catalogDigest: digest, declarationDigest: 'sha256:declarations',
        } }));
        if (request.url === '/daemon/request') return sendJson(response, 200, catalog({ catalogDigest: digest, methods }));
        if (request.url === '/healthz') return sendJson(response, 200, { ok: true });
        if (request.url === '/mock/contract') return sendJson(response, 200, {
          mock: true, contractDigest: digest,
          methods: Object.fromEntries(methods.map(({ name, mutates, mode }) => [name, { mutates, stream: !!mode, scenarios: [] }])),
        });
        const name = request.url?.split('/').at(-1) ?? '';
        if (name === 'daemon.subscribe') {
          response.writeHead(200, { 'content-type': 'text/event-stream', 'x-mobe-catalog-digest': digest });
          response.write('event: reset\ndata: {}\n\n');
          return;
        }
        sendJson(response, 200, methodSuccess(name));
      });
      return host(config(endpoint, { driver, ...overrides }));
    }

    const handshake = (origin: string, body: object, headers: Record<string, string> = { 'x-mobe-session-contract': '2' }) =>
      call(origin, '/daemon/session', { method: 'POST', body, headers, omitVersion: true });

    async function issue(origin: string, view?: unknown) {
      const response = await handshake(origin, view ? {} : { grant: GRANT }, {
        'x-mobe-session-contract': '2', ...(view ? { 'x-mobe-view': String(view) } : {}),
      });
      expect(response.status).toBe(200);
      expect(response.headers['set-cookie']).toBeUndefined();
      expect(response.json).not.toHaveProperty('expiresAt');
      return response.json!;
    }

    const status = (origin: string, headers: Record<string, string>) =>
      call(origin, '/daemon/session/status', { method: 'POST', body: {}, headers });

    async function subscribe(origin: string, headers: Record<string, string>) {
      const controller = new AbortController();
      cleanups.push(() => controller.abort());
      const response = await fetch(`${origin}/daemon/request/daemon.subscribe`, {
        method: 'POST', body: '{}', signal: controller.signal,
        headers: { ...headers, origin, 'content-type': 'application/json', accept: 'text/event-stream' },
      });
      expect(response.status).toBe(200);
      const reader = response.body!.getReader();
      expect(new TextDecoder().decode((await reader.read()).value)).toContain('event: reset');
      return reader;
    }

    it.each(['status', 'subscription'])('evicts by recency after touching the oldest tab via %s', async touch => {
      const { origin } = await start();
      const a = await issue(origin);
      const b = await issue(origin, a.view);
      const ah = browserHeaders(a);
      const bh = browserHeaders(b);
      const aStream = touch === 'status' ? await subscribe(origin, ah) : undefined;
      const bStream = await subscribe(origin, bh);
      const bEnded = bStream.read();
      const refreshed = await issue(origin, a.view);
      expect(refreshed.view).toBe(a.view);
      expect(refreshed.generation).not.toBe(a.generation);
      expect((await call(origin, '/daemon/readyz', { headers: bh })).status).toBe(200);
      const write = (headers: Record<string, string>) => call(origin, '/daemon/request/agent.create', { method: 'POST', body: {}, headers });
      expect((await write({ ...bh, 'x-mobe-csrf': String(a.csrf) })).json?.code).toBe('CSRF_REJECTED');
      expect((await write(bh)).status).toBe(200);
      expect((await status(origin, bh)).json?.current).toBe(true);
      expect((await status(origin, browserHeaders(refreshed))).json?.current).toBe(true);
      for (let index = 0; index < 5; index += 1) await issue(origin, a.view);
      if (touch === 'status') expect((await status(origin, ah)).json?.current).toBe(true);
      const aEnded = observeSettlement((aStream ?? await subscribe(origin, ah)).read());
      const ninth = await issue(origin, a.view);
      expect((await status(origin, bh)).json).toMatchObject({ current: false, reason: 'evicted' });
      expect(await bEnded).toEqual({ done: true, value: undefined });
      expect(aEnded()).toBe(false);
      expect((await status(origin, ah)).json?.current).toBe(true);
      expect((await write(bh)).json).toMatchObject({ code: 'SESSION_REQUIRED', dispatch: 'not-dispatched' });
      expect((await call(origin, '/daemon/readyz', { headers: browserHeaders(ninth) })).status).toBe(200);
    });

    it('revokes every session on logout and ignores old cookies', async () => {
      const { origin } = await start();
      const a = await issue(origin);
      const b = await issue(origin, a.view);
      const cookies = { cookie: 'mobe_gui_control=legacy; mobe_gui_session=%zz' };
      expect((await call(origin, '/daemon/readyz', { headers: cookies })).status).toBe(401);
      expect((await call(origin, '/daemon/readyz', { headers: { ...cookies, ...browserHeaders(a) } })).status).toBe(200);
      const logout = await call(origin, '/daemon/session/logout', { method: 'POST', body: {}, headers: browserHeaders(b) });
      expect(logout.status).toBe(200);
      expect(logout.headers['set-cookie']).toBeUndefined();
      const refused = await status(origin, browserHeaders(a));
      expect(refused.status).toBe(401);
      expect(refused.json).not.toHaveProperty('reason');
      expect((await handshake(origin, {}, { 'x-mobe-session-contract': '2', 'x-mobe-view': String(a.view) })).status).toBe(401);
    });

    it('rejects v1 without spending the grant and unifies invalid, used and expired grants', async () => {
      const gateway = await start({ launchTtlMs: 1_000 });
      for (const headers of [{}, { 'x-mobe-session-contract': '1' }] as Record<string, string>[]) {
        const refused = await handshake(gateway.origin, { grant: GRANT }, headers);
        expect(refused.status).toBe(409);
        expect(refused.json).toMatchObject({ code: 'SESSION_CONTRACT_UNSUPPORTED',
          message: 'The page and service are from different versions. Please update both to the same commit.',
          data: { min: 2, max: 2 }, });
      }
      await issue(gateway.origin);
      const expired = await start({ launchTtlMs: 1_000 });
      await expired.advance(1_100);
      const responses = await Promise.all([
        handshake(gateway.origin, { grant: GRANT }), handshake(gateway.origin, { grant: 'wrong' }),
        handshake(expired.origin, { grant: GRANT }),
      ]);
      for (const refusal of responses) {
        expect(refusal.status).toBe(403);
        expect(refusal.json).toMatchObject({ code: 'LAUNCH_GRANT_INVALID', message: responses[0].json?.message });
      }
    });
  });
}

function observeSettlement<T>(promise: Promise<T>): () => boolean {
  let settled = false;
  void promise.then(() => { settled = true; }, () => { settled = true; });
  return () => settled;
}
