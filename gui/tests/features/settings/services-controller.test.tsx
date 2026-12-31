import { act, render, renderHook, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ServiceGrantsResult } from '../../../src/client/generated/types';
import { connectContractMock, contractExamples } from '../../../src/dev/contract-mock/index.ts';
import { useServicesController } from '../../../src/features/settings/impl/services/controller';
import { ServiceRows } from '../../../src/features/settings/impl/services/ServiceRows';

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
    const connected = grantPage();
    connected.received[0].connected = true;
    grants.mockImplementation(async () => connect.mock.calls.length ? connected : grantPage());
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
    const revoke = vi.spyOn(client.service, 'revoke');
    vi.spyOn(client.service, 'grants').mockImplementation(async params =>
      revoke.mock.calls.length ? empty.connection.client.service.grants(params) : grantPage());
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

type Received = ServiceGrantsResult['received'][number];

function grantPage() {
  return structuredClone(contractExamples('service.grants').find(row => row.kind === 'success')!.result as unknown as ServiceGrantsResult);
}

const changedOrigin: [string, (row: Received) => void][] = [
  ['organization', row => { row.org = 'other'; }],
  ['grantor', row => { row.grantor += '-other'; }],
  ['grant ID', row => { row.grantId += 'b'; }],
  ['grant device', row => { row.service!.deviceId += '-other'; }],
  ['port', row => { row.service!.port += 1; }],
  ['service kind', row => { delete row.service!.kind; }],
  ['protocol', row => { row.service!.protocol = 'tcp'; }],
  ['recipient', row => { row.recipient = '@members'; }],
  ['recipient device', row => {
    if (row.recipient && row.recipient !== '@members') row.recipient.deviceId += '-other';
  }],
  ['renewal', row => { row.updatedAtMs = Date.now(); }],
  ['deadline', row => { row.expiresAtMs = Date.now() + 86_400_000; }],
  ['revocation', row => { row.revokedAtMs = Date.now(); }],
];

