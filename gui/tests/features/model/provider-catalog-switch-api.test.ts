// @vitest-environment node
/**
 * Decision record (ppx-p4 model slice, 2026-12-12):
 * - Focused API and failure-copy tests for `user.provider.catalog` and `user.provider.setEnabled`.
 * - Reads declared success examples via `contractExamples('user.provider.catalog')` and exercises Contract Mock
 *   cases directly; modified copies are used only for malformed payload and echo-mismatch negative controls.
 */
import { describe, expect, it, vi } from 'vitest';
import { DomainError, type MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import type { UserProviderCatalogResult } from '../../../src/client/generated/types';
import { connectContractMock, contractExamples } from '../../../src/dev/contract-mock/index.ts';
import {
  createProviderAccountsApi,
  failureCopy,
  ProviderRequestError,
} from '../../../src/features/model';

const DECLARED_CATALOG = contractExamples('user.provider.catalog')
  .find((item) => item.kind === 'success')!.result as unknown as UserProviderCatalogResult;

async function mockApi(cases: Record<string, string> = {}) {
  const bootstrap = await connectContractMock({ scenario: 'success', cases });
  const api = createProviderAccountsApi({
    client: bootstrap.connection.client,
    methodAccess: bootstrap.connection.methodAccess,
  });
  if (!api) throw new Error('provider port missing under Contract Mock');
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
    catalog: vi.fn(async () => DECLARED_CATALOG),
    login,
    logout: vi.fn(async () => ({ provider: 'example', state: 'removed' as const })),
    setEnabled: vi.fn(async (params: Record<string, unknown>) => params),
  };
  return { client: { user: { provider } } as unknown as Pick<GeneratedClient, 'user'>, provider };
}

const refusing = (...refused: string[]): MethodAccess => (method) =>
  refused.includes(method) ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true };

const diagnostics = { dispatch: 'dispatched' } as never;

describe('catalog and setEnabled against the Contract Mock', () => {
  it('reads declared choices and capabilities from user.provider.catalog', async () => {
    const api = await mockApi({ 'user.provider.catalog': 'accepted' });
    expect(await api.catalog!()).toEqual(DECLARED_CATALOG);
    const emptyApi = await mockApi({ 'user.provider.catalog': 'empty' });
    expect(await emptyApi.catalog!()).toEqual({ choices: [], capabilities: [] });
    const detailed = await mockApi({ 'user.provider.catalog': 'directory' });
    const catalog = await detailed.catalog!();
    expect(catalog.directory?.providers[0].models?.[0]).toMatchObject({ id: 'demo', context: 8192 });
    expect(catalog.directory?.groups?.[0].id).toBe('group/work');
  });

  it('toggles a provider or one key with verified echo against Contract Mock', async () => {
    const api = await mockApi();
    await expect(
      api.setEnabled!({ provider: 'example', scope: 'provider', enabled: false }),
    ).resolves.toBeUndefined();

    const keyApi = await mockApi({ 'user.provider.setEnabled': 'key-disabled' });
    await expect(
      keyApi.setEnabled!({ provider: 'example', scope: 'key', keyId: 'sample-key-id', enabled: false }),
    ).resolves.toBeUndefined();
  });

  it.each([
    ['managed', 'MODEL_CONFIGURATION_CONFLICT'],
    ['last-key', 'MODEL_CONFIGURATION_CONFLICT'],
    ['unsupported', 'UNSUPPORTED_CAPABILITY'],
    ['missing', 'TARGET_NOT_FOUND'],
    ['unknown-outcome', 'SUBMIT_OUTCOME_UNKNOWN'],
  ] as const)('maps Contract Mock setEnabled error case %s to %s', async (caseName, expectedCode) => {
    const api = await mockApi({ 'user.provider.setEnabled': caseName });
    const providerScoped = caseName === 'managed' || caseName === 'unsupported';
    const error = await api.setEnabled!({
      provider: 'example',
      scope: providerScoped ? 'provider' : 'key',
      ...(providerScoped ? {} : { keyId: 'sample-key-id' }),
      enabled: false,
    }).catch((err: unknown) => err);
    expect(error).toBeInstanceOf(ProviderRequestError);
    expect(error).toMatchObject({
      code: expectedCode,
      action: 'set-enabled',
      method: 'user.provider.setEnabled',
    });
  });
});

