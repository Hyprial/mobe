/**
 * Contract Mock in-browser form: a `fetch`-shaped function over the core.
 *
 * Decision record (1e-2, 2026-11-15)
 * - This form stands in for the whole same-origin host plus the Node mock for
 *   front-end development without a backend. It answers the host's browser
 *   surface (`POST /daemon/session`, `POST /daemon/session/status`,
 *   `POST /daemon/session/logout`, `GET /daemon/readyz`, `GET /daemon/request`
 *   and `POST /daemon/request/<method>`) and nothing else. Every business
 *   answer comes from `ContractMock.handle`; this file only frames it.
 * - It is a double of the host, so it must not drift from it: the conformance
 *   test drives the real host in front of the Node form and compares status,
 *   envelope and catalog-digest header with this function row by row.
 * - The browser mock implements the same v2 view, generation and CSRF headers
 *   as the loopback host. Time and randomness can be injected in tests.
 * - One configured launch grant is accepted through the same negotiation,
 *   expiry and single-use rules as the loopback host.
 * - Host refusals use the host's envelope, codes and messages and carry the
 *   method name on method routes, as the host does.
 *
 * Decision update (#1286, 2026-12-18)
 * - Stream methods (`entry.stream === true`) align with the Python session host:
 *   missing `Accept: text/event-stream` or missing `x-mobe-catalog-digest` pin
 *   is refused with 400 `INVALID_ARGUMENT` (`expected a pinned read-only stream`).
 *   Valid streams return a `ReadableStream<Uint8Array>` `Response` with 200,
 *   `content-type: text/event-stream; charset=utf-8`, `cache-control: no-store`,
 *   `x-mobe-request-id`, `x-mobe-catalog-digest` and no `content-length`.
 * - Backpressure is bounded by `MAX_PENDING_STREAM_FRAMES` (`highWaterMark`) and
 *   `writeTimeoutMs`: heartbeats never enqueue while `desiredSize <= 0`, and
 *   stalled readers that do not pull are closed cleanly after `writeTimeoutMs`.
 *   Streams also clean up on `AbortSignal` abort, `reader.cancel()`, eviction
 *   or logout.
 *
 * Decision update (#1649, 2026-12-21)
 * - Sessions do not expire by time, as in the host: a view ends on logout or
 *   with this function. Sessions are limited by the same per-view LRU as the host.
 */

import type { ContractMock, MockResponse, MockStreamPlan } from './respond.ts';
import {
  DEFAULT_STREAM_HEARTBEAT_MS,
  DEFAULT_STREAM_WRITE_TIMEOUT_MS,
  MAX_PENDING_STREAM_FRAMES,
  SSE_CONTENT_TYPE,
  SSE_HEARTBEAT_COMMENT,
  SSE_MEDIA_TYPE,
  acceptsJson,
} from './stream.ts';

export const MOCK_ORIGIN = 'http://contract-mock.invalid';

export interface ContractMockPrincipal {
  owner: string;
  node: string;
  actor: string;
}

export interface ContractMockFetchOptions {
  origin?: string;
  launchGrant?: string;
  launchTtlMs?: number;
  now?: () => number;
  principal?: ContractMockPrincipal;
  random?: () => string;
  heartbeatMs?: number;
  streamFrameDelayMs?: number;
  writeTimeoutMs?: number;
}

interface Refusal {
  status: number;
  code: string;
  message: string;
  method?: string;
  data?: { min: number; max: number };
}

interface BrowserSessionState {
  view: string;
  generation: string;
  csrf: string;
  checkedInvites: Map<string, number>;
  activeStream?: { close(): void; released: Promise<void>; waiting: boolean };
}

const DEFAULT_PRINCIPAL: ContractMockPrincipal = { owner: 'owner', node: 'node', actor: 'user:owner' };
const SESSION_CONTRACT = { version: 2, min: 2, max: 2 };
const SESSION_REQUIRED = 'a live GUI session is required';
const MAX_SESSIONS_PER_VIEW = 8;
const BINDING_PREFIX = '0.';
const MAX_SESSION_BYTES = 8_192;
const MAX_REQUEST_BYTES = 131_072;
const METHOD_NAME = /^[a-z][A-Za-z0-9]*(?:[._-][A-Za-z0-9]+)*$/;
const REQUEST_PREFIX = '/daemon/request';

