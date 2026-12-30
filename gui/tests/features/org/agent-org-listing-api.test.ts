import { expect, it, vi } from 'vitest';
import { createConnectedGuiCapabilities } from '../../../src/app/capabilities';
import { DomainError, HttpError, TransportError } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import { connectContractMock } from '../../../src/dev/contract-mock';
import { createAgentOrgListingApi } from '../../../src/features/org/impl/api/agent-org-listing';

const name = `a.${'a'.repeat(26)}`;
const org = '10000000-0000-4000-8000-000000000001';
const row = { org: 'Example team', spaceId: org, listed: true } as const;

function setup() {
  const list = vi.fn<GeneratedClient['agent']['org']['list']>().mockResolvedValue({ agentId: name, orgs: [row] });
  const add = vi.fn<GeneratedClient['agent']['org']['add']>().mockResolvedValue({ agentId: name, ...row, changed: true });
  const remove = vi.fn<GeneratedClient['agent']['org']['remove']>().mockResolvedValue({ agentId: name, ...row, listed: false, changed: true });
  return { client: { agent: { org: { list, add, remove } } }, list, add, remove };
}

function diagnostics(dispatch: 'dispatched' | 'not-dispatched' | 'unknown', status: number | null = null) {
  return {
    dispatch, attempts: 1, requestId: 'test-request', method: 'agent.org.remove',
    status, catalogDigest: null, startedAt: 0, durationMs: 0,
  };
}

for (const method of ['agent.org.list', 'agent.org.add', 'agent.org.remove']) {
  it(`omits the capability when ${method} is unavailable`, () => {
    const { client, list } = setup();
    const api = createAgentOrgListingApi(client, (candidate) => ({ available: candidate !== method }));
    expect(api).toBeUndefined();
    expect(list).not.toHaveBeenCalled();
  });
}

it('serves the shared listing capability through generated Contract Mock examples', async () => {
  const { connection } = await connectContractMock({ scenario: 'success' });
  const api = createConnectedGuiCapabilities(connection).orgSource?.agentListing;
  expect(api).toBeDefined();
  const result = await api!.list(name, new AbortController().signal);
  expect(result).toMatchObject({ kind: 'ok', value: [{ org: 'Build team', listed: true }] });
  if (result.kind !== 'ok') throw new Error('Expected the joined-organizations example');
  const [joined] = result.value;
  await expect(api!.setListed(name, joined.spaceId, false)).resolves.toEqual({
    kind: 'ok', value: { ...joined, listed: false },
  });
  await expect(api!.setListed(name, joined.spaceId, true)).resolves.toEqual({ kind: 'ok', value: joined });
});

it('distinguishes the generated listing refusals that share HTTP 500', async () => {
  const { connection } = await connectContractMock({
    scenario: 'success',
    cases: {
      'agent.org.list': 'agent-on-another-device',
      'agent.org.add': 'not-joined',
      'agent.org.remove': 'pending-adoption',
    },
  });
  const client = connection.client;
  const params = { name, org };
  await expect(client.agent.org.add(params)).rejects.toMatchObject({ code: 'ORG_SPACE_NOT_JOINED', diagnostics: { status: 500 } });
  await expect(client.agent.org.remove(params)).rejects.toMatchObject({ code: 'SERVICE_UNAVAILABLE', diagnostics: { status: 500 } });
  await expect(client.agent.org.list({ name })).rejects.toMatchObject({ code: 'AGENT_NOT_ON_THIS_DEVICE', diagnostics: { status: 409 } });

  const api = createConnectedGuiCapabilities(connection).orgSource!.agentListing!;
  await expect(api.setListed(name, org, true)).resolves.toEqual({ kind: 'refused' });
  await expect(api.setListed(name, org, false)).resolves.toEqual({ kind: 'error', retryable: true });
  await expect(api.list(name, new AbortController().signal)).resolves.toEqual({ kind: 'other-device' });
});

it('uses the Agent ID and space ID for all listing requests', async () => {
  const { client, list, add, remove } = setup();
  const api = createAgentOrgListingApi(client)!;
  const signal = new AbortController().signal;
  await expect(api.list(name, signal)).resolves.toEqual({ kind: 'ok', value: [row] });
  await expect(api.setListed(name, org, false)).resolves.toEqual({ kind: 'ok', value: { ...row, listed: false } });
  await expect(api.setListed(name, org, true)).resolves.toEqual({ kind: 'ok', value: row });
  expect(list).toHaveBeenCalledWith({ name }, { signal });
  expect(remove).toHaveBeenCalledWith({ name, org });
  expect(add).toHaveBeenCalledWith({ name, org });
});

