/**
 * Decision record (GUI session contract v2 conformance, 2026-11-15)
- These cases pin the session model of contract/gui-session/README.md sections
  3, 4, 5, 11 and 13 black-box, through the Python host started by
  ../support/python-host.ts. Each case states the contract rule it pins.
- Only the launch-grant cases wait, on the 1 000 ms minimum TTL. Sessions have
  no time limit; that a view outlives the old 12 hours needs an injected clock
  and is pinned in process, in
  tests/shell/gui/host.
 */

import { describe, expect, it } from 'vitest';
import { existsSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import {
  GRANT, PRINCIPAL, browserHeaders, call, cleanups, config, conforms,
  host, open, rawCall, upstream,
} from './host-harness';


export function registerSessionConformance(): void {
  describe('session and view lifetime (README section 4)', () => {
    it('omits expiry and Set-Cookie at mint and at refresh', async () => {
      const target = await upstream();
      const gateway = await host(config(target.endpoint));
      const opened = await open(gateway.origin);
      const refreshed = await call(gateway.origin, '/daemon/session', {
        method: 'POST', body: {}, headers: {
          'x-mobe-view': String(opened.session.view),
        },
      });
      expect(refreshed.status).toBe(200);
      for (const [response, session] of [[opened.response, opened.session], [refreshed, refreshed.json]] as const) {
        expect(session).not.toHaveProperty('expiresAt');
        expect(response.headers['set-cookie']).toBeUndefined();
      }
    });

    it('ends every session with the host process', async () => {
      const target = await upstream();
      const first = await host(config(target.endpoint));
      const opened = await open(first.origin);
      const second = await host(config(target.endpoint));
      const late = await call(second.origin, '/daemon/session', {
        method: 'POST', body: {}, headers: {
          'x-mobe-view': String(opened.session.view),
        },
      });
      expect(late.status).toBe(401);
      expect(late.json).toMatchObject({ code: 'SESSION_REQUIRED', dispatch: 'not-dispatched' });
    });

    it('serves the launcher principal in the exact serving shape', async () => {
      const target = await upstream();
      const gateway = await host(config(target.endpoint));
      const opened = await open(gateway.origin);
      expect(opened.session.principal).toEqual({
        kind: 'serving', owner: PRINCIPAL.owner, node: PRINCIPAL.node, actor: PRINCIPAL.actor,
      });
      expect(opened.session.phase).toBe('ready');
      conforms('sessionResponse', opened.session);
    });
  });

  describe('the one-time launch grant (README section 3)', () => {
    it('refuses a used grant after its TTL with the same code as a wrong grant', async () => {
      const target = await upstream();
      const gateway = await host(config(target.endpoint, { launchTtlMs: 1_000 }));
      expect((await open(gateway.origin)).response.status).toBe(200);
      await gateway.advance(1_100);
      const repeated = await call(gateway.origin, '/daemon/session', { method: 'POST', body: { grant: GRANT } });
      expect(repeated.status).toBe(403);
      expect(repeated.json).toMatchObject({ code: 'LAUNCH_GRANT_INVALID', dispatch: 'not-dispatched' });
      const wrong = await call(gateway.origin, '/daemon/session', { method: 'POST', body: { grant: 'wrong' } });
      expect(wrong.status).toBe(403);
      expect(wrong.json).toMatchObject({ code: 'LAUNCH_GRANT_INVALID' });
    });

    it('treats a grant presented before the publication marker exists as expired, then usable once it appears', async () => {
      const target = await upstream();
      const directory = mkdtempSync(join(tmpdir(), 'gui-launch-'));
      cleanups.push(() => rmSync(directory, { recursive: true, force: true }));
      const publicationPath = join(directory, 'launch.ready');
      const gateway = await host(config(target.endpoint, { publicationPath }));
      const early = await call(gateway.origin, '/daemon/session', { method: 'POST', body: { grant: GRANT } });
      expect(early.status).toBe(403);
      expect(early.json).toMatchObject({ code: 'LAUNCH_GRANT_INVALID', dispatch: 'not-dispatched' });
      const wrong = await call(gateway.origin, '/daemon/session', { method: 'POST', body: { grant: 'wrong' } });
      expect(wrong.status).toBe(403);
      expect(target.captured).toHaveLength(0);

      writeFileSync(publicationPath, '', { mode: 0o600 });
      const opened = await open(gateway.origin);
      expect(opened.response.status).toBe(200);
      expect(existsSync(publicationPath)).toBe(false);
    });

    it('does not consume the grant when the upstream probe fails', async () => {
      const options = { readyStatus: 503 as number | undefined, readyPayload: { ok: false, code: 'DAEMON_RESTORING' } as Record<string, unknown> | undefined };
      const target = await upstream(options);
      const directory = mkdtempSync(join(tmpdir(), 'gui-launch-'));
      cleanups.push(() => rmSync(directory, { recursive: true, force: true }));
      const handoffPath = join(directory, 'launch.url');
      writeFileSync(handoffPath, 'http://127.0.0.1/#grant=private', { mode: 0o600 });
      const gateway = await host(config(target.endpoint, { handoffPath }));
      const failed = await call(gateway.origin, '/daemon/session', { method: 'POST', body: { grant: GRANT } });
      expect(failed.status).toBe(503);
      expect(failed.json).toMatchObject({ code: 'HTTP_NOT_READY' });
      expect(failed.headers['set-cookie']).toBeUndefined();
      expect(existsSync(handoffPath)).toBe(true);

      options.readyStatus = undefined;
      options.readyPayload = undefined;
      const retried = await open(gateway.origin);
      expect(retried.response.status).toBe(200);
      expect(existsSync(handoffPath)).toBe(false);
    });

    it('answers a malformed initial body before it looks at the grant', async () => {
      const target = await upstream();
      const gateway = await host(config(target.endpoint));
      for (const body of [{ grant: GRANT, extra: 1 }, { grant: '' }, { grant: 5 }, { other: 1 }]) {
        const refused = await call(gateway.origin, '/daemon/session', { method: 'POST', body });
        expect(refused.status, JSON.stringify(body)).toBe(400);
        expect(refused.json).toMatchObject({ code: 'INVALID_REQUEST', dispatch: 'not-dispatched' });
      }
      expect(target.captured).toHaveLength(0);
      expect((await open(gateway.origin)).response.status).toBe(200);
    });
  });

  describe('contract version negotiation (README section 13)', () => {
    it('refuses an unsupported or malformed version before the grant, the probe and consumption', async () => {
      const target = await upstream();
      const gateway = await host(config(target.endpoint));
      const send = (version: string | string[], body: unknown = { grant: GRANT }, extra: Record<string, string> = {}) => call(
        gateway.origin, '/daemon/session', {
          method: 'POST', body, headers: { 'x-mobe-session-contract': version, ...extra },
        },
      );
      const refusals: Array<string | string[]> = ['1', '99999999999999999999', 'abc', '1.0', '', '-1', '+1', '0', '01', ['2', '2']];
      for (const version of refusals) {
        const refused = await send(version);
        expect(refused.status, JSON.stringify(version)).toBe(409);
        expect(refused.json).toMatchObject({
          ok: false, code: 'SESSION_CONTRACT_UNSUPPORTED', dispatch: 'not-dispatched', data: { min: 2, max: 2 },
        });
        conforms('hostError', refused.json);
      }
      expect((await send('1', { grant: 'wrong-grant' })).json?.code).toBe('SESSION_CONTRACT_UNSUPPORTED');
      expect((await send('1', { grant: 5 })).json?.code).toBe('INVALID_REQUEST');
      const media = await send('1', undefined, { 'content-type': 'text/plain' });
      expect(media.json?.code).toBe('HTTP_UNSUPPORTED_MEDIA_TYPE');
      expect(target.captured).toHaveLength(0);

      const accepted = await send('2');
      expect(accepted.status).toBe(200);
      expect(accepted.json?.sessionContract).toEqual({ version: 2, min: 2, max: 2 });
      conforms('sessionResponse', accepted.json);
      expect(target.captured).toHaveLength(2);

      const refresh = await send('1', {}, { 'x-mobe-view': String(accepted.json?.view) });
      expect(refresh.status).toBe(409);
      expect(refresh.json).toMatchObject({ code: 'SESSION_CONTRACT_UNSUPPORTED' });
      expect(target.captured).toHaveLength(2);
    });

    it('treats an absent version as unsupported and preserves the grant', async () => {
      const target = await upstream();
      const gateway = await host(config(target.endpoint));
      const refused = await open(gateway.origin, { omitVersion: true });
      expect(refused.response.status).toBe(409);
      expect(refused.session.code).toBe('SESSION_CONTRACT_UNSUPPORTED');
      expect(target.captured).toHaveLength(0);
      expect((await open(gateway.origin)).response.status).toBe(200);
    });
  });

  describe('refresh, status and logout bodies (README sections 4 and 5)', () => {
    it('changes nothing when a refresh is refused', async () => {
      const options = { readyStatus: undefined as number | undefined, readyPayload: undefined as Record<string, unknown> | undefined };
      const target = await upstream(options);
      const gateway = await host(config(target.endpoint));
      const opened = await open(gateway.origin);
      const headers = browserHeaders(opened.session);
      options.readyStatus = 503;
      options.readyPayload = { ok: false, code: 'DAEMON_RESTORING' };
      const refused = await call(gateway.origin, '/daemon/session', { method: 'POST', body: {}, headers });
      expect(refused.status).toBe(503);
      expect(refused.json).toMatchObject({ code: 'HTTP_NOT_READY' });
      options.readyStatus = undefined;
      options.readyPayload = undefined;
      const status = await call(gateway.origin, '/daemon/session/status', { method: 'POST', body: {}, headers });
      expect(status.json?.current).toBe(true);
      expect((await call(gateway.origin, '/daemon/readyz', { headers })).status).toBe(200);
    });

    it('requires the exact empty object for refresh and status, and any object for logout', async () => {
      const target = await upstream();
      const gateway = await host(config(target.endpoint));
      const opened = await open(gateway.origin);
      const headers = browserHeaders(opened.session);
      const refresh = await call(gateway.origin, '/daemon/session', { method: 'POST', body: { extra: 1 }, headers });
      expect(refresh.status).toBe(400);
      expect(refresh.json).toMatchObject({ code: 'INVALID_REQUEST', dispatch: 'not-dispatched' });
      const status = await call(gateway.origin, '/daemon/session/status', { method: 'POST', body: { extra: 1 }, headers });
      expect(status.status).toBe(400);
      expect(status.json).toMatchObject({ code: 'INVALID_REQUEST' });
      const logout = await call(gateway.origin, '/daemon/session/logout', { method: 'POST', body: { extra: 1 }, headers });
      expect(logout.status).toBe(200);
      expect(logout.json).toMatchObject({ ok: true, revoked: true });
      expect(logout.headers['set-cookie']).toBeUndefined();
    });

    it('reports status without contacting the upstream, false without a generation, 401 without the view credential', async () => {
      const target = await upstream();
      const gateway = await host(config(target.endpoint));
      const opened = await open(gateway.origin);
      const seen = target.captured.length;
      const view = String(opened.session.view);
      const live = await call(gateway.origin, '/daemon/session/status', {
        method: 'POST', body: {}, headers: browserHeaders(opened.session),
      });
      expect(live.json?.current).toBe(true);
      const partial = await call(gateway.origin, '/daemon/session/status', {
        method: 'POST', body: {}, headers: { 'x-mobe-view': view },
      });
      expect(partial.status).toBe(200);
      expect(partial.json?.current).toBe(false);
      const staleGeneration = await call(gateway.origin, '/daemon/session/status', {
        method: 'POST', body: {}, headers: { ...browserHeaders(opened.session), 'x-mobe-generation': 'old' },
      });
      expect(staleGeneration.json?.current).toBe(false);
      const noView = await call(gateway.origin, '/daemon/session/status', {
        method: 'POST', body: {}, headers: { 'x-mobe-generation': String(opened.session.generation) },
      });
      expect(noView.status).toBe(401);
      expect(noView.json).toMatchObject({ code: 'SESSION_REQUIRED' });
      const wrongView = await call(gateway.origin, '/daemon/session/status', {
        method: 'POST', body: {}, headers: { 'x-mobe-view': 'wrong' },
      });
      expect(wrongView.status).toBe(401);
      expect(target.captured).toHaveLength(seen);
    });

    it('authenticates status and logout before reading the body', async () => {
      const target = await upstream();
      const gateway = await host(config(target.endpoint));
      const openPath = '/daemon/session';
      const statusPath = '/daemon/session/status';
      const logoutPath = '/daemon/session/logout';
      const malformed: { body: unknown; headers: Record<string, string>; status: number; code: string }[] = [
        { body: {}, headers: { 'content-type': 'text/plain' }, status: 415, code: 'HTTP_UNSUPPORTED_MEDIA_TYPE' },
        { body: [], headers: {}, status: 400, code: 'INVALID_REQUEST' },
        { body: 'x'.repeat(8_193), headers: {}, status: 413, code: 'HTTP_REQUEST_TOO_LARGE' },
      ];
      for (const path of [openPath, statusPath, logoutPath]) {
        for (const { body, headers, status, code } of malformed) {
          const response = await call(gateway.origin, path, { method: 'POST', body, headers });
          expect(response.status, path).toBe(path === openPath ? status : 401);
          expect(response.json).toMatchObject({ code: path === openPath ? code : 'SESSION_REQUIRED', dispatch: 'not-dispatched' });
          expect(response.json?.method).toBeUndefined();
        }
        const wrong = await call(gateway.origin, path, { method: 'GET' });
        expect(wrong.status, path).toBe(405);
        expect(wrong.headers.allow).toBe('POST');
        expect(wrong.json).toMatchObject({ code: 'HTTP_METHOD_NOT_ALLOWED' });
      }
      const empty = await rawCall(gateway.origin, 'POST /daemon/session/status', {
        host: new URL(gateway.origin).host, origin: gateway.origin, 'content-type': 'application/json',
      });
      expect(empty.status).toBe(401);
      expect(empty.json).toMatchObject({ code: 'SESSION_REQUIRED' });
      expect(target.captured).toHaveLength(0);
      const opened = await open(gateway.origin);
      const session = browserHeaders(opened.session);
      const { 'x-mobe-csrf': _csrf, ...withoutCsrf } = session;
      for (const { body, headers, status, code } of malformed) {
        const denied = await call(gateway.origin, logoutPath, { method: 'POST', body, headers: { ...withoutCsrf, ...headers } });
        expect(denied.status).toBe(403);
        expect(denied.json).toMatchObject({ code: 'CSRF_REJECTED' });
        for (const path of [statusPath, logoutPath]) {
          const admitted = await call(gateway.origin, path, { method: 'POST', body, headers: { ...session, ...headers } });
          expect(admitted.status, path).toBe(status);
          expect(admitted.json).toMatchObject({ code, dispatch: 'not-dispatched' });
        }
      }
      const proof = await rawCall(gateway.origin, 'POST /daemon/session/status', {
        host: new URL(gateway.origin).host, origin: gateway.origin, 'content-type': 'application/json', ...session,
      });
      expect(proof.status).toBe(400);
      expect(proof.json).toMatchObject({ code: 'INVALID_REQUEST' });
    });

    it('accepts a case-insensitive application/json media type with parameters', async () => {
      const target = await upstream();
      const gateway = await host(config(target.endpoint));
      const opened = await open(gateway.origin);
      const status = await call(gateway.origin, '/daemon/session/status', {
        method: 'POST', body: {}, headers: {
          ...browserHeaders(opened.session), 'content-type': 'Application/JSON; charset=utf-8',
        },
      });
      expect(status.status).toBe(200);
      expect(status.json?.current).toBe(true);
    });
  });
}
