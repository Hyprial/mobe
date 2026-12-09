import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import {
  harnessShell,
  notServed,
  orgList,
  orgPortDouble,
  renderOrgShell,
} from '../../../support/org/shell-harness';

function directory(owner: boolean) {
  return orgPortDouble((method) => {
    if (method === 'targets') return { targets: [] };
    if (method === 'org.list') {
      return orgList(owner ? [{ org: 'group-acme', role: 'owner', current: true }] : []);
    }
    return notServed(method);
  });
}

describe('organisation request entry points', () => {
  it('offers the organisation address and shows unknown policy in management', async () => {
    await renderOrgShell(directory(true));
    act(() => harnessShell().navigate({ page: 'org-manage', orgId: 'group-acme' }));
    expect(await screen.findByRole('button', { name: '显示组织地址' })).toBeInTheDocument();
    expect(screen.getByText('状态未知')).toBeInTheDocument();
  });

  it('opens request mode from the empty organisation page alongside invite join', async () => {
    await renderOrgShell(directory(false));
    act(() => harnessShell().navigate({ page: 'org' }));
    fireEvent.click(await screen.findByRole('button', { name: '申请加入组织' }));
    const dialog = within(await screen.findByRole('dialog', { name: '加入或创建组织' }));
    expect(dialog.getByRole('tab', { name: '用邀请链接加入' })).toBeInTheDocument();
    expect(dialog.getByRole('tab', { name: '申请加入', selected: true })).toBeInTheDocument();
    expect(dialog.getByLabelText('组织地址')).toBeInTheDocument();
  });
});