it('distinguishes device refusal, retryable failure and an unknown write outcome', async () => {
  const { client, list, remove } = setup();
  const api = createAgentOrgListingApi(client)!;
  list.mockRejectedValueOnce(new DomainError('AGENT_NOT_ON_THIS_DEVICE', 'Remote', undefined, diagnostics('dispatched', 409)));
  list.mockRejectedValueOnce(new DomainError('SERVICE_UNAVAILABLE', 'Unavailable', { retryable: true }, diagnostics('dispatched', 500)));
  remove.mockRejectedValueOnce(new TransportError('network', 'NETWORK', 'Lost reply', diagnostics('unknown')));
  await expect(api.list(name, new AbortController().signal)).resolves.toEqual({ kind: 'other-device' });
  await expect(api.list(name, new AbortController().signal)).resolves.toEqual({ kind: 'error', retryable: true });
  await expect(api.setListed(name, org, false)).resolves.toEqual({ kind: 'unknown' });
  expect(remove).toHaveBeenCalledTimes(1);
});

it('distinguishes a missing listing from a general read error', async () => {
  const { client, list } = setup();
  const api = createAgentOrgListingApi(client)!;
  list.mockRejectedValueOnce(new DomainError('AGENT_NOT_FOUND', 'Agent was not found.', undefined, diagnostics('dispatched')));
  await expect(api.list(name, new AbortController().signal)).resolves.toEqual({ kind: 'not-visible' });
});

it('rereads after an actor times out waiting for an admitted write', async () => {
  const { client, list, remove } = setup();
  const api = createAgentOrgListingApi(client)!;
  const timeout = new DomainError('ORG_ACTOR_TIMEOUT', 'No actor reply', undefined, diagnostics('dispatched'));
  list.mockRejectedValueOnce(timeout);
  remove.mockRejectedValueOnce(timeout);
  await expect(api.list(name, new AbortController().signal)).resolves.toEqual({ kind: 'error', retryable: true });
  await expect(api.setListed(name, org, false)).resolves.toEqual({ kind: 'unknown' });
});

it.each([
  ['AGENT_NOT_FOUND', 404],
  ['ORG_SPACE_NOT_JOINED', 500],
])('reports %s on a write as refused so the list is read again', async (code, status) => {
  const { client, add } = setup();
  add.mockRejectedValueOnce(new DomainError(code, code, undefined, diagnostics('dispatched', status)));
  await expect(createAgentOrgListingApi(client)!.setListed(name, org, true)).resolves.toEqual({ kind: 'refused' });
  expect(add).toHaveBeenCalledTimes(1);
});

it.each([true, false])('rereads a replaced listing instead of offering a write retry, listed=%s', async listed => {
  const { client, add, remove } = setup();
  const change = listed ? add : remove;
  change.mockRejectedValueOnce(new DomainError('SERVICE_UNAVAILABLE', 'Sync failed', {
    retryable: true, outcomeUnknown: true,
  }, diagnostics('dispatched', 500)));
  await expect(createAgentOrgListingApi(client)!.setListed(name, org, listed)).resolves.toEqual({ kind: 'unknown' });
  expect(change).toHaveBeenCalledTimes(1);
});

it.each([true, false, undefined])('uses retryable=%s from an HTTP 500 domain response', async (retryable) => {
  const { client, add } = setup();
  const api = createAgentOrgListingApi(client)!;
  add.mockRejectedValueOnce(new DomainError('SERVICE_UNAVAILABLE', 'Unavailable', { retryable }, diagnostics('dispatched', 500)));
  await expect(api.setListed(name, org, true)).resolves.toEqual({ kind: 'error', retryable: retryable === true });
});

it('does not infer retryability from HTTP 503 alone', async () => {
  const { client, list, add } = setup();
  const api = createAgentOrgListingApi(client)!;
  const error = new HttpError('HTTP_503', 'Unavailable', 503, diagnostics('not-dispatched', 503));
  list.mockRejectedValueOnce(error);
  add.mockRejectedValueOnce(error);
  await expect(api.list(name, new AbortController().signal)).resolves.toEqual({ kind: 'error', retryable: false });
  await expect(api.setListed(name, org, true)).resolves.toEqual({ kind: 'error', retryable: false });
});