describe('catalog and setEnabled method gating and validation', () => {
  it('keeps the user.provider.list admission guard and gates catalog/setEnabled independently', () => {
    const { client, provider } = stubClient();
    expect(createProviderAccountsApi({ client, methodAccess: refusing('user.provider.list') })).toBeUndefined();

    const noCatalog = createProviderAccountsApi({ client, methodAccess: refusing('user.provider.catalog') })!;
    expect(noCatalog.catalog).toBeUndefined();
    expect(noCatalog.setEnabled).toBeTypeOf('function');

    const noSwitch = createProviderAccountsApi({ client, methodAccess: refusing('user.provider.setEnabled') })!;
    expect(noSwitch.catalog).toBeTypeOf('function');
    expect(noSwitch.setEnabled).toBeUndefined();

    const legacyClient = {
      user: { provider: { list: provider.list, login: provider.login, logout: provider.logout } },
    } as unknown as Pick<GeneratedClient, 'user'>;
    const legacy = createProviderAccountsApi({ client: legacyClient })!;
    expect(legacy.catalog).toBeUndefined();
    expect(legacy.setEnabled).toBeUndefined();
  });

  it('forwards AbortSignal to catalog and rejects non-closed or malformed catalog payloads', async () => {
    const { client, provider } = stubClient();
    const api = createProviderAccountsApi({ client })!;
    const ac = new AbortController();
    await api.catalog!(ac.signal);
    expect(provider.catalog).toHaveBeenCalledWith({ includeDirectory: true, connectOnly: true }, { signal: ac.signal });

    const invalidPayloads: unknown[] = [
      null,
      { choices: [] },
      { ...DECLARED_CATALOG, extra: true },
      { ...DECLARED_CATALOG, directory: { providers: [], presets: [], raw: 'x' } },
      { ...DECLARED_CATALOG, directory: { providers: [{ provider: 'x', name: 'X', subscription: false, models: [{}] }], presets: [] } },
      { ...DECLARED_CATALOG, choices: [{ ...DECLARED_CATALOG.choices[0], kind: 'oauth' }] },
      { ...DECLARED_CATALOG, choices: [{ ...DECLARED_CATALOG.choices[0], provider: 'bad name' }] },
      { ...DECLARED_CATALOG, choices: [{ ...DECLARED_CATALOG.choices[0], endpoint: 'https://x.invalid' }] },
      {
        ...DECLARED_CATALOG,
        capabilities: [{ ...DECLARED_CATALOG.capabilities[0], keys: [{ keyId: '', canRemove: true, canSetEnabled: true }] }],
      },
      {
        ...DECLARED_CATALOG,
        capabilities: [{ ...DECLARED_CATALOG.capabilities[0], accounts: [{ accountId: 'a1', canRemove: true, canSetEnabled: false, raw: 'x' }] }],
      },
    ];
    for (const payload of invalidPayloads) {
      provider.catalog.mockResolvedValueOnce(payload as never);
      await expect(api.catalog!()).rejects.toMatchObject({
        code: 'RESULT_INVALID',
        action: 'catalog',
        dispatch: 'dispatched',
        method: 'user.provider.catalog',
      });
    }
  });

  it('refuses account scope and invalid setEnabled shapes before dispatching', async () => {
    const { client, provider } = stubClient();
    const api = createProviderAccountsApi({ client })!;

    await expect(
      api.setEnabled!({ provider: 'example', scope: 'account', accountId: 'a1', enabled: false } as never),
    ).rejects.toMatchObject({ code: 'UNSUPPORTED_CAPABILITY', action: 'set-enabled', dispatch: 'not-dispatched' });

    await expect(
      api.setEnabled!({ provider: 'example', scope: 'provider', keyId: 'k1', enabled: false }),
    ).rejects.toMatchObject({ code: 'INVALID_ARGUMENT', action: 'set-enabled', dispatch: 'not-dispatched' });

    await expect(
      api.setEnabled!({ provider: 'example', scope: 'key', enabled: false }),
    ).rejects.toMatchObject({ code: 'INVALID_ARGUMENT', action: 'set-enabled', dispatch: 'not-dispatched' });

    expect(provider.setEnabled).not.toHaveBeenCalled();
  });

  it('sends exact wire payloads and rejects mismatched target echo as unknown RESULT_INVALID', async () => {
    const { client, provider } = stubClient();
    const api = createProviderAccountsApi({ client })!;

    await api.setEnabled!({ provider: 'example', scope: 'provider', enabled: true });
    await api.setEnabled!({ provider: 'example', scope: 'key', keyId: 'k1', enabled: false });
    expect(provider.setEnabled.mock.calls).toEqual([
      [{ provider: 'example', scope: 'provider', enabled: true }],
      [{ provider: 'example', scope: 'key', keyId: 'k1', enabled: false }],
    ]);

    const badEchoes: unknown[] = [
      { provider: 'other', scope: 'provider', enabled: false },
      { provider: 'example', scope: 'key', keyId: 'k1', enabled: false },
      { provider: 'example', scope: 'provider', enabled: true },
      { provider: 'example', scope: 'provider', keyId: 'k1', enabled: false },
      { provider: 'example', scope: 'provider', enabled: false, extra: 1 },
    ];
    for (const echo of badEchoes) {
      provider.setEnabled.mockResolvedValueOnce(echo as never);
      await expect(
        api.setEnabled!({ provider: 'example', scope: 'provider', enabled: false }),
      ).rejects.toMatchObject({ code: 'RESULT_INVALID', action: 'set-enabled', dispatch: 'unknown' });
    }

    provider.setEnabled.mockResolvedValueOnce({ provider: 'example', scope: 'key', keyId: 'k2', enabled: false } as never);
    await expect(
      api.setEnabled!({ provider: 'example', scope: 'key', keyId: 'k1', enabled: false }),
    ).rejects.toMatchObject({ code: 'RESULT_INVALID', action: 'set-enabled', dispatch: 'unknown' });

    provider.setEnabled.mockRejectedValueOnce(new DomainError('MODEL_CONFIGURATION_CONFLICT', 'managed', null, diagnostics));
    await expect(
      api.setEnabled!({ provider: 'example', scope: 'provider', enabled: false }),
    ).rejects.toMatchObject({ code: 'MODEL_CONFIGURATION_CONFLICT', action: 'set-enabled', dispatch: 'dispatched' });
  });
});

