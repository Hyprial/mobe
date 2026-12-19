// @vitest-environment node

import { request as httpRequest, type IncomingMessage } from 'node:http';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { startContractMockServer } from '../../contract-mock/serve.ts';
import { connectBrowserBackend } from '../../src/app/backend';
import { createConnectedGuiCapabilities } from '../../src/app/capabilities';
import { DomainError } from '../../src/client';
import { SubscriptionDecoder } from '../../src/client/subscription';
import type { SubscriptionNotice } from '../../src/client/subscription';
import { HOST_TEST_TIMEOUT_MS, startPythonHost, type PythonHostOptions } from '../support/python-host';

vi.setConfig({ testTimeout: HOST_TEST_TIMEOUT_MS });

const TOKEN = 'isolated-contract-mock-token';
const GRANT = 'isolated-launch-grant-'.padEnd(64, 'g');
const PRINCIPAL = { owner: 'owner', node: 'node', actor: 'user:owner' } as const;
const cleanups: Array<() => Promise<void>> = [];

afterEach(async () => {
  for (const cleanup of cleanups.splice(0).reverse()) await cleanup();
});

async function startContractMock(): Promise<string> {
  const server = await startContractMockServer({ scenario: 'empty', token: TOKEN, port: 0 });
  cleanups.push(() => server.close());
  return server.endpoint;
}

async function startHost(settings: PythonHostOptions): Promise<string> {
  const running = await startPythonHost(settings);
  cleanups.push(running.close);
  return running.origin;
}

interface ResponseRecord {
  readonly status: number;
  readonly headers: IncomingMessage['headers'];
  readonly json: Record<string, unknown>;
}

async function call(
  origin: string,
  path: string,
  method: 'GET' | 'POST',
  body?: unknown,
  headers: Record<string, string> = {},
): Promise<ResponseRecord> {
  const bytes = body === undefined ? undefined : Buffer.from(JSON.stringify(body));
  const target = new URL(path, origin);
  const requestHeaders: Record<string, string> = {
    host: target.host,
    origin,
    ...(bytes === undefined ? {} : {
      'content-type': 'application/json',
      'content-length': String(bytes.length),
    }),
    ...headers,
  };
  return new Promise<ResponseRecord>((resolveCall, rejectCall) => {
    const request = httpRequest(target, { method, headers: requestHeaders }, (response) => {
      const chunks: Buffer[] = [];
      response.on('data', (chunk) => chunks.push(Buffer.from(chunk)));
      response.on('end', () => {
        const raw = Buffer.concat(chunks).toString('utf8');
        let json: Record<string, unknown>;
        try { json = JSON.parse(raw) as Record<string, unknown>; }
        catch { json = { raw }; }
        resolveCall({ status: response.statusCode ?? 0, headers: response.headers, json });
      });
    });
    request.on('error', rejectCall);
    if (bytes !== undefined) request.write(bytes);
    request.end();
  });
}

function cookiesFrom(headers: IncomingMessage['headers']): string {
  const values = headers['set-cookie'];
  const list = Array.isArray(values) ? values : values === undefined ? [] : [values];
  return list.map((value) => value.split(';', 1)[0]).join('; ');
}

function browserTransport(origin: string): {
  readonly fetch: typeof fetch;
  readonly requests: string[];
  readonly authorizationHeaders: Array<string | null>;
} {
  const cookies = new Map<string, string>();
  const requests: string[] = [];
  const authorizationHeaders: Array<string | null> = [];
  const fetcher = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = new URL(String(input));
    requests.push(`${url.pathname}${url.search}`);
    const headers = new Headers(init?.headers);
    headers.set('origin', origin);
    authorizationHeaders.push(headers.get('authorization'));
    if (cookies.size > 0) headers.set('cookie', [...cookies].map(([name, value]) => `${name}=${value}`).join('; '));
    const response = await fetch(url, { ...init, headers, redirect: 'error' });
    const setCookie = (response.headers as Headers & { getSetCookie?: () => string[] }).getSetCookie?.() ?? [];
    for (const line of setCookie) {
      const [pair, ...attributes] = line.split(';');
      const separator = pair.indexOf('=');
      if (separator <= 0) continue;
      const name = pair.slice(0, separator);
      const value = pair.slice(separator + 1);
      if (attributes.some((attribute) => attribute.trim().toLowerCase() === 'max-age=0')) cookies.delete(name);
      else cookies.set(name, value);
    }
    return response;
  };
  return { fetch: fetcher as typeof fetch, requests, authorizationHeaders };
}

