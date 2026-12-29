import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import {
  acmeOwnerRead,
  harnessShell,
  notServed,
  orgList,
  orgPortDouble,
  renderOrgShell,
} from '../../../support/org/shell-harness';
import { callsFor, renderLive } from './helpers';

function directory(owner: boolean) {
  return orgPortDouble((method, params) => {
    if (method === 'targets') return { targets: [] };
    if (method === 'org.list') {
      return orgList(owner ? [{ org: 'group-acme', role: 'owner', current: true }] : []);
    }
    return owner ? acmeOwnerRead(method, params) : notServed(method);
  });
}

describe('organisation request entry points', () => {
  it('offers the organisation address and shows unknown policy in management', async () => {
    await renderOrgShell(directory(true));
    act(() => harnessShell().navigate({ page: 'org-manage', orgId: 'group-acme' }));
    expect(await screen.findByRole('button', { name: '显示组织地址' })).toBeInTheDocument();
    expect(screen.getByText('状态未知')).toBeInTheDocument();
  });

  it.each(['org.address', 'org.request_policy.set'] as const)('keeps single invites when %s is unavailable', async (blocked) => {
    const port = directory(true);
    await renderLive(port, (method) => method === blocked
      ? { available: false, code: 'METHOD_NOT_FOUND' }
      : { available: true });
    act(() => harnessShell().navigate({ page: 'org', orgId: 'group-acme', tab: 'invites' }));
    expect(await screen.findByRole('button', { name: '生成邀请链接' })).toBeEnabled();
    expect(screen.queryByRole('button', { name: '管理入组申请' })).not.toBeInTheDocument();
    expect(callsFor(port, blocked)).toHaveLength(0);
    expect(callsFor(port, 'orgfs.members').map(call => call.params)).toContainEqual({ spaceId: 'space-group-acme' });
    expect(callsFor(port, 'org.invite')).toHaveLength(0);
  });

  it('opens request mode from the empty organisation page alongside invite join', async () => {
    await renderOrgShell(directory(false));
    act(() => harnessShell().navigate({ page: 'org' }));
    fireEvent.click(await screen.findByRole('button', { name: '申请加入组织' }));
    const dialog = within(await screen.findByRole('dialog', { name: '加入或创建组织' }));
    expect(dialog.getByRole('tab', { name: '用邀请链接加入' })).toBeInTheDocument();
    expect(dialog.getByRole('tab', { name: '申请加入', selected: true })).toBeInTheDocument();
    expect(dialog.getByLabelText('组织地址')).toBeInTheDocument();
    expect(dialog.getByPlaceholderText('mobe-org:v2:…')).toBeInTheDocument();
  });

  it('hides both request entries when the catalogue refuses org.request', async () => {
    const port = directory(false);
    await renderLive(port, (method) => method === 'org.request'
      ? { available: false, code: 'METHOD_NOT_FOUND' }
      : { available: true });
    act(() => harnessShell().navigate({ page: 'org' }));
    expect(screen.queryByRole('button', { name: '申请加入组织' })).not.toBeInTheDocument();

    await act(async () => harnessShell().openPopover('org-dialog'));
    const dialog = within(await screen.findByRole('dialog', { name: '加入或创建组织' }));
    expect(dialog.getByRole('tab', { name: '用邀请链接加入' })).toBeInTheDocument();
    expect(dialog.queryByRole('tab', { name: '申请加入' })).not.toBeInTheDocument();
    expect(callsFor(port, 'org.request')).toHaveLength(0);
  });
});
