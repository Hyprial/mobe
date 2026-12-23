// @vitest-environment node
/**
 * Contract Mock SSE streaming tests: core planning, Node HTTP framing,
 * in-browser fetch form, heartbeats, cancellation, explicit replay, digest pin
 * verification and Node/browser parity.
 *
 * Decision record (#1286, 2026-12-18)
 * - Stream responses are built solely from published contract examples and
 *   method metadata (`stream: true`), never hardcoded method names.
 * - Both Node (`serve.ts`) and browser (`browser.ts`) forms enforce POST,
 *   auth, digest pin, `Accept: text/event-stream` vs unary non-interchangeability,
 *   pre-stream JSON error envelopes, opening `reset(open)`, heartbeats,
 *   cancellation and explicit `streamReplay` without auto catalog churn.
 */

import { EventEmitter } from 'node:events';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, describe, expect, it } from 'vitest';
import {
  ContractError,
  EMPTY_PRESETS,
  MAX_PENDING_STREAM_FRAMES,
  MOCK_ORIGIN,
  acceptsEventStream,
  acceptsJson,
  createContractMock,
  createContractMockFetch,
  projectContract,
  schemaErrors,
  withDigest,
} from '../../contract-mock/index.ts';
import type { ContractTable, Selection } from '../../contract-mock/index.ts';
import { createNodeStreamWriter, startContractMockServer } from '../../contract-mock/serve.ts';
import { HttpTransport } from '../../src/client/transport.ts';
import { SubscriptionDecoder } from '../../src/client/subscription.ts';
import type { SubscriptionNotice } from '../../src/client/subscription.ts';
import { realEnvelope, realOpenapi, syntheticOpenapi } from './synthetic.ts';

const TOKEN = 'mock-stream-test-token';
const GRANT = 'mock-stream-launch-grant';
const SERVE = fileURLToPath(new URL('../../contract-mock/serve.ts', import.meta.url));
const CONVERSATION_ID = 'c.conversationoneaaaaaaaaaaa';
const OTHER_CONVERSATION_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const envelope = realEnvelope();
const realTable: ContractTable = withDigest(projectContract(realOpenapi(), envelope));

const cleanups: Array<() => Promise<void> | void> = [];

afterEach(async () => {
  for (const cleanup of cleanups.splice(0).reverse()) await cleanup();
});

function syntheticStreamOpenapi() {
  const document = syntheticOpenapi();
  document.paths['/daemon/request/demo.stream'] = {
    post: {
      operationId: 'demo.stream',
      requestBody: {
        content: {
          'application/json': {
            schema: {
              type: 'object',
              properties: {
                conversationId: { type: 'string', pattern: '^[cg]\\.[a-z2-7]{26}$' },
              },
              additionalProperties: false,
            },
          },
        },
        required: true,
      },
      responses: {
        '200': {
          content: {
            'text/event-stream': {
              schema: {
                type: 'object',
                properties: {
                  type: { type: 'string', enum: ['reset', 'history', 'catalog'] },
                  seq: { type: 'integer', minimum: 1 },
                  epoch: { type: 'string', minLength: 1 },
                  phase: { type: 'string', enum: ['bootstrap', 'restoring', 'serving', 'reconciled'] },
                  reason: { type: 'string', enum: ['open', 'gap', 'overflow', 'resync', 'expiry'] },
                  conversationId: { type: 'string' },
                  version: { type: 'string' },
                },
                additionalProperties: false,
              },
            },
          },
          description: 'demo.stream result',
        },
      },
      'x-mobe-mode': 'server-stream',
      'x-mobe-mutates': false,
      'x-mobe-example-gaps': {
        empty: 'A successful stream always starts with reset.',
      },
      'x-mobe-examples': [
        {
          name: 'open',
          kind: 'success',
          description: 'open reset frame',
          params: {},
          result: { type: 'reset', seq: 1, epoch: 'demo-epoch', phase: 'serving', reason: 'open' },
        },
        {
          name: 'history',
          kind: 'success',
          description: 'history notice',
          params: { conversationId: CONVERSATION_ID },
          result: {
            type: 'history',
            seq: 2,
            epoch: 'demo-epoch',
            phase: 'serving',
            conversationId: CONVERSATION_ID,
            version: 'v2',
          },
        },
        {
          name: 'catalog',
          kind: 'success',
          description: 'catalog notice',
          params: { conversationId: CONVERSATION_ID },
          result: { type: 'catalog', seq: 3, epoch: 'demo-epoch', phase: 'reconciled' },
        },
        {
          name: 'expiry',
          kind: 'success',
          description: 'expiry reset notice',
          params: {},
          result: { type: 'reset', seq: 4, epoch: 'demo-epoch', phase: 'serving', reason: 'expiry' },
        },
        {
          name: 'invalid',
          kind: 'invalid-params',
          description: 'invalid scope',
          params: { conversationId: '' },
          error: { code: 'INVALID_ARGUMENT', message: 'invalid document scope' },
        },
        {
          name: 'unavailable',
          kind: 'domain-error',
          description: 'capacity exhausted',
          params: {},
          error: { code: 'DAEMON_UNAVAILABLE', message: 'stream unavailable' },
        },
      ],
    },
  };
  return document;
}

