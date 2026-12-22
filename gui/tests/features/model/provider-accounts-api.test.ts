// @vitest-environment node
/**
 * Decision record (GUI rework P4 layer A, 2026-12-09): the provider-accounts port is the only GUI caller of
 * `user.provider.*` (`agent.provider.*` and `agent.secret.*` are retired and never called). Round trips go
 * through the real Contract Mock; parameter shapes are pinned on a typed client stub because the mock answers
 * by example and does not reveal what was sent.
 */
import { describe, expect, it, vi } from 'vitest';
import { DomainError, type MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import { connectContractMock } from '../../../src/dev/contract-mock/index.ts';
import { createProviderAccountsApi, ProviderRequestError } from '../../../src/features/model';

async function mockApi(cases: Record<string, string> = {}) {
  const bootstrap = await connectContractMock({ scenario: 'success', cases });
  const api = createProviderAccountsApi({ client: bootstrap.connection.client, methodAccess: bootstrap.connection.methodAccess });
  if (!api) throw new Error('provider port missing under the Contract Mock');
  return api;
}

function stubClient() {
  const login = Object.assign(vi.fn(async () => ({ provider: 'example', state: 'ready' })), {
    status: vi.fn(async () => ({ operationId: 'op', state: 'waiting' as const })),
    callback: vi.fn(async () => ({ operationId: 'op', state: 'done' as const })),
    cancel: vi.fn(async () => ({ accepted: true as const, operationId: 'op' })),
  });
  const provider = {
    list: vi.fn(async () => ({ providers: [] })),
    login,
    logout: vi.fn(async () => ({ provider: 'example', state: 'removed' as const })),
  };
  return { client: { user: { provider } } as unknown as Pick<GeneratedClient, 'user'>, provider };
}

const diagnostics = { dispatch: 'dispatched' } as never;

describe('provider accounts port against the Contract Mock', () => {
  it('lists the declared provider with its keys and accounts', async () => {
    const api = await mockApi();
    expect(await api.list()).toEqual([
      { provider: 'example', icon: 'deepseek-color', enabled: true, accounts: [], keys: [{ keyId: 'sample-key-id', enabled: true }] },
    ]);
  });

  it('begins a subscription login, polls it, hands over the callback and cancels', async () => {
    const api = await mockApi();
    expect(await api.beginLogin!('example')).toEqual({
      operationId: 'example-flow', state: 'waiting', userCode: 'AB-CD', verificationUrl: 'https://example.test/device',
    });
    expect((await api.loginStatus!('example-flow')).state).toBe('waiting');
    expect((await api.submitCallback!('example-flow', 'https://example.test/callback')).state).toBe('done');
    await expect(api.cancelLogin!('example-flow')).resolves.toBeUndefined();
  });

  it('removes one key', async () => {
    const api = await mockApi();
    await expect(api.removeCredential!('example', { kind: 'key', id: 'sample-key-id' })).resolves.toBeUndefined();
  });
});

describe('provider accounts port parameters', () => {
  it('does not treat unrelated credentials or a pending login as key acceptance', async () => {
    const { client, provider } = stubClient();
    const api = createProviderAccountsApi({ client })!;
    for (const result of [{ provider: 'other', state: 'ready' }, { provider: 'example', state: 'waiting' }]) {
      provider.login.mockResolvedValueOnce(result);
      await expect(api.importKey!({ provider: 'example', secret: 'test-only' })).rejects.toThrow();
    }
  });
  it('sends a subscription login without secret or new', async () => {
    const { client, provider } = stubClient();
    provider.login.mockResolvedValueOnce({ operationId: 'op', state: 'installing' } as never);
    const api = createProviderAccountsApi({ client })!;
    await api.beginLogin!('example');
    expect(provider.login).toHaveBeenCalledWith({ provider: 'example', kind: 'subscription' });
  });

  it('omits new for append and sends new:true only for createOnly', async () => {
    const { client, provider } = stubClient();
    const api = createProviderAccountsApi({ client })!;
    await api.importKey!({ provider: 'example', secret: 'k-1' });
    await api.importKey!({ provider: 'example', secret: 'k-2', createOnly: false });
    await api.importKey!({ provider: 'example', secret: 'k-3', createOnly: true });
    expect(provider.login.mock.calls).toEqual([
      [{ provider: 'example', kind: 'api-key', secret: 'k-1' }],
      [{ provider: 'example', kind: 'api-key', secret: 'k-2' }],
      [{ provider: 'example', kind: 'api-key', secret: 'k-3', new: true }],
    ]);
  });

  it('removes an account by accountId and a key by keyId', async () => {
    const { client, provider } = stubClient();
    const api = createProviderAccountsApi({ client })!;
    await api.removeCredential!('example', { kind: 'account', id: 'acct-1' });
    await api.removeCredential!('example', { kind: 'key', id: 'key-1' });
    expect(provider.logout.mock.calls).toEqual([
      [{ provider: 'example', accountId: 'acct-1' }],
      [{ provider: 'example', keyId: 'key-1' }],
    ]);
  });

  it('turns a client failure into a provider failure that names the action', async () => {
    const { client, provider } = stubClient();
    provider.logout.mockRejectedValueOnce(new DomainError('MODEL_CONFIGURATION_CONFLICT', 'last key', null, diagnostics));
    const api = createProviderAccountsApi({ client })!;
    const failure = await api.removeCredential!('example', { kind: 'key', id: 'key-1' }).catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(ProviderRequestError);
    expect(failure).toMatchObject({ code: 'MODEL_CONFIGURATION_CONFLICT', action: 'remove', dispatch: 'dispatched' });
  });

  it('carries the service failure reason without copying the upstream message', async () => {
    const { client, provider } = stubClient();
    provider.list.mockRejectedValueOnce(new DomainError('SERVICE_UNAVAILABLE', 'private diagnostic',
      { reason: 'service-unavailable', detail: 'private diagnostic' }, diagnostics));
    const api = createProviderAccountsApi({ client })!;
    const failure = await api.list().catch((error: unknown) => error);
    expect(failure).toMatchObject({ reason: 'service-unavailable', action: 'list', method: 'user.provider.list' });
    expect(JSON.stringify(failure)).not.toContain('private diagnostic');
  });

  it('drops arbitrary service reasons at the account port', async () => {
    const { client, provider } = stubClient();
    provider.list.mockRejectedValueOnce(new DomainError('SERVICE_UNAVAILABLE', 'private diagnostic',
      { reason: 'unexpected private value' }, diagnostics));
    const api = createProviderAccountsApi({ client })!;
    const failure = await api.list().catch((error: unknown) => error);
    expect(failure).toBeInstanceOf(ProviderRequestError);
    expect(JSON.stringify(failure)).not.toContain('private');
  });

  it('rejects a result outside the contract instead of passing it on', async () => {
    const { client, provider } = stubClient();
    provider.list.mockResolvedValueOnce({ providers: [{ provider: 'x' }] } as never);
    const api = createProviderAccountsApi({ client })!;
    await expect(api.list()).rejects.toMatchObject({ code: 'RESULT_INVALID', action: 'list' });
  });
});

describe('provider accounts port and the served catalog', () => {
  const refusing = (...refused: string[]): MethodAccess => (method) =>
    refused.includes(method) ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true };

  it('is absent when the catalog refuses user.provider.list', () => {
    const { client } = stubClient();
    expect(createProviderAccountsApi({ client, methodAccess: refusing('user.provider.list') })).toBeUndefined();
  });

  it('drops each refused write and keeps the rest', () => {
    const { client } = stubClient();
    const api = createProviderAccountsApi({
      client,
      methodAccess: refusing('user.provider.login.callback', 'user.provider.logout'),
    })!;
    expect(api.submitCallback).toBeUndefined();
    expect(api.removeCredential).toBeUndefined();
    expect(api.importKey).toBeTypeOf('function');
    expect(api.beginLogin).toBeTypeOf('function');
    expect(api.loginStatus).toBeTypeOf('function');
    expect(api.cancelLogin).toBeTypeOf('function');
  });

  it('drops the subscription flow when the status read is refused, since a login could not be followed', () => {
    const { client } = stubClient();
    const api = createProviderAccountsApi({ client, methodAccess: refusing('user.provider.login.status') })!;
    expect(api.beginLogin).toBeUndefined();
    expect(api.importKey).toBeTypeOf('function');
  });
});