describe('switch failure copy', () => {
  it('keeps conflict, missing target, unknown outcome and invalid argument distinct for set-enabled', () => {
    expect(failureCopy({ code: 'SUBMIT_OUTCOME_UNKNOWN', action: 'set-enabled', dispatch: 'dispatched' }).kind).toBe('unknown');
    expect(failureCopy({ code: 'DAEMON_ERROR', action: 'set-enabled', dispatch: 'dispatched' }).kind).toBe('unknown');
    expect(failureCopy({ code: 'RESULT_INVALID', action: 'set-enabled', dispatch: 'unknown' }).kind).toBe('unknown');

    const conflict = failureCopy({ code: 'MODEL_CONFIGURATION_CONFLICT', action: 'set-enabled', dispatch: 'dispatched' });
    expect(conflict.kind).toBe('refresh');
    expect(conflict.text).toContain('不允许');
    expect(conflict.text).not.toContain('托管');

    expect(failureCopy({ code: 'TARGET_NOT_FOUND', action: 'set-enabled', dispatch: 'dispatched' }).kind).toBe('refresh');

    const invalid = failureCopy({ code: 'INVALID_ARGUMENT', action: 'set-enabled', dispatch: 'dispatched' });
    expect(invalid.kind).toBe('inline');
    expect(invalid.text).not.toContain('Key（不含空格');
  });
});

it('F16.05 #3456 sends the preview version to the exact key and reads newly unavailable models', async () => {
  const { client, provider } = stubClient();
  const impact = contractExamples('user.provider.impact').find(item => item.kind === 'success')!.result as unknown as
    import('../../../src/client/generated/types').UserProviderImpactResult;
  const target = { provider: 'example', scope: 'key' as const, keyId: 'first' };
  const version = impact.impactVersion;
  Object.assign(provider, { impact: vi.fn(async () => ({ ...impact, ...target, action: 'logout' })) });
  const api = createProviderAccountsApi({ client })!;
  expect(await api.impact!({ ...target, action: 'logout' })).toMatchObject({ ...target, impactVersion: version });
  provider.logout.mockResolvedValueOnce({ provider: 'example', state: 'removed', keyId: 'first', unavailable: [] } as never);
  await api.removeCredential!('example', { kind: 'key', id: 'first' }, version);
  expect(provider.logout).toHaveBeenCalledWith({ provider: 'example', keyId: 'first', impactVersion: version });
  provider.setEnabled.mockResolvedValueOnce({ ...target, enabled: false, impactAfter: 'unknown' });
  expect(await api.setEnabled!({ ...target, enabled: false, impactVersion: version })).toMatchObject({ impactAfter: 'unknown' });
});