async function readSseUntil(
  response: Response,
  options: { conversationId?: string; targetEvents?: number; targetHeartbeats?: number; readToEnd?: boolean },
): Promise<{ events: SubscriptionNotice[]; heartbeats: number; ended: boolean }> {
  const decoder = new SubscriptionDecoder(options.conversationId);
  const reader = response.body!.getReader();
  const events: SubscriptionNotice[] = [];
  let heartbeats = 0;
  let ended = false;
  try {
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) {
        ended = true;
        decoder.finish();
        break;
      }
      for (const item of decoder.push(chunk.value)) {
        if (item === null) heartbeats += 1;
        else events.push(item);
      }
      if (
        !options.readToEnd &&
        (options.targetEvents === undefined || events.length >= options.targetEvents) &&
        (options.targetHeartbeats === undefined || heartbeats >= options.targetHeartbeats)
      ) {
        await reader.cancel();
        break;
      }
    }
  } finally {
    reader.releaseLock();
  }
  return { events, heartbeats, ended };
}

async function openBrowserSession(
  table: ContractTable,
  selection: Selection,
  options: { heartbeatMs?: number; streamFrameDelayMs?: number; writeTimeoutMs?: number } = {},
) {
  const mock = createContractMock(table, selection, { presets: EMPTY_PRESETS });
  const mockFetch = createContractMockFetch(mock, { ...options, launchGrant: GRANT });
  const opened = await mockFetch(`${MOCK_ORIGIN}/daemon/session`, {
    method: 'POST',
    headers: { 'content-type': 'application/json', 'x-mobe-session-contract': '2' },
    body: JSON.stringify({ grant: GRANT }),
  });
  const session = (await opened.json()) as Record<string, unknown>;
  const headers = (): Record<string, string> => ({
    'x-mobe-view': String(session.view),
    'x-mobe-generation': String(session.generation),
    'x-mobe-csrf': String(session.csrf),
  });
  return { mock, mockFetch, session, headers };
}

describe('accept negotiation helpers', () => {
  it('requires explicit text/event-stream for streams and allows default or json for unary', () => {
    expect(acceptsEventStream('text/event-stream')).toBe(true);
    expect(acceptsEventStream('text/event-stream; charset=utf-8')).toBe(true);
    expect(acceptsEventStream('application/json, text/event-stream;q=0.8')).toBe(true);
    expect(acceptsEventStream('text/event-stream;q=0')).toBe(false);
    expect(acceptsEventStream('*/*')).toBe(false);
    expect(acceptsEventStream('application/json')).toBe(false);
    expect(acceptsEventStream(undefined)).toBe(false);

    expect(acceptsJson(undefined)).toBe(true);
    expect(acceptsJson('*/*')).toBe(true);
    expect(acceptsJson('application/json')).toBe(true);
    expect(acceptsJson('text/event-stream')).toBe(false);
    expect(acceptsJson('text/plain')).toBe(false);
  });
});