describe('real Contract Mock loopback', () => {
  it('relays a read without CSRF and exposes a missing scenario as 409', async () => {
    const endpoint = await startContractMock();
    const origin = await startHost({
      driver: 'contract-mock',
      principal: PRINCIPAL,
      endpoint,
      upstreamToken: TOKEN,
      launchGrant: GRANT,
      launchTtlMs: 60_000,
      sessionTtlMs: 60_000,
      maxSessions: 8,
    });

    const opened = await call(origin, '/daemon/session', 'POST', { grant: GRANT });
    expect(opened.status).toBe(200);
    const cookies = cookiesFrom(opened.headers);
    const sessionHeaders = {
      cookie: cookies,
      'x-mobe-view': String(opened.json.view),
      'x-mobe-generation': String(opened.json.generation),
    };

    const catalog = await call(origin, '/daemon/request', 'GET', undefined, sessionHeaders);
    expect(catalog.status).toBe(200);
    expect(catalog.json.methods).toEqual(expect.arrayContaining([
      expect.objectContaining({ name: 'agent.list', mutates: false }),
      expect.objectContaining({ name: 'agent.create', mutates: true }),
    ]));

    const read = await call(origin, '/daemon/request/agent.list', 'POST', {}, sessionHeaders);
    expect(read.status).toBe(200);
    expect(read.json).toMatchObject({
      ok: true,
      method: 'agent.list',
      dispatch: 'dispatched',
    });

    const missing = await call(origin, '/daemon/request/agent.create', 'POST', { name: 'worker' }, {
      ...sessionHeaders,
      'x-mobe-csrf': String(opened.json.csrf),
    });
    expect(missing.status).toBe(409);
    expect(missing.json).toMatchObject({
      ok: false,
      method: 'agent.create',
      code: 'MOCK_SCENARIO_MISSING',
      dispatch: 'not-dispatched',
    });
  }, 30_000);

  it('drives the ordinary generated client and four adapters through the same host', async () => {
    const endpoint = await startContractMock();
    const origin = await startHost({
      driver: 'contract-mock',
      principal: PRINCIPAL,
      endpoint,
      upstreamToken: TOKEN,
      launchGrant: GRANT,
      launchTtlMs: 60_000,
      sessionTtlMs: 60_000,
      maxSessions: 8,
    });
    const transport = browserTransport(origin);
    const storage = new Map<string, string>();
    const bootstrap = await connectBrowserBackend({
      fetch: transport.fetch,
      location: { origin, hash: `#grant=${GRANT}`, pathname: '/', search: '' },
      history: { replaceState() {} },
      storage: {
        getItem: (key) => storage.get(key) ?? null,
        setItem: (key, value) => { storage.set(key, value); },
        removeItem: (key) => { storage.delete(key); },
      },
    });
    expect(bootstrap.session.driver).toBe('contract-mock');
    const capabilities = createConnectedGuiCapabilities(bootstrap.connection);

    await expect(capabilities.agents?.list?.()).resolves.toEqual([]);
    await expect(capabilities.messageRead?.query('outbox')).resolves.toEqual([]);
    const source = capabilities.orgSource;
    expect(source).toBeDefined();
    let snapshot = source!.initial;
    const gateway = source!.createGateway({
      get: () => snapshot,
      update: (next) => { snapshot = next(snapshot); },
    });
    await expect(gateway.refresh(null)).resolves.toMatchObject({ kind: 'ok' });

    let refusal: unknown;
    try { await bootstrap.connection.client.agent.provider.default({}); } catch (error) { refusal = error; }
    expect(refusal).toBeInstanceOf(DomainError);
    expect(refusal).toMatchObject({ code: 'MOCK_SCENARIO_MISSING', dispatch: 'not-dispatched' });
    expect((refusal as DomainError).diagnostics.requestId).toMatch(/^mock-/);

    expect(transport.requests.every((path) => path === '/daemon/session' || path.startsWith('/daemon/request')))
      .toBe(true);
    expect(transport.authorizationHeaders.every((value) => value === null)).toBe(true);
    expect(JSON.stringify([...storage])).not.toContain(TOKEN);
    expect(JSON.stringify(bootstrap.session)).not.toContain(TOKEN);
  }, 30_000);

  it('surfaces stream metadata, enforces digest pin and Accept, and streams SSE on the Contract Mock loopback', async () => {
    const server = await startContractMockServer({ scenario: 'success', token: TOKEN, port: 0, heartbeatMs: 20 });
    cleanups.push(() => server.close());

    const metadata = await fetch(`${server.endpoint}/mock/contract`, {
      headers: { authorization: `Bearer ${TOKEN}` },
    });
    expect(metadata.status).toBe(200);
    expect(metadata.headers.get('x-mobe-catalog-digest')).toBe(server.digest);
    const metaBody = (await metadata.json()) as { methods: Record<string, Record<string, unknown>> };
    expect(metaBody.methods['daemon.subscribe'].stream).toBe(true);
    expect('stream' in metaBody.methods['agent.list']).toBe(false);

    const mismatched = await fetch(`${server.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': 'sha256:other',
      },
      body: '{}',
    });
    expect(mismatched.status).toBe(409);
    expect(await mismatched.json()).toMatchObject({
      ok: false,
      code: 'CATALOG_MISMATCH',
      method: 'daemon.subscribe',
      dispatch: 'not-dispatched',
    });

    const controller = new AbortController();
    const sse = await fetch(`${server.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': server.digest,
      },
      body: '{}',
      signal: controller.signal,
    });
    expect(sse.status).toBe(200);
    expect(sse.headers.get('content-type')).toBe('text/event-stream; charset=utf-8');
    expect(sse.headers.get('x-mobe-catalog-digest')).toBe(server.digest);
    const decoder = new SubscriptionDecoder();
    const reader = sse.body!.getReader();
    const events: SubscriptionNotice[] = [];
    let heartbeats = 0;
    try {
      while (events.length < 1 || heartbeats < 1) {
        const chunk = await reader.read();
        if (chunk.done) break;
        for (const item of decoder.push(chunk.value)) {
          if (item === null) heartbeats += 1;
          else events.push(item);
        }
      }
      await reader.cancel();
    } finally {
      reader.releaseLock();
      controller.abort();
    }
    expect(events).toEqual([
      { type: 'reset', seq: 1, epoch: 'example-epoch', phase: 'serving', reason: 'open' },
    ]);
    expect(heartbeats).toBeGreaterThanOrEqual(1);

    const origin = await startHost({
      driver: 'contract-mock',
      principal: PRINCIPAL,
      endpoint: server.endpoint,
      upstreamToken: TOKEN,
      launchGrant: GRANT,
      launchTtlMs: 60_000,
      sessionTtlMs: 60_000,
      maxSessions: 8,
    });
    const opened = await call(origin, '/daemon/session', 'POST', { grant: GRANT });
    expect(opened.status).toBe(200);
    const sessionHeaders = {
      cookie: cookiesFrom(opened.headers),
      'x-mobe-view': String(opened.json.view),
      'x-mobe-generation': String(opened.json.generation),
    };
    const unaryAttempt = await call(origin, '/daemon/request/daemon.subscribe', 'POST', {}, sessionHeaders);
    expect(unaryAttempt.status).toBe(400);
    expect(unaryAttempt.json).toMatchObject({
      ok: false,
      code: 'INVALID_ARGUMENT',
      method: 'daemon.subscribe',
      dispatch: 'not-dispatched',
    });

    const missingPin = await call(origin, '/daemon/request/daemon.subscribe', 'POST', {}, {
      ...sessionHeaders,
      accept: 'text/event-stream',
    });
    expect(missingPin.status).toBe(400);
    expect(missingPin.json).toMatchObject({
      ok: false,
      code: 'INVALID_ARGUMENT',
      method: 'daemon.subscribe',
      dispatch: 'not-dispatched',
    });

    const stalePin = await call(origin, '/daemon/request/daemon.subscribe', 'POST', {}, {
      ...sessionHeaders,
      accept: 'text/event-stream',
      'x-mobe-catalog-digest': 'sha256:stale',
    });
    expect(stalePin.status).toBe(409);
    expect(stalePin.json).toMatchObject({
      ok: false,
      code: 'CATALOG_MISMATCH',
      method: 'daemon.subscribe',
      dispatch: 'not-dispatched',
    });

    const hostController = new AbortController();
    const hostSse = await fetch(`${origin}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        origin,
        cookie: sessionHeaders.cookie,
        'x-mobe-view': sessionHeaders['x-mobe-view'],
        'x-mobe-generation': sessionHeaders['x-mobe-generation'],
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': server.digest,
      },
      body: '{}',
      signal: hostController.signal,
    });
    expect(hostSse.status).toBe(200);
    expect(hostSse.headers.get('content-type')).toBe('text/event-stream; charset=utf-8');
    expect(hostSse.headers.get('cache-control')).toBe('no-store');
    expect(hostSse.headers.get('x-mobe-catalog-digest')).toBe(server.digest);
    const hostDecoder = new SubscriptionDecoder();
    const hostReader = hostSse.body!.getReader();
    const hostEvents: SubscriptionNotice[] = [];
    let hostHeartbeats = 0;
    try {
      while (hostEvents.length < 1 || hostHeartbeats < 1) {
        const chunk = await hostReader.read();
        if (chunk.done) break;
        for (const item of hostDecoder.push(chunk.value)) {
          if (item === null) hostHeartbeats += 1;
          else hostEvents.push(item);
        }
      }
      await hostReader.cancel();
    } finally {
      hostReader.releaseLock();
      hostController.abort();
    }
    expect(hostEvents).toEqual([
      { type: 'reset', seq: 1, epoch: 'example-epoch', phase: 'serving', reason: 'open' },
    ]);
    expect(hostHeartbeats).toBeGreaterThanOrEqual(1);
  }, 30_000);

  it('streams explicit replay frames through the Python session host into SubscriptionDecoder', async () => {
    const conversationId = 'c.conversationoneaaaaaaaaaaa';
    const server = await startContractMockServer({
      scenario: 'success',
      streamReplay: { 'daemon.subscribe': ['open', 'history', 'catalog'] },
      token: TOKEN,
      port: 0,
    });
    cleanups.push(() => server.close());
    const origin = await startHost({
      driver: 'contract-mock',
      principal: PRINCIPAL,
      endpoint: server.endpoint,
      upstreamToken: TOKEN,
      launchGrant: GRANT,
      launchTtlMs: 60_000,
      sessionTtlMs: 60_000,
      maxSessions: 8,
    });
    const opened = await call(origin, '/daemon/session', 'POST', { grant: GRANT });
    expect(opened.status).toBe(200);
    const cookies = cookiesFrom(opened.headers);
    const response = await fetch(`${origin}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        origin,
        cookie: cookies,
        'x-mobe-view': String(opened.json.view),
        'x-mobe-generation': String(opened.json.generation),
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': server.digest,
      },
      body: JSON.stringify({ conversationId }),
    });
    expect(response.status).toBe(200);
    expect(response.headers.get('content-type')).toBe('text/event-stream; charset=utf-8');
    expect(response.headers.get('x-mobe-catalog-digest')).toBe(server.digest);
    const decoder = new SubscriptionDecoder(conversationId);
    const reader = response.body!.getReader();
    const events: SubscriptionNotice[] = [];
    try {
      while (true) {
        const chunk = await reader.read();
        if (chunk.done) {
          decoder.finish();
          break;
        }
        for (const item of decoder.push(chunk.value)) {
          if (item !== null) events.push(item);
        }
      }
    } finally {
      reader.releaseLock();
    }
    expect(events).toEqual([
      { type: 'reset', seq: 1, epoch: 'example-epoch', phase: 'serving', reason: 'open' },
      {
        type: 'history',
        seq: 2,
        epoch: 'example-epoch',
        phase: 'serving',
        conversationId,
        version: 'v2',
      },
      { type: 'catalog', seq: 3, epoch: 'example-epoch', phase: 'reconciled' },
    ]);
  }, 30_000);
});