function randomToken(): string {
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(32));
  return btoa(String.fromCharCode(...bytes)).replaceAll('+', '-').replaceAll('/', '_').replace(/=+$/, '');
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function sameText(left: string | null, right: string | null): boolean {
  if (left === null || right === null) return false;
  let difference = left.length ^ right.length;
  for (let i = 0; i < left.length; i += 1) {
    difference |= left.charCodeAt(i) ^ (right.charCodeAt(i) || 0);
  }
  return difference === 0;
}

function respond(status: number, payload: unknown, extra: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: {
      'content-type': 'application/json; charset=utf-8',
      'cache-control': 'no-store',
      'x-content-type-options': 'nosniff',
      ...extra,
    },
  });
}

function refusal(id: string, error: Refusal): Response {
  return respond(
    error.status,
    {
      schemaVersion: 1,
      ok: false,
      requestId: id,
      code: error.code,
      message: error.message,
      dispatch: 'not-dispatched',
      ...(error.method === undefined ? {} : { method: error.method }),
      ...(error.data === undefined ? {} : { data: error.data }),
    },
    { 'x-mobe-request-id': id },
  );
}

class Refused extends Error {
  readonly detail: Refusal;

  constructor(detail: Refusal) {
    super(detail.message);
    this.detail = detail;
  }
}

function refuse(status: number, code: string, message: string, method?: string): Refused {
  return new Refused({ status, code, message, method });
}

async function readText(input: RequestInfo | URL, init: RequestInit | undefined): Promise<string> {
  const body = init?.body;
  if (typeof body === 'string') return body;
  if (body instanceof Uint8Array) return new TextDecoder().decode(body);
  if (body instanceof ArrayBuffer) return new TextDecoder().decode(body);
  if (body === undefined || body === null) {
    return typeof Request !== 'undefined' && input instanceof Request ? input.text() : '';
  }
  throw refuse(400, 'INVALID_REQUEST', 'request body is not valid JSON');
}

async function readObject(
  input: RequestInfo | URL,
  init: RequestInit | undefined,
  headers: Headers,
  limit: number,
  method?: string,
): Promise<Record<string, unknown>> {
  const type = headers.get('content-type');
  if (type === null || type.split(';', 1)[0].trim().toLowerCase() !== 'application/json') {
    throw refuse(415, 'HTTP_UNSUPPORTED_MEDIA_TYPE', 'Content-Type must be application/json', method);
  }
  const text = await readText(input, init);
  if (new TextEncoder().encode(text).length > limit) {
    throw refuse(413, 'HTTP_REQUEST_TOO_LARGE', 'request body is too large', method);
  }
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch {
    throw refuse(400, 'INVALID_REQUEST', 'request body is not valid JSON', method);
  }
  if (!isObject(value)) throw refuse(400, 'INVALID_REQUEST', 'request body must be a JSON object', method);
  return value;
}

function targetOf(input: RequestInfo | URL): URL {
  if (input instanceof URL) return input;
  if (typeof input === 'string') return new URL(input);
  return new URL(input.url);
}