describe('core stream planning and metadata', () => {
  it('surfaces stream:true only for stream methods in describe() metadata', () => {
    const mock = createContractMock(realTable, { scenario: 'success' });
    const described = mock.describe() as { methods: Record<string, Record<string, unknown>> };
    expect(described.methods['daemon.subscribe'].stream).toBe(true);
    expect(described.methods['daemon.subscribe'].mutates).toBe(false);
    expect('stream' in described.methods['agent.list']).toBe(false);
  });

  it('opens with reset(open), supports explicit replay, avoids auto catalog churn, and rejects invalid replay specs', () => {
    const table = withDigest(projectContract(syntheticStreamOpenapi(), envelope));
    const mock = createContractMock(table, { scenario: 'success' }, { presets: EMPTY_PRESETS });

    const rootPlan = mock.openStream('demo.stream', {});
    expect(rootPlan.kind).toBe('stream');
    if (rootPlan.kind !== 'stream') throw new Error('expected stream');
    expect(rootPlan.frames.map((frame) => frame.data)).toEqual([
      { type: 'reset', seq: 1, epoch: 'demo-epoch', phase: 'serving', reason: 'open' },
    ]);
    expect(rootPlan.closeAfterFrames).toBe(false);

    const otherScope = mock.openStream('demo.stream', { conversationId: OTHER_CONVERSATION_ID });
    expect(otherScope.kind).toBe('stream');
    if (otherScope.kind !== 'stream') throw new Error('expected stream');
    expect(otherScope.frames.map((frame) => frame.data)).toEqual([
      { type: 'reset', seq: 1, epoch: 'demo-epoch', phase: 'serving', reason: 'open' },
    ]);
    expect(otherScope.closeAfterFrames).toBe(false);

    const matchedScope = mock.openStream('demo.stream', { conversationId: CONVERSATION_ID });
    expect(matchedScope.kind).toBe('stream');
    if (matchedScope.kind !== 'stream') throw new Error('expected stream');
    expect(matchedScope.frames.map((frame) => frame.data)).toEqual([
      { type: 'reset', seq: 1, epoch: 'demo-epoch', phase: 'serving', reason: 'open' },
      {
        type: 'history',
        seq: 2,
        epoch: 'demo-epoch',
        phase: 'serving',
        conversationId: CONVERSATION_ID,
        version: 'v2',
      },
    ]);
    expect(matchedScope.closeAfterFrames).toBe(false);

    const pinnedCatalog = createContractMock(
      table,
      { scenario: 'success', cases: { 'demo.stream': 'catalog' } },
      { presets: EMPTY_PRESETS },
    ).openStream('demo.stream', {});
    expect(pinnedCatalog.kind).toBe('stream');
    if (pinnedCatalog.kind !== 'stream') throw new Error('expected stream');
    expect(pinnedCatalog.frames.map((frame) => frame.data)).toEqual([
      { type: 'reset', seq: 1, epoch: 'demo-epoch', phase: 'serving', reason: 'open' },
      { type: 'catalog', seq: 2, epoch: 'demo-epoch', phase: 'reconciled' },
    ]);
    expect(pinnedCatalog.closeAfterFrames).toBe(true);

    const replayed = createContractMock(
      table,
      { scenario: 'success', streamReplay: { 'demo.stream': ['history', 'catalog'] } },
      { presets: EMPTY_PRESETS },
    ).openStream('demo.stream', { conversationId: CONVERSATION_ID });
    expect(replayed.kind).toBe('stream');
    if (replayed.kind !== 'stream') throw new Error('expected stream');
    expect(replayed.frames.map((frame) => frame.data)).toEqual([
      { type: 'reset', seq: 1, epoch: 'demo-epoch', phase: 'serving', reason: 'open' },
      {
        type: 'history',
        seq: 2,
        epoch: 'demo-epoch',
        phase: 'serving',
        conversationId: CONVERSATION_ID,
        version: 'v2',
      },
      { type: 'catalog', seq: 3, epoch: 'demo-epoch', phase: 'reconciled' },
    ]);
    expect(replayed.closeAfterFrames).toBe(true);

    expect(() =>
      createContractMock(table, { scenario: 'success', streamReplay: { 'demo.list': ['all'] } }, { presets: EMPTY_PRESETS }),
    ).toThrow(ContractError);
    expect(() =>
      createContractMock(table, { scenario: 'success', streamReplay: { 'demo.stream': [] } }, { presets: EMPTY_PRESETS }),
    ).toThrow(ContractError);
    expect(() =>
      createContractMock(table, { scenario: 'success', streamReplay: { 'demo.stream': ['unavailable'] } }, { presets: EMPTY_PRESETS }),
    ).toThrow(ContractError);
    expect(() =>
      createContractMock(
        table,
        { scenario: 'success', cases: { 'demo.stream': 'open' }, streamReplay: { 'demo.stream': ['open'] } },
        { presets: EMPTY_PRESETS },
      ),
    ).toThrow(ContractError);
  });

  it('never auto-emits catalog even when catalog precedes other examples in unpinned success mode', () => {
    const document = syntheticStreamOpenapi();
    const examples = document.paths['/daemon/request/demo.stream'].post['x-mobe-examples'];
    const open = examples.find((item: { name: string }) => item.name === 'open');
    const catalog = examples.find((item: { name: string }) => item.name === 'catalog');
    const invalid = examples.find((item: { name: string }) => item.name === 'invalid');
    const unavailable = examples.find((item: { name: string }) => item.name === 'unavailable');
    document.paths['/daemon/request/demo.stream'].post['x-mobe-examples'] = [open, catalog, invalid, unavailable];
    const table = withDigest(projectContract(document, envelope));
    const mock = createContractMock(table, { scenario: 'success' }, { presets: EMPTY_PRESETS });
    const opened = mock.openStream('demo.stream', { conversationId: CONVERSATION_ID });
    expect(opened.kind).toBe('stream');
    if (opened.kind !== 'stream') throw new Error('expected stream');
    expect(opened.frames.map((frame) => frame.data)).toEqual([
      { type: 'reset', seq: 1, epoch: 'demo-epoch', phase: 'serving', reason: 'open' },
    ]);
    expect(opened.closeAfterFrames).toBe(false);
  });

  it('refuses explicit replay or pinned history frames whose conversationId is outside the requested scope', () => {
    const table = withDigest(projectContract(syntheticStreamOpenapi(), envelope));
    const replayed = createContractMock(
      table,
      { scenario: 'success', streamReplay: { 'demo.stream': ['open', 'history'] } },
      { presets: EMPTY_PRESETS },
    );
    const catalogOnly = replayed.openStream('demo.stream', {});
    expect(catalogOnly.kind).toBe('error');
    if (catalogOnly.kind !== 'error') throw new Error('expected error');
    expect(catalogOnly.response.status).toBe(409);
    expect(catalogOnly.response.payload).toMatchObject({
      ok: false,
      code: 'MOCK_EXAMPLE_MISSING',
      dispatch: 'not-dispatched',
      method: 'demo.stream',
    });

    const otherDoc = replayed.openStream('demo.stream', { conversationId: OTHER_CONVERSATION_ID });
    expect(otherDoc.kind).toBe('error');
    if (otherDoc.kind !== 'error') throw new Error('expected error');
    expect(otherDoc.response.status).toBe(409);
    expect(otherDoc.response.payload).toMatchObject({
      ok: false,
      code: 'MOCK_EXAMPLE_MISSING',
      dispatch: 'not-dispatched',
      method: 'demo.stream',
    });

    const pinnedHistory = createContractMock(
      table,
      { scenario: 'success', cases: { 'demo.stream': 'history' } },
      { presets: EMPTY_PRESETS },
    );
    const pinnedMismatch = pinnedHistory.openStream('demo.stream', { conversationId: OTHER_CONVERSATION_ID });
    expect(pinnedMismatch.kind).toBe('error');
    if (pinnedMismatch.kind !== 'error') throw new Error('expected error');
    expect(pinnedMismatch.response.status).toBe(409);
    expect(pinnedMismatch.response.payload.code).toBe('MOCK_EXAMPLE_MISSING');

    const matched = replayed.openStream('demo.stream', { conversationId: CONVERSATION_ID });
    expect(matched.kind).toBe('stream');
  });
});

