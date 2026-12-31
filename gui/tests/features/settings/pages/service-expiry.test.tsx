import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { connectContractMock, contractExamples } from '../../../../src/dev/contract-mock';
import { ServicesView, useServicesController, type ServiceActions } from '../../../../src/features/settings';

const { org } = contractExamples('service.grant').find(row => row.kind === 'success')!.params as { org: string };

async function openServices(duration: number, connected = false) {
  const { connection } = await connectContractMock({ scenario: 'success' });
  const { service } = connection.client;
  const page = await service.grants({ org });
  vi.useFakeTimers({ toFake: ['Date', 'setTimeout', 'clearTimeout'] });
  const deadline = Date.now() + duration;
  const original = page.received[0];
  const name = original.serviceName!;
  page.received = [
    { ...original, connected, expiresAtMs: deadline },
    { ...original, serviceName: 'other', grantId: original.grantId + 'b', expiresAtMs: null },
  ];
  page.granted[0].expiresAtMs = deadline;
  const reads = vi.spyOn(service, 'grants').mockResolvedValue(page);
  const guide = vi.spyOn(service, 'guide');
  const connect = vi.spyOn(service, 'connect');
  const revoke = vi.spyOn(service, 'revoke');
  let actions!: ServiceActions;
  function Page() {
    const controller = useServicesController(connection, org);
    actions = controller.actions!;
    return <ServicesView currentOrgId={org} {...controller} />;
  }
  await act(async () => { render(<Page />); });
  expect(screen.getByRole('button', { name: '撤销' })).toBeEnabled();
  const incoming = () => fireEvent.click(screen.getByRole('tab', { name: '共享给我' }));
  return { actions, name, deadline, reads, page, guide, connect, revoke, incoming, grantId: original.grantId };
}

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('an open service window at the grant deadline', () => {
  it.each([1500, 30 * 86_400_000])('removes just the expired controls after %i ms, without network polling', async duration => {
    const { incoming, reads } = await openServices(duration);
    incoming();
    expect(screen.getAllByRole('button', { name: '连接' })).toHaveLength(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(duration - 1); });
    expect(screen.getAllByRole('button', { name: '连接' })).toHaveLength(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(screen.getByText(/已失效/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '连接' })).toBeEnabled();
    expect(screen.getByRole('button', { name: '使用说明' })).toBeEnabled();
    expect(screen.getByText('other')).toBeTruthy();
    expect(reads).toHaveBeenCalledTimes(1);
  });

  it('drops a previously confirmed guide on expiry and retains manual disconnect', async () => {
    const { incoming, name, guide } = await openServices(3000, true);
    incoming();
    const original = within(screen.getByText(name).closest('.services-row')! as HTMLElement);
    await act(async () => { fireEvent.click(original.getByRole('button', { name: '使用说明' })); });
    expect(guide).toHaveBeenCalledTimes(1);
    expect(screen.getByText(/使用分配的本地端口/)).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
    expect(screen.queryByText(/使用分配的本地端口/)).toBeNull();
    expect(original.queryByRole('button', { name: '使用说明' })).toBeNull();
    expect(original.getByRole('button', { name: '断开' })).toBeEnabled();
    expect(guide).toHaveBeenCalledTimes(1);
  });

  it.each(['guide', 'connect', 'revoke'])('rejects stale %s at equality before the timer can run', async action => {
    const { actions, name, deadline, grantId, connect, guide, revoke } = await openServices(3000);
    vi.setSystemTime(deadline);
    await act(async () => {
      if (action === 'guide') actions.onGuide!(name);
      if (action === 'connect') actions.onConnect!(name);
      if (action === 'revoke') await actions.onRevoke!(org, grantId);
    });
    expect(guide).not.toHaveBeenCalled();
    expect(connect).not.toHaveBeenCalled();
    expect(revoke).not.toHaveBeenCalled();
  });

  it('invalidates an open revoke confirmation on returning to an expired window', async () => {
    const { deadline, revoke } = await openServices(3000);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '撤销' })); });
    expect(screen.getByRole('button', { name: '确认撤销' })).toBeEnabled();
    vi.setSystemTime(deadline);
    fireEvent.focus(window);
    expect(screen.getByRole('button', { name: '确认撤销' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '取消' })).toBeEnabled();
    expect(revoke).not.toHaveBeenCalled();
  });

  it('refuses to revoke when the confirmation cannot recheck the original grant', async () => {
    const { reads, revoke } = await openServices(3000);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '撤销' })); });
    const dialog = within(screen.getByRole('dialog', { name: '撤销服务授权' }));
    expect(revoke).not.toHaveBeenCalled();
    reads.mockRejectedValue(new Error('offline'));
    await act(async () => { fireEvent.click(dialog.getByRole('button', { name: '确认撤销' })); });
    expect(revoke).not.toHaveBeenCalled();
    expect(screen.queryByText('已撤销共享。')).toBeNull();
    expect(dialog.getByRole('alert').textContent).toContain('刷新');
    expect(dialog.getByRole('button', { name: '取消' })).toBeEnabled();
  });

  it('does not open a confirmation for a changed grant', async () => {
    const { reads, page, revoke } = await openServices(3000);
    const replacement = structuredClone(page);
    replacement.granted[0].expiresAtMs = null;
    reads.mockResolvedValue(replacement);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '撤销' })); });
    expect(screen.queryByRole('dialog', { name: '撤销服务授权' })).toBeNull();
    expect(screen.getByRole('alert').textContent).toContain('刷新');
    expect(revoke).not.toHaveBeenCalled();
  });

  it('rechecks a grant after the confirmation opens before revoking a renewal', async () => {
    const { reads, page, revoke } = await openServices(3000);
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '撤销' })); });
    const dialog = within(screen.getByRole('dialog', { name: '撤销服务授权' }));
    const replacement = structuredClone(page);
    replacement.granted[0].updatedAtMs = Date.now();
    replacement.granted[0].expiresAtMs = Date.now() + 86_400_000;
    reads.mockResolvedValue(replacement);
    await act(async () => { fireEvent.click(dialog.getByRole('button', { name: '确认撤销' })); });
    expect(revoke).not.toHaveBeenCalled();
    expect(dialog.getAllByRole('alert')[0]!.textContent).toContain('刷新');
  });
});
