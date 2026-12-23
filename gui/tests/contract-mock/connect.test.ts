/**
 * Front-end development without a backend: `connectContractMock`.
 *
 * Decision record (1e-2, 2026-11-15)
 * - The generated client, the transport and the bootstrap are the product's own;
 *   only `fetch` is the in-browser Contract Mock. Reads and refusals therefore
 *   arrive as the typed results and errors a page sees from the real host.
 * - This runs in jsdom on purpose: it proves `Response`, `Headers` and
 *   `crypto` are available where component tests and the dev preview run.
 */

import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { DomainError } from '../../src/client';
import { createGeneratedClient } from '../../src/client/generated';
import { SubscriptionDecoder } from '../../src/client/subscription';
import type { SubscriptionNotice } from '../../src/client/subscription';
import { HttpTransport } from '../../src/client/transport';
import { MOCK_ORIGIN, createContractMock, createContractMockFetch, projectContract, withDigest } from '../../contract-mock/index.ts';
import { connectContractMock, contractExamples } from '../../src/dev/contract-mock';

describe('connectContractMock', () => {
  it('opens a contract-mock session and serves the declared example', async () => {
    const bootstrap = await connectContractMock({ scenario: 'success' });
    expect(bootstrap.session.driver).toBe('contract-mock');
    expect(bootstrap.session.phase).toBe('ready');
    const declared = contractExamples('agent.list').find((example) => example.kind === 'success');
    await expect(bootstrap.connection.client.agent.list({})).resolves.toEqual(declared?.result);
  });

  it('serves the empty scenario', async () => {
    const bootstrap = await connectContractMock({ scenario: 'empty' });
    const declared = contractExamples('agent.list').find((example) => example.kind === 'empty');
    await expect(bootstrap.connection.client.agent.list({})).resolves.toEqual(declared?.result);
  });

  it('pins a declared error case for one method', async () => {
    const declared = contractExamples('agent.list').find((example) => example.kind === 'domain-error');
    const bootstrap = await connectContractMock({ scenario: 'success', cases: { 'agent.list': declared!.name } });
    const refusal = await bootstrap.connection.client.agent.list({}).catch((error: unknown) => error);
    expect(refusal).toBeInstanceOf(DomainError);
    expect(refusal).toMatchObject({ code: declared!.error!.code, dispatch: 'dispatched' });
  });

  it('refuses a method without a case instead of inventing a payload', async () => {
    const bootstrap = await connectContractMock({ scenario: 'unconfigured' });
    const refusal = await bootstrap.connection.client.agent.list({}).catch((error: unknown) => error);
    expect(refusal).toMatchObject({ code: 'MOCK_SCENARIO_MISSING', dispatch: 'not-dispatched' });
  });

  it('rejects an unknown preset before any request', async () => {
    await expect(connectContractMock({ preset: 'no-such-preset' })).rejects.toThrow(/unknown preset/);
  });

  it('streams daemon.subscribe through HttpTransport and the generated client in jsdom', async () => {
    const openapi = JSON.parse(readFileSync(resolve(process.cwd(), '../contract/daemon-request/openapi.json'), 'utf8'));
    const envelope = JSON.parse(
      readFileSync(resolve(process.cwd(), '../contract/daemon-request/http-envelope.schema.json'), 'utf8'),
    );
    const table = withDigest(projectContract(openapi, envelope));
    const mock = createContractMock(table, {
      scenario: 'success',
      streamReplay: { 'daemon.subscribe': ['open', 'history', 'catalog'] },
    });
    const mockFetch = createContractMockFetch(mock, { launchGrant: 'jsdom-stream-grant' });
    const opened = await mockFetch(`${MOCK_ORIGIN}/daemon/session`, {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-mobe-session-contract': '2' },
      body: JSON.stringify({ grant: 'jsdom-stream-grant' }),
    });
    const session = (await opened.json()) as { view: string; generation: string; csrf: string; catalog: { digest: string } };
    const transport = new HttpTransport({
      baseUrl: MOCK_ORIGIN,
      fetch: mockFetch,
      expectedCatalogDigest: session.catalog.digest,
      auth: {
        mode: 'same-origin-session',
        session: () => session,
        mutates: () => false,
      },
    });
    const client = createGeneratedClient(transport);
    const conversationId = 'c.conversationoneaaaaaaaaaaa';
    const decoder = new SubscriptionDecoder(conversationId);
    const received: SubscriptionNotice[] = [];
    const controller = new AbortController();
    const outcome = await client.daemon.subscribe(
      { conversationId },
      controller.signal,
      (chunk) => {
        for (const item of decoder.push(chunk)) {
          if (item !== null) received.push(item);
        }
      },
    );
    decoder.finish();
    expect(outcome).toBe('disconnected');
    expect(received).toEqual([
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
  });
});

describe('contractExamples', () => {
  it('lists the declared cases of a method and nothing for an unknown one', () => {
    expect(contractExamples('agent.list').map((example) => example.name)).toContain('one-agent');
    expect(contractExamples('no.such.method')).toEqual([]);
  });
});