describe('Node Contract Mock SSE server', () => {
  it('streams reset(open), heartbeats, digest pin header, and cancels cleanly', async () => {
    const server = await startContractMockServer({
      scenario: 'success',
      table: realTable,
      token: TOKEN,
      port: 0,
      heartbeatMs: 20,
    });
    cleanups.push(() => server.close());

    const metadata = await fetch(`${server.endpoint}/mock/contract`, {
      headers: { authorization: `Bearer ${TOKEN}` },
    });
    expect(metadata.status).toBe(200);
    expect(metadata.headers.get('x-mobe-catalog-digest')).toBe(server.digest);
    const metaJson = (await metadata.json()) as { methods: Record<string, Record<string, unknown>> };
    expect(metaJson.methods['daemon.subscribe'].stream).toBe(true);

    const controller = new AbortController();
    const response = await fetch(`${server.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': server.digest,
      },
      body: JSON.stringify({}),
      signal: controller.signal,
    });
    expect(response.status).toBe(200);
    expect(response.headers.get('content-type')).toBe('text/event-stream; charset=utf-8');
    expect(response.headers.get('cache-control')).toBe('no-store');
    expect(response.headers.get('content-length')).toBeNull();
    expect(response.headers.get('x-mobe-request-id')).toMatch(/^mock-/);
    expect(response.headers.get('x-mobe-catalog-digest')).toBe(server.digest);

    const observed = await readSseUntil(response, { targetEvents: 1, targetHeartbeats: 1 });
    controller.abort();
    expect(observed.events).toEqual([
      { type: 'reset', seq: 1, epoch: 'example-epoch', phase: 'serving', reason: 'open' },
    ]);
    expect(observed.heartbeats).toBeGreaterThanOrEqual(1);
    expect(observed.ended).toBe(false);
  });

  it('enforces Accept, POST, auth, digest pin, and returns normal JSON envelopes on pre-stream errors', async () => {
    const server = await startContractMockServer({
      scenario: 'success',
      table: realTable,
      token: TOKEN,
      port: 0,
    });
    cleanups.push(() => server.close());

    const noAccept = await fetch(`${server.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'content-type': 'application/json',
        'x-mobe-catalog-digest': server.digest,
      },
      body: '{}',
    });
    expect(noAccept.status).toBe(400);
    expect(noAccept.headers.get('content-type')).toBe('application/json; charset=utf-8');
    expect(noAccept.headers.get('x-mobe-catalog-digest')).toBe(server.digest);
    const noAcceptBody = await noAccept.json();
    expect(noAcceptBody).toMatchObject({
      ok: false,
      code: 'INVALID_ARGUMENT',
      dispatch: 'not-dispatched',
      method: 'daemon.subscribe',
    });
    expect(schemaErrors(envelope.$defs.error, noAcceptBody)).toEqual([]);

    const noPin = await fetch(`${server.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'content-type': 'application/json',
        accept: 'text/event-stream',
      },
      body: '{}',
    });
    expect(noPin.status).toBe(400);
    expect(await noPin.json()).toMatchObject({
      ok: false,
      code: 'INVALID_ARGUMENT',
      dispatch: 'not-dispatched',
      method: 'daemon.subscribe',
    });

    const unaryWithSse = await fetch(`${server.endpoint}/daemon/request/agent.list`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'content-type': 'application/json',
        accept: 'text/event-stream',
      },
      body: '{}',
    });
    expect(unaryWithSse.status).toBe(406);
    expect(await unaryWithSse.json()).toMatchObject({
      ok: false,
      code: 'HTTP_NOT_ACCEPTABLE',
      dispatch: 'not-dispatched',
      method: 'agent.list',
    });

    const getStream = await fetch(`${server.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'GET',
      headers: { authorization: `Bearer ${TOKEN}`, accept: 'text/event-stream' },
    });
    expect(getStream.status).toBe(405);

    const noAuth = await fetch(`${server.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: { 'content-type': 'application/json', accept: 'text/event-stream' },
      body: '{}',
    });
    expect(noAuth.status).toBe(401);

    const wrongDigest = await fetch(`${server.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': 'sha256:stale',
      },
      body: '{}',
    });
    expect(wrongDigest.status).toBe(409);
    expect(wrongDigest.headers.get('x-mobe-catalog-digest')).toBe(server.digest);
    const wrongDigestBody = await wrongDigest.json();
    expect(wrongDigestBody).toMatchObject({
      ok: false,
      code: 'CATALOG_MISMATCH',
      dispatch: 'not-dispatched',
      method: 'daemon.subscribe',
    });
    expect(schemaErrors(envelope.$defs.error, wrongDigestBody)).toEqual([]);

    const invalidParams = await fetch(`${server.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': server.digest,
      },
      body: JSON.stringify({ conversationId: '' }),
    });
    expect(invalidParams.status).toBe(400);
    expect(invalidParams.headers.get('content-type')).toBe('application/json; charset=utf-8');
    expect(await invalidParams.json()).toMatchObject({
      ok: false,
      code: 'INVALID_ARGUMENT',
      dispatch: 'not-dispatched',
      method: 'daemon.subscribe',
    });

    const erroredServer = await startContractMockServer({
      scenario: 'error',
      table: realTable,
      token: TOKEN,
      port: 0,
    });
    cleanups.push(() => erroredServer.close());
    const domainError = await fetch(`${erroredServer.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': erroredServer.digest,
      },
      body: '{}',
    });
    expect(domainError.status).toBe(503);
    expect(domainError.headers.get('content-type')).toBe('application/json; charset=utf-8');
    expect(await domainError.json()).toMatchObject({
      ok: false,
      code: 'DAEMON_UNAVAILABLE',
      dispatch: 'dispatched',
      method: 'daemon.subscribe',
    });
  });

  it('respects Node response.write backpressure, bounds pending frames, skips stalled heartbeats, and closes slow readers', async () => {
    class FakeResponse extends EventEmitter {
      writableEnded = false;
      destroyed = false;
      writes: string[] = [];
      acceptWrites = true;
      write(chunk: string): boolean {
        this.writes.push(chunk);
        return this.acceptWrites;
      }
      end(): void {
        this.writableEnded = true;
      }
      destroy(): void {
        this.destroyed = true;
      }
    }

    const fake1 = new FakeResponse();
    fake1.acceptWrites = false;
    let closed1 = false;
    const writer1 = createNodeStreamWriter(fake1 as never, {
      writeTimeoutMs: 500,
      onClose: () => {
        closed1 = true;
      },
    });
    expect(writer1.write('event: reset\ndata: {}\n\n', 'frame')).toBe(true);
    expect(fake1.writes).toHaveLength(1);
    expect(writer1.write(': ping\n\n', 'heartbeat')).toBe(true);
    expect(writer1.write(': ping\n\n', 'heartbeat')).toBe(true);
    expect(fake1.writes).toHaveLength(1);
    expect(writer1.write('event: history\ndata: {}\n\n', 'frame')).toBe(true);
    expect(fake1.writes).toHaveLength(1);
    fake1.acceptWrites = true;
    fake1.emit('drain');
    expect(fake1.writes).toEqual(['event: reset\ndata: {}\n\n', 'event: history\ndata: {}\n\n']);
    expect(closed1).toBe(false);
    writer1.close(false);

    const fakeOverflow = new FakeResponse();
    fakeOverflow.acceptWrites = false;
    let overflowClosed = false;
    const writerOverflow = createNodeStreamWriter(fakeOverflow as never, {
      writeTimeoutMs: 500,
      onClose: () => {
        overflowClosed = true;
      },
    });
    expect(writerOverflow.write('f0', 'frame')).toBe(true);
    for (let i = 1; i <= MAX_PENDING_STREAM_FRAMES; i += 1) {
      expect(writerOverflow.write(`f${i}`, 'frame')).toBe(true);
    }
    expect(writerOverflow.write('overflow', 'frame')).toBe(false);
    expect(overflowClosed).toBe(true);
    expect(fakeOverflow.destroyed).toBe(true);

    const fakeStall = new FakeResponse();
    fakeStall.acceptWrites = false;
    let stallClosed = false;
    const writerStall = createNodeStreamWriter(fakeStall as never, {
      writeTimeoutMs: 30,
      onClose: () => {
        stallClosed = true;
      },
    });
    writerStall.write('f0', 'frame');
    await new Promise((resolve) => setTimeout(resolve, 70));
    expect(stallClosed).toBe(true);
    expect(fakeStall.destroyed).toBe(true);
  });

  it('replays explicit published examples end-to-end through HttpTransport.stream and supports CLI --stream-replay', async () => {
    const server = await startContractMockServer({
      scenario: 'success',
      streamReplay: { 'daemon.subscribe': ['open', 'history', 'catalog'] },
      table: realTable,
      token: TOKEN,
      port: 0,
    });
    cleanups.push(() => server.close());

    const transport = new HttpTransport({
      baseUrl: server.endpoint,
      token: TOKEN,
      expectedCatalogDigest: server.digest,
    });
    const decoder = new SubscriptionDecoder(CONVERSATION_ID);
    const events: SubscriptionNotice[] = [];
    const controller = new AbortController();
    const outcome = await transport.stream(
      'daemon.subscribe',
      { conversationId: CONVERSATION_ID },
      controller.signal,
      (chunk) => {
        for (const item of decoder.push(chunk)) {
          if (item !== null) events.push(item);
        }
      },
    );
    decoder.finish();
    expect(outcome).toBe('disconnected');
    expect(events).toEqual([
      { type: 'reset', seq: 1, epoch: 'example-epoch', phase: 'serving', reason: 'open' },
      {
        type: 'history',
        seq: 2,
        epoch: 'example-epoch',
        phase: 'serving',
        conversationId: CONVERSATION_ID,
        version: 'v2',
      },
      { type: 'catalog', seq: 3, epoch: 'example-epoch', phase: 'reconciled' },
    ]);

    const directory = mkdtempSync(join(tmpdir(), 'contract-mock-stream-cli-'));
    cleanups.push(() => rmSync(directory, { recursive: true, force: true }));
    const openapiPath = join(directory, 'openapi.json');
    const presetsPath = join(directory, 'presets.json');
    writeFileSync(openapiPath, JSON.stringify(syntheticStreamOpenapi()));
    writeFileSync(presetsPath, JSON.stringify(EMPTY_PRESETS));

    const okCheck = spawnSync(
      process.execPath,
      [
        SERVE,
        '--scenario',
        'success',
        '--stream-replay',
        'demo.stream=open,history,catalog',
        '--openapi',
        openapiPath,
        '--presets',
        presetsPath,
        '--check',
      ],
      { encoding: 'utf8', timeout: 30_000 },
    );
    expect(okCheck.status).toBe(0);
    expect(okCheck.stdout).toContain('demo.stream/open: 200 success');

    const badCheck = spawnSync(
      process.execPath,
      [
        SERVE,
        '--scenario',
        'success',
        '--stream-replay',
        'demo.list=all',
        '--openapi',
        openapiPath,
        '--presets',
        presetsPath,
        '--check',
      ],
      { encoding: 'utf8', timeout: 30_000 },
    );
    expect(badCheck.status).toBe(2);
    expect(badCheck.stderr).toMatch(/^BLOCKED /);
  });
});