describe('shared service grant boundaries', () => {
  it.each(changedOrigin)('rejects an alias with a different %s before connect or guide', async (_, change) => {
    for (const action of ['onConnect', 'onGuide'] as const) {
      const { result, client, unmount } = await setup();
      const replacement = grantPage();
      change(replacement.received[0]);
      const name = result.current.model!.received![0].serviceName!;
      vi.spyOn(client.service, 'grants').mockResolvedValue(replacement);
      const connect = vi.spyOn(client.service, 'connect');
      const guide = vi.spyOn(client.service, 'guide');
      await act(async () => { result.current.actions![action]!(name); });
      await waitFor(() => expect(result.current.model?.busy).toBe(false));
      expect(connect).not.toHaveBeenCalled();
      expect(guide).not.toHaveBeenCalled();
      expect(result.current.model?.notice).toBeUndefined();
      unmount();
    }
  });

  it.each(['missing', 'ambiguous', 'limited'] as const)('does not trust a listener when its source is %s', async (state) => {
    const { result, client } = await setup();
    const page = grantPage();
    const name = page.received[0].serviceName!;
    if (state === 'missing') page.received = [];
    if (state === 'ambiguous') page.received.push({ ...page.received[0], grantor: 'other' });
    if (state === 'limited') page.unreadableOrgs.push(org);
    vi.spyOn(client.service, 'grants').mockResolvedValue(page);
    const guide = vi.spyOn(client.service, 'guide');
    const connect = vi.spyOn(client.service, 'connect');
    await act(async () => { result.current.actions!.onRefresh!(); });
    await waitFor(() => expect(result.current.model?.loading).toBe(false));
    expect(result.current.model?.mappings?.[0].name).toBe(name);
    await act(async () => { result.current.actions?.onGuide?.(name); });
    await act(async () => { result.current.actions?.onConnect?.(name); });
    expect(guide).not.toHaveBeenCalled();
    expect(connect).not.toHaveBeenCalled();
    expect(result.current.actions?.onDisconnect).toBeTypeOf('function');
  });

  it.each(['connect', 'guide'] as const)('does not confirm %s against a replacement in flight', async (method) => {
    const { result, client } = await setup();
    const name = result.current.model!.received![0].serviceName!;
    const other = grantPage();
    other.received[0].connected = true;
    other.received[0].grantId += 'b';
    const action = method === 'connect' ? result.current.actions!.onConnect! : result.current.actions!.onGuide!;
    const call = vi.spyOn(client.service, method);
    vi.spyOn(client.service, 'grants').mockImplementation(async () => call.mock.calls.length ? other : grantPage());
    act(() => action(name));
    await waitFor(() => expect(call).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(result.current.model?.busy).toBe(false));
    expect(result.current.model?.notice).toBeUndefined();
    expect(result.current.model?.error).toBeTruthy();
    expect(call).toHaveBeenCalledTimes(1);
  });

  it('invalidates a revoke closure after failed confirmation and a successful reread', async () => {
    const { result, client } = await setup();
    const row = result.current.model!.granted![0];
    const changed = grantPage();
    changed.granted[0].updatedAtMs = Date.now();
    const grants = vi.spyOn(client.service, 'grants');
    grants.mockResolvedValueOnce(grantPage()).mockResolvedValueOnce(changed).mockResolvedValue(grantPage());
    const oldSubmit = await result.current.actions!.onReviewRevoke!(org, row.grantId);
    expect(oldSubmit).toBeTypeOf('function');
    const failed = await result.current.actions!.onReviewRevoke!(org, row.grantId);
    expect(failed).toBeUndefined();
    await waitFor(() => expect(result.current.model?.error).toContain('无法核实原授权'));
    await act(async () => { result.current.actions!.onRefresh!(); });
    await waitFor(() => expect(result.current.model?.loading).toBe(false));
    const revoke = vi.spyOn(client.service, 'revoke');
    expect(await oldSubmit!()).toBe(false);
    expect(revoke).not.toHaveBeenCalled();
    expect(await result.current.actions!.onReviewRevoke!(org, row.grantId)).toBeTypeOf('function');
  });

  it('does not report connection success from an unbound same-name listening port', async () => {
    const { result, client } = await setup();
    const connect = vi.spyOn(client.service, 'connect');
    act(() => result.current.actions!.onConnect!(result.current.model!.received![0].serviceName!));
    await waitFor(() => expect(connect).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(result.current.model?.busy).toBe(false));
    expect(result.current.model?.notice).toBeUndefined();
    expect(result.current.model?.error).toBeTruthy();
  });

  it('does not revoke a renewal on behalf of an older confirmation', async () => {
    const { result, client } = await setup();
    const renewed = grantPage();
    renewed.granted[0].updatedAtMs = Date.now();
    renewed.granted[0].expiresAtMs = Date.now() + 86_400_000;
    vi.spyOn(client.service, 'grants').mockResolvedValue(renewed);
    const revoke = vi.spyOn(client.service, 'revoke');
    await act(async () => {
      expect(await result.current.actions!.onRevoke!(org, renewed.granted[0].grantId)).toBe(false);
    });
    expect(revoke).not.toHaveBeenCalled();
    expect(result.current.model?.notice).toBeUndefined();
  });

  it('rechecks a grant after the confirmation opens before revoking it', async () => {
    const { result, client } = await setup();
    const row = result.current.model!.granted![0];
    const renewed = grantPage();
    renewed.granted[0].updatedAtMs = Date.now();
    renewed.granted[0].expiresAtMs = Date.now() + 86_400_000;
    const grants = vi.spyOn(client.service, 'grants');
    grants.mockResolvedValueOnce(grantPage()).mockResolvedValue(renewed);
    const revoke = vi.spyOn(client.service, 'revoke');
    const submit = await result.current.actions!.onReviewRevoke!(org, row.grantId);
    expect(submit).toBeTypeOf('function');
    expect(await submit!()).toBe(false);
    expect(revoke).not.toHaveBeenCalled();
  });

  it('keeps the guide action for a local mapping without a received grant', async () => {
    const { result, client } = await setup();
    const name = 'manual-local';
    const listing = await client.service.list({});
    vi.spyOn(client.service, 'list').mockResolvedValue({
      ...listing, services: [{ ...listing.services[0], name }],
    });
    await act(async () => { result.current.actions!.onRefresh!(); });
    await waitFor(() => expect(result.current.model?.mappings?.[0]?.name).toBe(name));
    const guide = vi.spyOn(client.service, 'guide').mockResolvedValue({
      entry: { name, localPort: 1234 },
    } as never);
    await act(async () => { result.current.actions!.onGuide!(name); });
    await waitFor(() => expect(result.current.model?.busy).toBe(false));
    expect(guide).toHaveBeenCalledWith({ name }, expect.anything());
  });

  it('does not make a known received mapping clickable when grants are unavailable', () => {
    const guide = vi.fn();
    render(<ServiceRows received model={{
      mappings: [
        { name: 'received-local', state: 'listening', localPort: 1234, errorCode: null },
        { name: 'manual-local', state: 'listening', localPort: 1235, errorCode: null },
      ],
      receivedNames: new Set(['received-local']),
    }} actions={{ onGuide: guide }} />);
    const received = screen.getByText('received-local').closest('.services-row') as HTMLElement;
    const manual = screen.getByText('manual-local').closest('.services-row') as HTMLElement;
    expect(within(received).getByRole('button', { name: /使用说明/ })).toBeDisabled();
    expect(within(manual).getByRole('button', { name: /使用说明/ })).toBeEnabled();
  });

  it('explains why a manual mapping is unavailable when grants are incomplete', () => {
    const guide = vi.fn();
    render(<ServiceRows received model={{
      grantsUnavailable: true,
      mappings: [{ name: 'manual-local', state: 'listening', localPort: 1235, errorCode: null }],
      receivedNames: new Set(),
    }} actions={{ onGuide: guide }} />);
    const row = screen.getByText('manual-local').closest('.services-row') as HTMLElement;
    expect(within(row).getByRole('button', { name: /使用说明/ })).toBeDisabled();
    expect(within(row).getByRole('note')).toHaveTextContent('授权列表未完整核实');
    expect(guide).not.toHaveBeenCalled();
  });

  it('keeps an unavailable received mapping identified after a failed grant reread', async () => {
    const { result, client } = await setup();
    const name = result.current.model!.received![0].serviceName!;
    const grant = result.current.model!.granted![0];
    vi.spyOn(client.service, 'grants').mockRejectedValue(new Error('authorization unavailable'));
    await act(async () => {
      expect(await result.current.actions!.onReviewRevoke!(org, grant.grantId)).toBeUndefined();
    });
    await act(async () => { result.current.actions!.onRefresh!(); });
    await waitFor(() => expect(result.current.model?.loading).toBe(false));
    expect(result.current.model?.received?.[0].serviceName).toBe(name);
    expect(result.current.model?.grantsUnavailable).toBe(true);
    expect(result.current.model?.receivedNames).toEqual(new Set([name]));
    const guide = vi.fn();
    render(<ServiceRows received model={{ mappings: [{ name, state: 'listening', localPort: 1234, errorCode: null }],
      receivedNames: result.current.model?.receivedNames }} actions={{ onGuide: guide }} />);
    const row = screen.getByText(name).closest('.services-row') as HTMLElement;
    expect(within(row).getByRole('button', { name: /使用说明/ })).toBeDisabled();
    expect(guide).not.toHaveBeenCalled();
  });

  it.each(['unreadable organization', 'limited grantor'] as const)('disables received actions for an incomplete grant list (%s)', async kind => {
    const { result, client } = await setup();
    const page = grantPage();
    if (kind === 'unreadable organization') page.unreadableOrgs.push(org);
    else page.limitedGrantors.push({ grantor: page.received[0]!.grantor, org, reason: 'grantors' });
    vi.spyOn(client.service, 'grants').mockResolvedValue(page);
    await act(async () => { result.current.actions!.onRefresh!(); });
    await waitFor(() => expect(result.current.model?.loading).toBe(false));
    expect(result.current.model?.grantsUnavailable).toBe(true);
    render(<ServiceRows received model={result.current.model} actions={{ onConnect: vi.fn(), onGuide: vi.fn(), onDisconnect: vi.fn() }} />);
    const view = screen.getAllByRole('button', { name: /连接|断开/ })[0]!.closest('.services-row') as HTMLElement;
    expect(within(view).getByRole('button', { name: /连接|断开/ })).toBeDisabled();
    expect(within(view).getByRole('button', { name: /使用说明/ })).toBeDisabled();
    expect(within(view).getByRole('note')).toHaveTextContent('授权列表未完整核实');
  });

  it.each([
    ['missing service name', { serviceName: null }],
    ['duplicate service name', { serviceName: 'shared-local' }],
  ] as const)('disables received actions when the %s is not uniquely verified', async (_, change) => {
    const { result } = await setup();
    const received = result.current.model!.received!;
    const row = { ...received[0], ...change,
      actionReason: change.serviceName === null ? '服务名称未确认，不能连接或查看说明。' : '同名服务无法区分，不能连接或查看说明。' };
    const duplicate = change.serviceName === 'shared-local' ? { ...row, grantId: row.grantId + '-2' } : null;
    const model = { ...result.current.model!, received: duplicate ? [row, duplicate] : [row] };
    render(<ServiceRows received model={model} actions={{ onConnect: vi.fn(), onGuide: vi.fn(), onDisconnect: vi.fn() }} />);
    const view = screen.getAllByRole('button', { name: /连接|断开/ })[0]!.closest('.services-row') as HTMLElement;
    expect(within(view).getByRole('button', { name: /连接|断开/ })).toBeDisabled();
    expect(within(view).getByRole('button', { name: /使用说明/ })).toBeDisabled();
    expect(within(view).getByRole('note')).toHaveTextContent(/未确认|同名/);
  });
});

