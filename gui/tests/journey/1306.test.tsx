import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { authenticatedTestActions } from '../support/demo-baseline';
import {
  JOIN_SPACE_ID, harnessShell, notServed, orgList, orgPortDouble, renderOrgShell,
} from '../support/org/shell-harness';

it.each(['zhou@example.invalid', 'lin@example.invalid'])('#1306 核对组织时显示当前账号 %s，取消不入组', async owner => {
  const port = orgPortDouble(method => {
    if (method === 'org.list') return orgList([{ org: 'group-acme', role: 'owner', current: true }]);
    if (method === 'targets') return { targets: [] };
    if (method === 'org.join.preview') return {
      name: 'partner', spaceId: JOIN_SPACE_ID, expiresAtMs: Date.now() + 60000, operationId: 'test-operation',
    };
    return notServed(method);
  });
  await renderOrgShell(port, { capabilities: { account: {
    ...authenticatedTestActions(),
    getAccountState: async () => ({ account: { status: 'authenticated', owner }, device: { status: 'ready' } }),
  } } });
  act(() => harnessShell().openPopover('org-dialog'));
  const dialog = await screen.findByRole('dialog', { name: '加入或创建组织' });
  const ui = within(dialog);
  fireEvent.click(ui.getByRole('tab', { name: '用邀请链接加入' }));
  fireEvent.change(ui.getByLabelText('邀请码或邀请链接'), { target: { value: 'mobe://join#v3.example-only' } });
  fireEvent.click(ui.getByRole('button', { name: '核对组织' }));
  expect(await ui.findByRole('heading', { name: /核对组织 partner/ })).toBeVisible();
  expect(port.calls.filter(c => c.method === 'org.join.preview')).toHaveLength(1);
  expect(ui.getByRole('button', { name: '确认加入' })).toBeVisible();
  const account = await ui.findByText(text => text.includes(owner)).catch(() => null);
  console.info('提交前', dialog.textContent);
  expect.soft(account !== null, '核对区缺少当前账号 ' + owner).toBe(true);
  if (account) expect.soft(account).toBeVisible();
  fireEvent.click(ui.getByRole('button', { name: '取消' }));
  await waitFor(() => expect(dialog).not.toBeInTheDocument());
  expect(port.calls.filter(c => ['org.join', 'org.join.confirm'].includes(c.method))).toEqual([]);
});