export function createContractMockFetch(
  mock: ContractMock,
  options: ContractMockFetchOptions = {},
): (input: RequestInfo | URL, init?: RequestInit) => Promise<Response> {
  const origin = options.origin ?? MOCK_ORIGIN;
  const now = options.now ?? Date.now;
  const principal = options.principal ?? DEFAULT_PRINCIPAL;
  const token = options.random ?? randomToken;
  const heartbeatMs = options.heartbeatMs ?? DEFAULT_STREAM_HEARTBEAT_MS;
  const streamFrameDelayMs = options.streamFrameDelayMs ?? 0;
  const writeTimeoutMs = options.writeTimeoutMs ?? DEFAULT_STREAM_WRITE_TIMEOUT_MS;
  const table = mock.table;
  const names = Object.keys(table.methods);
  const sessions = new Map<string, BrowserSessionState>();
  let view: string | null = null;
  const grant = options.launchGrant ?? 'contract-mock-launch';
  const grantExpires = now() + (options.launchTtlMs ?? 60_000);
  let grantUsed = false;
  let streamCount = 0;

  const methodList = () =>
    names.map((name) => ({
      name,
      callable: true,
      state: 'available',
      mutates: table.methods[name].mutates,
      ...(table.methods[name].stream ? { mode: 'server-stream' } : {}),
    }));
  const principalView = { kind: 'serving', owner: principal.owner, node: principal.node, actor: principal.actor };

  const ok = (id: string, fields: Record<string, unknown>, extra: Record<string, string> = {}) =>
    respond(200, { schemaVersion: 1, ok: true, requestId: id, ...fields }, { 'x-mobe-request-id': id, ...extra });

  const sessionBody = (id: string, state: BrowserSessionState) => ({
    driver: 'contract-mock',
    phase: 'ready',
    view: state.view,
    generation: state.generation,
    csrf: state.csrf,
    sessionContract: SESSION_CONTRACT,
    principal: principalView,
    catalog: {
      digest: table.digest,
      declarationDigest: table.digest,
      backendEpoch: `contract-mock:${table.digest}`,
      httpContractVersion: 1,
      catalogVersion: table.contractVersion || '1',
      methodCount: names.length,
      methods: methodList(),
    },
    requestId: id,
  });

  const requireView = (headers: Headers) => {
    if (view === null || !sameText(view, headers.get('x-mobe-view'))) {
      throw refuse(401, 'SESSION_REQUIRED', SESSION_REQUIRED);
    }
    return view;
  };

  const liveSession = (generation: string | null, touch: boolean) => {
    const state = generation === null ? undefined : sessions.get(generation);
    if (state && touch) {
      sessions.delete(state.generation);
      sessions.set(state.generation, state);
    }
    return state;
  };

  const authenticate = (headers: Headers, touch = true): BrowserSessionState => {
    requireView(headers);
    const state = liveSession(headers.get('x-mobe-generation'), touch);
    if (!state) throw refuse(401, 'SESSION_REQUIRED', SESSION_REQUIRED);
    return state;
  };

  const requirePin = (headers: Headers, method?: string) => {
    const candidate = headers.get('x-mobe-catalog-digest');
    if (candidate !== null && candidate !== table.digest) {
      throw refuse(409, 'CATALOG_MISMATCH', 'the browser catalog digest differs from the session pin', method);
    }
  };

  const mint = (id: string, credential: string): Response => {
    if (sessions.size === MAX_SESSIONS_PER_VIEW) {
      const oldest = sessions.values().next().value!;
      sessions.delete(oldest.generation);
      oldest.activeStream?.close();
    }
    const state: BrowserSessionState = {
      view: credential,
      generation: BINDING_PREFIX + token(),
      csrf: token(),
      checkedInvites: new Map(),
    };
    sessions.set(state.generation, state);
    return ok(id, sessionBody(id, state));
  };

  const openSession = async (
    id: string,
    command: string,
    input: RequestInfo | URL,
    init: RequestInit | undefined,
    headers: Headers,
  ): Promise<Response> => {
    if (command !== 'POST') throw refuse(405, 'HTTP_METHOD_NOT_ALLOWED', 'session establishment requires POST');
    const body = await readObject(input, init, headers, MAX_SESSION_BYTES);
    const keys = Object.keys(body);
    const initial = Object.hasOwn(body, 'grant');
    const supplied = body.grant;
    if (initial && (keys.length !== 1 || typeof supplied !== 'string' || supplied.length === 0)) {
      throw refuse(400, 'INVALID_REQUEST', 'an initial session body is exactly {"grant":"<one-time grant>"}');
    }
    if (!initial && keys.length !== 0) throw refuse(400, 'INVALID_REQUEST', 'a refresh body must be an empty JSON object');
    if (headers.get('x-mobe-session-contract') !== String(SESSION_CONTRACT.version)) {
      throw new Refused({
        status: 409, code: 'SESSION_CONTRACT_UNSUPPORTED',
        message: 'The page and service are from different versions. Please update both to the same commit.',
        data: { min: SESSION_CONTRACT.min, max: SESSION_CONTRACT.max },
      });
    }
    if (!initial) return mint(id, requireView(headers));
    if (!sameText(grant, typeof supplied === 'string' ? supplied : null) || grantUsed || now() >= grantExpires) {
      throw refuse(403, 'LAUNCH_GRANT_INVALID', 'The launch link is invalid or has expired. Please reopen it.');
    }
    const credential = token();
    const response = mint(id, credential);
    view = credential;
    grantUsed = true;
    return response;
  };

  const methodEnvelopeResponse = (reply: MockResponse): Response => {
    const headersOut: Record<string, string> = { 'x-mobe-catalog-digest': table.digest };
    const requestId = reply.payload.requestId;
    if (typeof requestId === 'string') headersOut['x-mobe-request-id'] = requestId;
    if (typeof reply.payload.dispatch === 'string') headersOut['x-mobe-dispatch'] = reply.payload.dispatch;
    return respond(reply.status, reply.payload, headersOut);
  };

  const streamResponse = (
    state: BrowserSessionState,
    plan: MockStreamPlan,
    signal: AbortSignal | null | undefined,
  ): Response => {
    if (signal?.aborted) throw new DOMException('The operation was aborted.', 'AbortError');
    const encoder = new TextEncoder();
    let release!: () => void;
    const released = new Promise<void>(resolve => { release = resolve; });
    let closed = false;
    let endWhenDrained = false;
    let streamController: ReadableStreamDefaultController<Uint8Array> | null = null;
    const pending: Uint8Array[] = [];
    const frameTimers: Array<ReturnType<typeof setTimeout>> = [];
    let heartbeatTimer: ReturnType<typeof setInterval> | null = null;
    let stallTimer: ReturnType<typeof setTimeout> | null = null;

    const clearStallTimer = () => {
      if (stallTimer !== null) {
        clearTimeout(stallTimer);
        stallTimer = null;
      }
    };

    const armStallTimer = () => {
      if (stallTimer !== null || closed) return;
      stallTimer = setTimeout(() => {
        stallTimer = null;
        closeStream();
      }, writeTimeoutMs);
    };

    const cleanup = () => {
      if (closed) return;
      closed = true;
      clearStallTimer();
      pending.length = 0;
      for (const timer of frameTimers) clearTimeout(timer);
      frameTimers.length = 0;
      if (heartbeatTimer !== null) {
        clearInterval(heartbeatTimer);
        heartbeatTimer = null;
      }
      delete state.activeStream;
      streamCount -= 1;
      release();
      signal?.removeEventListener('abort', closeStream);
    };

    const closeStream = () => {
      if (closed) return;
      cleanup();
      try {
        streamController?.close();
      } catch {
        return;
      }
    };

    const enqueueText = (text: string, kind: 'frame' | 'heartbeat'): boolean => {
      if (closed || streamController === null || liveSession(state.generation, false) !== state) return false;
      const desired = streamController.desiredSize ?? 0;
      if (desired <= 0) {
        armStallTimer();
        if (kind === 'heartbeat') return true;
        if (pending.length >= MAX_PENDING_STREAM_FRAMES) {
          closeStream();
          return false;
        }
        pending.push(encoder.encode(text));
        return true;
      }
      try {
        streamController.enqueue(encoder.encode(text));
      } catch {
        cleanup();
        return false;
      }
      if ((streamController.desiredSize ?? 0) <= 0) armStallTimer();
      return true;
    };

    const afterFrames = () => {
      if (closed) return;
      if (plan.closeAfterFrames) {
        if (pending.length > 0) {
          endWhenDrained = true;
          armStallTimer();
        } else {
          closeStream();
        }
        return;
      }
      heartbeatTimer = setInterval(() => {
        if (liveSession(state.generation, false) !== state) {
          closeStream();
          return;
        }
        enqueueText(SSE_HEARTBEAT_COMMENT, 'heartbeat');
      }, heartbeatMs);
    };

    const body = new ReadableStream<Uint8Array>(
      {
        start(controller) {
          streamController = controller;
          state.activeStream = { close: closeStream, released, waiting: false };
          streamCount += 1;
          if (signal?.aborted) {
            closeStream();
            return;
          }
          signal?.addEventListener('abort', closeStream, { once: true });
          if (!enqueueText(plan.frames[0].encoded, 'frame')) return;
          if (plan.frames.length === 1) {
            afterFrames();
            return;
          }
          if (streamFrameDelayMs <= 0) {
            for (let index = 1; index < plan.frames.length; index += 1) {
              if (!enqueueText(plan.frames[index].encoded, 'frame')) return;
            }
            afterFrames();
            return;
          }
          for (let index = 1; index < plan.frames.length; index += 1) {
            const frame = plan.frames[index];
            const last = index === plan.frames.length - 1;
            const timer = setTimeout(() => {
              if (!enqueueText(frame.encoded, 'frame')) return;
              if (last) afterFrames();
            }, streamFrameDelayMs * index);
            frameTimers.push(timer);
          }
        },
        pull(controller) {
          clearStallTimer();
          while (pending.length > 0 && (controller.desiredSize ?? 0) > 0) {
            const next = pending.shift()!;
            try {
              controller.enqueue(next);
            } catch {
              cleanup();
              return;
            }
          }
          if (pending.length === 0 && endWhenDrained) closeStream();
        },
        cancel() {
          cleanup();
        },
      },
      { highWaterMark: MAX_PENDING_STREAM_FRAMES },
    );

    return new Response(body, {
      status: 200,
      headers: {
        'content-type': SSE_CONTENT_TYPE,
        'cache-control': 'no-store',
        'x-content-type-options': 'nosniff',
        'x-mobe-request-id': plan.requestId,
        'x-mobe-catalog-digest': table.digest,
      },
    });
  };

  const callMethod = async (
    method: string,
    command: string,
    input: RequestInfo | URL,
    init: RequestInit | undefined,
    headers: Headers,
  ): Promise<Response> => {
    if (command !== 'POST') throw refuse(405, 'HTTP_METHOD_NOT_ALLOWED', 'daemon methods require POST', method);
    const state = authenticate(headers);
    const entry = table.methods[method];
    if (entry === undefined) {
      throw refuse(404, 'METHOD_NOT_FOUND', 'the method is not present in the pinned catalog', method);
    }
    requirePin(headers, method);
    if (entry.mutates && !sameText(state.csrf, headers.get('x-mobe-csrf'))) {
      throw refuse(403, 'CSRF_REJECTED', 'the mutation CSRF value is missing or no longer current', method);
    }
    const params = await readObject(input, init, headers, MAX_REQUEST_BYTES, method);
    authenticate(headers, false);
    const accept = headers.get('accept');
    if (entry.stream) {
      if (entry.mutates || accept !== SSE_MEDIA_TYPE || !headers.get('x-mobe-catalog-digest')) {
        throw refuse(400, 'INVALID_ARGUMENT', 'expected a pinned read-only stream', method);
      }
      const previous = state.activeStream;
      if (previous && !previous.waiting) {
        previous.waiting = true;
        let timeout: ReturnType<typeof setTimeout> | undefined;
        try {
          await Promise.race([previous.released, new Promise<void>(resolve => { timeout = setTimeout(resolve, 500); })]);
        } finally {
          clearTimeout(timeout);
          previous.waiting = false;
        }
      }
      if (state.activeStream || streamCount >= 4) throw refuse(429, 'HTTP_BUSY', 'subscription capacity exhausted', method);
      authenticate(headers, false);
      const opened = mock.openStream(method, params);
      if (opened.kind === 'error') return methodEnvelopeResponse(opened.response);
      const signal = init?.signal ?? (typeof Request !== 'undefined' && input instanceof Request ? input.signal : undefined);
      return streamResponse(state, opened, signal);
    }
    if (!acceptsJson(accept)) {
      return methodEnvelopeResponse(
        mock.errorResponse('HTTP_NOT_ACCEPTABLE', 'unary methods require Accept: application/json', {
          status: 406,
          method,
        }),
      );
    }
    if (method === table.envelope.sessionInvite.confirm) {
      const operation = params.operationId;
      if (Object.keys(params).length !== 1 || typeof operation !== 'string') {
        throw refuse(409, 'INVITE_INVALID', 'Check the invitation again.');
      }
      const expires = state.checkedInvites.get(operation) ?? 0;
      state.checkedInvites.delete(operation);
      if (expires <= now()) throw refuse(409, 'INVITE_INVALID', 'Check the invitation again.');
    }
    const reply: MockResponse = mock.handle(method, params);
    if (method === table.envelope.sessionInvite.preview && reply.status === 200 && reply.payload.ok === true) {
      const preview = reply.payload.result;
      if (!isObject(preview) || typeof preview.operationId !== 'string' || typeof preview.expiresAtMs !== 'number') {
        throw refuse(500, 'HOST_INTERNAL_ERROR', 'the same-origin host could not complete the request');
      }
      if (preview.expiresAtMs <= now()) throw refuse(409, 'INVITE_INVALID', 'Check the invitation again.');
      if (state.checkedInvites.size >= 64) {
        const oldest = state.checkedInvites.keys().next();
        if (!oldest.done) state.checkedInvites.delete(oldest.value);
      }
      state.checkedInvites.set(preview.operationId, preview.expiresAtMs);
    }
    return methodEnvelopeResponse(reply);
  };

  const route = async (input: RequestInfo | URL, init: RequestInit | undefined, id: string): Promise<Response> => {
    const target = targetOf(input);
    if (target.origin !== origin) throw new TypeError('Failed to fetch');
    const headers = new Headers(
      init?.headers ?? (typeof Request !== 'undefined' && input instanceof Request ? input.headers : undefined),
    );
    const command = (init?.method ?? (typeof Request !== 'undefined' && input instanceof Request ? input.method : 'GET')).toUpperCase();
    const path = target.pathname;
    if (!path.startsWith('/daemon/')) throw refuse(404, 'METHOD_NOT_FOUND', 'unknown daemon request path');
    if (path === '/daemon/session') return openSession(id, command, input, init, headers);
    if (path === '/daemon/session/status') {
      if (command !== 'POST') throw refuse(405, 'HTTP_METHOD_NOT_ALLOWED', 'session status requires POST');
      const body = await readObject(input, init, headers, MAX_SESSION_BYTES);
      if (Object.keys(body).length !== 0) throw refuse(400, 'INVALID_REQUEST', 'session status takes no authority fields');
      requireView(headers);
      const generation = headers.get('x-mobe-generation');
      const current = liveSession(generation, true) !== undefined;
      return ok(id, { current, ...(!current && generation?.startsWith(BINDING_PREFIX) ? { reason: 'evicted' } : {}) });
    }
    if (path === '/daemon/session/logout') {
      if (command !== 'POST') throw refuse(405, 'HTTP_METHOD_NOT_ALLOWED', 'logout requires POST');
      await readObject(input, init, headers, MAX_SESSION_BYTES);
      const state = authenticate(headers);
      if (!sameText(state.csrf, headers.get('x-mobe-csrf'))) {
        throw refuse(403, 'CSRF_REJECTED', 'the mutation CSRF value is missing or no longer current');
      }
      view = null;
      for (const session of sessions.values()) session.activeStream?.close();
      sessions.clear();
      return ok(id, { revoked: true });
    }
    if (path === '/daemon/readyz') {
      if (command !== 'GET') throw refuse(405, 'HTTP_METHOD_NOT_ALLOWED', 'readyz requires GET');
      authenticate(headers);
      requirePin(headers);
      return ok(
        id,
        {
          ready: true,
          transport: 'ready',
          driver: 'contract-mock',
          backend: { available: true, epoch: `contract-mock:${table.digest}` },
          catalog: { fresh: true, catalogDigest: table.digest, declarationDigest: table.digest },
        },
        { 'x-mobe-catalog-digest': table.digest },
      );
    }
    if (path === REQUEST_PREFIX) {
      if (command !== 'GET') throw refuse(405, 'HTTP_METHOD_NOT_ALLOWED', 'catalog requires GET');
      authenticate(headers);
      requirePin(headers);
      return respond(
        200,
        {
          schemaVersion: 1,
          ok: true,
          requestId: id,
          httpContractVersion: 1,
          catalogVersion: table.contractVersion || '1',
          catalogDigest: table.digest,
          declarationDigest: table.digest,
          generatedFrom: 'contract-mock',
          backend: { kind: 'contract-mock', epoch: `contract-mock:${table.digest}` },
          principal: principalView,
          methods: names.map((name) => ({
            name,
            path: `${REQUEST_PREFIX}/${name}`,
            state: 'available',
            callable: true,
            mutates: table.methods[name].mutates,
            ...(table.methods[name].stream ? { mode: 'server-stream' } : {}),
          })),
        },
        { 'x-mobe-request-id': id, 'x-mobe-catalog-digest': table.digest },
      );
    }
    if (path.startsWith(`${REQUEST_PREFIX}/`)) {
      const method = path.slice(REQUEST_PREFIX.length + 1);
      if (method.includes('/') || !METHOD_NAME.test(method)) {
        throw refuse(404, 'METHOD_NOT_FOUND', 'unknown daemon request path', method || undefined);
      }
      if (target.search !== '') throw refuse(400, 'INVALID_REQUEST', 'query and fragment are not accepted', method);
      try {
        return await callMethod(method, command, input, init, headers);
      } catch (error) {
        if (error instanceof Refused && error.detail.method === undefined) {
          throw new Refused({ ...error.detail, method });
        }
        throw error;
      }
    }
    throw refuse(404, 'METHOD_NOT_FOUND', 'unknown daemon request path');
  };

  return async (input, init) => {
    if (init?.signal?.aborted) throw new DOMException('The operation was aborted.', 'AbortError');
    const id = `gui-${token()}`;
    try {
      return await route(input, init, id);
    } catch (error) {
      if (error instanceof Refused) return refusal(id, error.detail);
      throw error;
    }
  };
}
