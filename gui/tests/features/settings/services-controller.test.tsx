import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { connectContractMock, contractExamples } from '../../../src/dev/contract-mock/index.ts';
import { useServicesController } from '../../../src/features/settings/impl/services/controller';

const { org, device } = contractExamples('service.grant').find(row => row.kind === 'success')!.params as {
  org: string;
  device: string;
};
const selection = { org, device, expiresAtMs: null };

async function setup(cases: Record<string, string> = {}) {
  const { connection } = await connectContractMock({ scenario: 'success', cases });
  const hook = renderHook(({ input, current }) => useServicesController(input, current), {
    initialProps: { input: connection, current: org },
  });
  await waitFor(() => expect(hook.result.current.model?.loading).toBe(false));
  return { ...hook, connection, client: connection.client };
}

describe('service controller with Contract Mock', () => {
  it('projects only display fields and clears stale actions when the caller changes', async () => {
    const { result, rerender, connection, client } = await setup();
    const grant = vi.spyOn(client.service, 'grant');
    const previous = result.current.actions!.onShareGateway!;
    expect(result.current.model?.gateway?.ready).toBe(true);
    expect(result.current.model?.granted?.length).toBeGreaterThan(0);
    expect(result.current.model?.received?.[0].serviceName).toBeTruthy();
    expect(JSON.stringify(result.current.model)).not.toMatch(/credential|entryId|device-a|keyStored|target|safeGuide/i);
    const other = await connectContractMock({ scenario: 'success', cases: { 'service.grants': 'empty' } });
    rerender({ input: other.connection, current: org });
    expect(result.current.model?.granted).toBeUndefined();
    await waitFor(() => expect(result.current.model?.granted).toEqual([]));
    expect(await previous(selection)).toBe(false);
    expect(grant).not.toHaveBeenCalled();
    rerender({ input: connection, current: 'different' });
    await waitFor(() => expect(result.current.model?.loading).toBe(false));
    expect(result.current.model?.received ?? []).toEqual([]);
  });

  it('withholds controls without explicit catalog admission', async () => {
    const { connection } = await connectContractMock({ scenario: 'success' });
    const read = vi.spyOn(connection.client.service, 'grants');
    const hook = renderHook(() => useServicesController({ client: connection.client }, org));
    expect(hook.result.current.actions?.onShareGateway).toBeUndefined();
    expect(read).not.toHaveBeenCalled();
    const access = (method: string) => ({ available: method !== 'service.grant' });
    const limited = renderHook(() => useServicesController({ client: connection.client, methodAccess: access }, org));
    await waitFor(() => expect(limited.result.current.model?.loading).toBe(false));
    expect(limited.result.current.actions?.onSharePort).toBeUndefined();
    expect(limited.result.current.actions?.onShareGateway).toBeUndefined();
  });

  it('requires the exact scope and expiry on readback and never resubmits', async () => {
    const { result, client } = await setup();
    const grant = vi.spyOn(client.service, 'grant');
    const expose = vi.spyOn(client.network, 'expose');
    const expiresAtMs = Date.now() + 86400000;
    await act(async () => {
      const share = result.current.actions!.onShareGateway!;
      const pending = share({ org, device: '@members', expiresAtMs });
      expect(await share(selection)).toBe(false);
      expect(await pending).toBe(false);
    });
    expect(grant).toHaveBeenCalledTimes(1);
    expect(grant.mock.calls[0][0]).toEqual({
      org, device: '@members', expiresAtMs, port: result.current.model?.gateway?.exposurePort,
      name: 'magpie', protocol: 'http',
    });
    expect(expose).not.toHaveBeenCalled();
    expect(result.current.model?.error).toBeTruthy();
    expect(result.current.model?.notice).toBeUndefined();
  });

  it('does not confirm a revoke or disconnect while its row persists', async () => {
    const { result } = await setup();
    const row = result.current.model!.granted![0];
    await act(async () => {
      expect(await result.current.actions!.onRevoke!(org, row.grantId)).toBe(false);
    });
    expect(result.current.model?.error).toBeTruthy();
    const name = result.current.model!.mappings![0].name;
    await act(async () => {
      expect(await result.current.actions!.onDisconnect!(name)).toBe(false);
    });
    expect(result.current.model?.notice).toBeUndefined();
  });
});