describe('shared service cutoff during a request', () => {
  afterEach(() => vi.restoreAllMocks());

  it.each(['connect', 'guide'] as const)('never reports %s when the original grant expires in flight', async method => {
    const { result, client } = await setup();
    const deadline = Date.now() + 60_000;
    const page = grantPage();
    const name = page.received[0].serviceName!;
    page.received[0].expiresAtMs = deadline;
    const clock = vi.spyOn(Date, 'now').mockReturnValue(deadline - 1);
    const call = vi.spyOn(client.service, method);
    vi.spyOn(client.service, 'grants').mockImplementation(async () => {
      if (call.mock.calls.length) clock.mockReturnValue(deadline);
      return page;
    });
    act(() => result.current.actions!.onRefresh!());
    await waitFor(() => expect(result.current.model?.received?.[0].expiresAtMs).toBe(deadline));
    const action = method === 'connect' ? result.current.actions!.onConnect! : result.current.actions!.onGuide!;
    act(() => action(name));
    await waitFor(() => expect(call).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(result.current.model?.busy).toBe(false));
    expect(result.current.model?.received?.[0].effective).toBe(false);
    expect(result.current.model?.notice).toBeUndefined();
    expect(result.current.model?.error).toBeTruthy();
    expect(call).toHaveBeenCalledTimes(1);
  });

  it('does not expose a gateway when discovery reaches the requested deadline', async () => {
    const { result, client } = await setup();
    const deadline = Date.now() + 60_000;
    const clock = vi.spyOn(Date, 'now').mockReturnValue(deadline - 1);
    const discover = client.network.modelGateway;
    vi.spyOn(client.network, 'modelGateway').mockImplementationOnce(async (...args) => {
      const gateway = await discover(...args);
      clock.mockReturnValue(deadline);
      return { ...gateway, exposurePort: null };
    });
    const expose = vi.spyOn(client.network, 'expose');
    const grant = vi.spyOn(client.service, 'grant');
    await act(async () => {
      expect(await result.current.actions!.onShareGateway!({ ...selection, expiresAtMs: deadline })).toBe(false);
    });
    expect(expose).not.toHaveBeenCalled();
    expect(grant).not.toHaveBeenCalled();
  });

  it('does not send an expired grant after exposure reads', async () => {
    const { result, client } = await setup();
    const deadline = Date.now() + 60_000;
    const clock = vi.spyOn(Date, 'now').mockReturnValue(deadline - 1);
    const exposures = client.network.exposures;
    vi.spyOn(client.network, 'exposures').mockImplementationOnce(async (...args) => {
      const rows = await exposures(...args);
      clock.mockReturnValue(deadline);
      return rows;
    });
    const grant = vi.spyOn(client.service, 'grant');
    await act(async () => {
      expect(await result.current.actions!.onShareGateway!({ ...selection, expiresAtMs: deadline })).toBe(false);
    });
    expect(grant).not.toHaveBeenCalled();
    expect(result.current.model?.notice).toBeUndefined();
  });
});