describe('Browser Contract Mock SSE form and parity with Node', () => {
  it('streams reset(open), heartbeats, cancellation, logout revocation, and explicit replay', async () => {
    const browser = await openBrowserSession(
      realTable,
      { scenario: 'success' },
      { heartbeatMs: 20 },
    );

    const controller = new AbortController();
    const response = await browser.mockFetch(`${MOCK_ORIGIN}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        ...browser.headers(),
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': realTable.digest,
      },
      body: '{}',
      signal: controller.signal,
    });
    expect(response.status).toBe(200);
    expect(response.headers.get('content-type')).toBe('text/event-stream; charset=utf-8');
    expect(response.headers.get('cache-control')).toBe('no-store');
    expect(response.headers.get('content-length')).toBeNull();
    expect(response.headers.get('x-mobe-catalog-digest')).toBe(realTable.digest);
    expect(response.headers.get('x-mobe-request-id')).toMatch(/^mock-/);

    const observed = await readSseUntil(response, { targetEvents: 1, targetHeartbeats: 1 });
    controller.abort();
    expect(observed.events).toEqual([
      { type: 'reset', seq: 1, epoch: 'example-epoch', phase: 'serving', reason: 'open' },
    ]);
    expect(observed.heartbeats).toBeGreaterThanOrEqual(1);

    const liveResponse = await browser.mockFetch(`${MOCK_ORIGIN}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        ...browser.headers(),
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': realTable.digest,
      },
      body: '{}',
    });
    const reader = liveResponse.body!.getReader();
    const first = await reader.read();
    expect(first.done).toBe(false);
    await browser.mockFetch(`${MOCK_ORIGIN}/daemon/session/logout`, {
      method: 'POST',
      headers: { ...browser.headers(), 'content-type': 'application/json' },
      body: '{}',
    });
    const afterLogout = await reader.read();
    expect(afterLogout.done).toBe(true);
    reader.releaseLock();
  });

  it('bounds browser heartbeat queueing and closes stalled readers that do not consume', async () => {
    const browser = await openBrowserSession(
      realTable,
      { scenario: 'success' },
      { heartbeatMs: 10, writeTimeoutMs: 60 },
    );
    const response = await browser.mockFetch(`${MOCK_ORIGIN}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        ...browser.headers(),
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': realTable.digest,
      },
      body: '{}',
    });
    expect(response.status).toBe(200);
    await new Promise((resolve) => setTimeout(resolve, 220));
    const reader = response.body!.getReader();
    let chunks = 0;
    let ended = false;
    while (chunks < MAX_PENDING_STREAM_FRAMES + 5) {
      const next = await reader.read();
      if (next.done) {
        ended = true;
        break;
      }
      chunks += 1;
    }
    reader.releaseLock();
    expect(ended).toBe(true);
    expect(chunks).toBeLessThanOrEqual(MAX_PENDING_STREAM_FRAMES);
  });

  it('matches host 400 INVALID_ARGUMENT refusal on browser stream without Accept or without pin', async () => {
    const browser = await openBrowserSession(realTable, { scenario: 'success' });
    const missingAccept = await browser.mockFetch(`${MOCK_ORIGIN}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        ...browser.headers(),
        'content-type': 'application/json',
        'x-mobe-catalog-digest': realTable.digest,
      },
      body: '{}',
    });
    expect(missingAccept.status).toBe(400);
    expect(missingAccept.headers.get('x-mobe-catalog-digest')).toBeNull();
    expect(await missingAccept.json()).toMatchObject({
      ok: false,
      code: 'INVALID_ARGUMENT',
      message: 'expected a pinned read-only stream',
      dispatch: 'not-dispatched',
      method: 'daemon.subscribe',
    });

    const missingPin = await browser.mockFetch(`${MOCK_ORIGIN}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        ...browser.headers(),
        'content-type': 'application/json',
        accept: 'text/event-stream',
      },
      body: '{}',
    });
    expect(missingPin.status).toBe(400);
    expect(missingPin.headers.get('x-mobe-catalog-digest')).toBeNull();
    expect(await missingPin.json()).toMatchObject({
      ok: false,
      code: 'INVALID_ARGUMENT',
      message: 'expected a pinned read-only stream',
      dispatch: 'not-dispatched',
      method: 'daemon.subscribe',
    });
  });

  it('matches Node SSE replay and refusal responses identically', async () => {
    const selection: Selection = {
      scenario: 'success',
      streamReplay: { 'daemon.subscribe': ['open', 'history', 'catalog'] },
    };
    const nodeServer = await startContractMockServer({
      ...selection,
      table: realTable,
      token: TOKEN,
      port: 0,
    });
    cleanups.push(() => nodeServer.close());
    const browser = await openBrowserSession(realTable, selection);

    const nodeSse = await fetch(`${nodeServer.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': realTable.digest,
      },
      body: JSON.stringify({ conversationId: CONVERSATION_ID }),
    });
    const browserSse = await browser.mockFetch(`${MOCK_ORIGIN}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        ...browser.headers(),
        'content-type': 'application/json',
        accept: 'text/event-stream',
        'x-mobe-catalog-digest': realTable.digest,
      },
      body: JSON.stringify({ conversationId: CONVERSATION_ID }),
    });

    expect(nodeSse.status).toBe(200);
    expect(browserSse.status).toBe(200);
    expect(nodeSse.headers.get('content-type')).toBe(browserSse.headers.get('content-type'));
    expect(nodeSse.headers.get('cache-control')).toBe(browserSse.headers.get('cache-control'));
    expect(nodeSse.headers.get('x-mobe-catalog-digest')).toBe(browserSse.headers.get('x-mobe-catalog-digest'));
    expect(nodeSse.headers.get('content-length')).toBeNull();
    expect(browserSse.headers.get('content-length')).toBeNull();

    const nodeEvents = await readSseUntil(nodeSse, { conversationId: CONVERSATION_ID, readToEnd: true });
    const browserEvents = await readSseUntil(browserSse, { conversationId: CONVERSATION_ID, readToEnd: true });
    expect(nodeEvents).toEqual(browserEvents);
    expect(nodeEvents.ended).toBe(true);
    expect(nodeEvents.events).toHaveLength(3);

    const nodeRefused = await fetch(`${nodeServer.endpoint}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        authorization: `Bearer ${TOKEN}`,
        'content-type': 'application/json',
        accept: 'application/json',
        'x-mobe-catalog-digest': realTable.digest,
      },
      body: '{}',
    });
    const browserRefused = await browser.mockFetch(`${MOCK_ORIGIN}/daemon/request/daemon.subscribe`, {
      method: 'POST',
      headers: {
        ...browser.headers(),
        'content-type': 'application/json',
        accept: 'application/json',
        'x-mobe-catalog-digest': realTable.digest,
      },
      body: '{}',
    });
    expect(nodeRefused.status).toBe(400);
    expect(browserRefused.status).toBe(400);
    expect(await nodeRefused.json()).toMatchObject({
      ok: false,
      code: 'INVALID_ARGUMENT',
      dispatch: 'not-dispatched',
      method: 'daemon.subscribe',
    });
    expect(await browserRefused.json()).toMatchObject({
      ok: false,
      code: 'INVALID_ARGUMENT',
      dispatch: 'not-dispatched',
      method: 'daemon.subscribe',
    });
  });
});