describe('service operation confirmation', () => {
  it('confirms a permanent device grant against the same grant document and does not expose twice', async () => {
    const { result, client } = await setup();
    const expose = vi.spyOn(client.network, 'expose');
    const grants = vi.spyOn(client.service, 'grants');
    const grant = vi.spyOn(client.service, 'grant');
    await act(async () => {
      expect(await result.current.actions!.onShareGateway!(selection)).toBe(true);
    });
    expect(result.current.model?.notice).toContain('已共享');
    expect(grants.mock.invocationCallOrder[0]).toBeGreaterThan(grant.mock.invocationCallOrder[0]);
    expect(expose).not.toHaveBeenCalled();
    await act(async () => {
      expect(await result.current.actions!.onSharePort!(1, selection)).toBe(false);
      expect(await result.current.actions!.onShareGateway!({ ...selection, org: 'other' })).toBe(false);
    });
    expect(grant).toHaveBeenCalledTimes(1);
  });

  it('uses only a received alias, reads the registry before grants and confirms the guide and listener', async () => {
    const { result, client } = await setup();
    const connect = vi.spyOn(client.service, 'connect');
    const list = vi.spyOn(client.service, 'list');
    const grants = vi.spyOn(client.service, 'grants');
    const name = result.current.model!.received![0].serviceName!;
    act(() => result.current.actions!.onConnect!('not-received'));
    expect(connect).not.toHaveBeenCalled();
    act(() => result.current.actions!.onConnect!(name));
    await waitFor(() => expect(result.current.model?.notice).toContain('监听'));
    expect(connect).toHaveBeenCalledTimes(1);
    expect(list.mock.invocationCallOrder[0]).toBeLessThan(grants.mock.invocationCallOrder.at(-1)!);
    act(() => result.current.actions!.onGuide!(name));
    await waitFor(() => expect(result.current.model?.notice).toContain('本地端口'));
    expect(result.current.model?.notice).not.toContain('监听');
  });

  it('confirms removal only after a complete empty read', async () => {
    const { result, client } = await setup();
    const empty = await connectContractMock({ scenario: 'success', cases: { 'service.grants': 'empty', 'service.list': 'empty' } });
    const { grantId } = result.current.model!.granted![0];
    vi.spyOn(client.service, 'grants').mockImplementation(empty.connection.client.service.grants);
    await act(async () => {
      expect(await result.current.actions!.onRevoke!(org, grantId)).toBe(true);
    });
    const name = result.current.model!.mappings![0].name;
    vi.spyOn(client.service, 'list').mockImplementation(empty.connection.client.service.list);
    await act(async () => {
      expect(await result.current.actions!.onDisconnect!(name)).toBe(true);
    });
    expect(result.current.model?.mappings).toEqual([]);
  });

  it('keeps a failed reread partial, retaining the previous view without claiming a write', async () => {
    const { result, client } = await setup();
    const previous = result.current.model!.granted;
    const refused = await connectContractMock({ scenario: 'success', cases: { 'service.grants': 'domain-error' } });
    vi.spyOn(client.service, 'grants').mockImplementation(refused.connection.client.service.grants);
    await act(async () => {
      expect(await result.current.actions!.onShareGateway!(selection)).toBe(false);
    });
    expect(result.current.model?.partial).toBe(true);
    expect(result.current.model?.granted).toEqual(previous);
    expect(result.current.actions?.onRevoke).toBeUndefined();
    expect(result.current.model?.notice).toBeUndefined();
  });

  it('aborts an in-flight discovery on org change and cannot continue to a write', async () => {
    const { result, client, connection, rerender } = await setup();
    const original = client.network.modelGateway;
    let release!: () => void;
    const barrier = new Promise<void>(resolve => { release = resolve; });
    const discover = vi.spyOn(client.network, 'modelGateway').mockImplementationOnce(async (...args) => {
      const value = await original(...args);
      await barrier;
      return value;
    });
    const grant = vi.spyOn(client.service, 'grant');
    let pending!: Promise<boolean>;
    act(() => { pending = result.current.actions!.onShareGateway!(selection); });
    rerender({ input: connection, current: 'different' });
    expect(discover.mock.calls[0][1]!.signal?.aborted).toBe(true);
    release();
    expect(await pending).toBe(false);
    expect(grant).not.toHaveBeenCalled();
    await waitFor(() => expect(result.current.model?.loading).toBe(false));
  });

  it('does not retry or display an untrusted error when a write outcome is lost', async () => {
    const { result, client } = await setup();
    const grant = vi.spyOn(client.service, 'grant').mockRejectedValueOnce(new Error('private detail'));
    await act(async () => {
      expect(await result.current.actions!.onShareGateway!(selection)).toBe(false);
    });
    expect(grant).toHaveBeenCalledTimes(1);
    expect(result.current.model?.error).toContain('未知');
    expect(JSON.stringify(result.current.model)).not.toContain('private detail');
  });
});

it('omits credential and note on renewal and checks the returned generation', async () => {
  const { result, client } = await setup({ 'service.grant': 'renew' });
  const grant = vi.spyOn(client.service, 'grant');
  await act(async () => {
    expect(await result.current.actions!.onShareGateway!(selection)).toBe(false);
  });
  expect(grant).toHaveBeenCalledTimes(1);
  expect(grant.mock.calls[0][0]).not.toHaveProperty('credential');
  expect(grant.mock.calls[0][0]).not.toHaveProperty('note');
  expect(result.current.model?.notice).toBeUndefined();
  expect(result.current.model?.error).toContain('未能确认');
});

it('uses the organization shown by the share dialog before any shell selection', async () => {
  const { OrgDomainProvider, createOrgLiveSource } = await import('../../../src/features/org');
  const { connection } = await connectContractMock({
    scenario: 'success', cases: { 'org.list': 'work-org-owner' },
  });
  const source = createOrgLiveSource(connection.client, connection.methodAccess);
  const expected = (await connection.client.org.list({})).orgs[0].org;
  const reads = vi.spyOn(connection.client.service, 'grants');
  const { result } = renderHook(() => useServicesController(connection, null), {
    wrapper: ({ children }) => <OrgDomainProvider source={source}>{children}</OrgDomainProvider>,
  });
  await waitFor(() => expect(result.current.actions?.onShareGateway).toBeTypeOf('function'));
  expect(reads.mock.calls.at(-1)?.[0]).toEqual({ org: expected });
});
