/**
 * Decision record (GUI rework P5, 2026-12-09):
 * - Feed and notification tests connect through the product's own session bootstrap, transport and generated
 *   client to the in-browser Contract Mock built from the published `openapi.json`; no test writes an answer.
 * - `without` drops methods from the projected table, so the served catalog lacks them exactly as a real daemon
 *   lacks a declared-only method: the client's `methodAccess` refuses them with `METHOD_NOT_FOUND` before
 *   dispatch. `calls` records what reached the mock, so a test can prove a refused method was never sent.
 * - The contract is read from a path string, as the other Contract Mock tests do (jsdom's URL is not the one
 *   node:url accepts).
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { connectBrowserBackend } from '../../../src/app/backend';
import {
  MOCK_ORIGIN,
  createContractMock,
  createContractMockFetch,
  projectContract,
  withDigest,
  type Selection,
} from '../../../contract-mock/index.ts';

const CONTRACT = resolve(dirname(fileURLToPath(import.meta.url)), '../../../../contract/daemon-request');
const contractFile = (name: string) => JSON.parse(readFileSync(resolve(CONTRACT, name), 'utf8'));

export interface MockCall {
  readonly method: string;
  readonly params: unknown;
}

export async function connectFeedMock(selection: Selection = { scenario: 'success' }, without: readonly string[] = []) {
  const projection = projectContract(contractFile('openapi.json'), contractFile('http-envelope.schema.json'));
  for (const method of without) delete (projection.methods as Record<string, unknown>)[method];
  const mock = createContractMock(withDigest(projection), selection);
  const calls: MockCall[] = [];
  const handle = mock.handle;
  mock.handle = (method, params) => {
    calls.push({ method, params });
    return handle(method, params);
  };
  const memory = new Map<string, string>();
  const bootstrap = await connectBrowserBackend({
    fetch: createContractMockFetch(mock),
    storage: {
      getItem: (key) => memory.get(key) ?? null,
      setItem: (key, value) => { memory.set(key, value); },
      removeItem: (key) => { memory.delete(key); },
    },
    location: { origin: MOCK_ORIGIN, hash: '#grant=contract-mock-launch', pathname: '/', search: '' },
    history: { replaceState() {} },
  });
  return { connection: bootstrap.connection, calls };
}
