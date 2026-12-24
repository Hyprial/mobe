/**
 * Rows of `phone-parity.md` for the Agent, contacts and organisation pages, on a phone whose computer serves the full
 * method table (#2429, 2026-12-24).
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { OrgListResult } from '../../../src/client/generated/types';
import { ORG, OWNER, example, mountPhone, openMenu, press, shownPage, sidebar } from './support';

const WORKER = 'a.workeraaaaaaaaaaaaaaaaaaaa';

const inDevOrg = () => waitFor(() => expect(sidebar().getByRole('button', { name: '当前组织，点击切换' }))
  .toHaveTextContent('mobe dev'));

async function openOrgDialog(tab: string) {
  fireEvent.click(sidebar().getByRole('button', { name: '当前组织，点击切换' }));
  await press('加入或创建组织');
  const dialog = within(await screen.findByRole('dialog', { name: '加入或创建组织' }));
  fireEvent.click(dialog.getByRole('tab', { name: tab }));
  return dialog;
}

describe('phone pages with the full method table', () => {
  it('row 36: creates an Agent', async () => {
    const phone = await mountPhone();
    const menu = await openMenu('新建');
    fireEvent.click(menu.getByRole('menuitem', { name: '创建 Agent' }));
    const form = within(await screen.findByRole('region', { name: '创建 Agent' }));
    fireEvent.change(form.getByLabelText(/^名字/), { target: { value: 'worker' } });
    fireEvent.click(form.getByRole('button', { name: '创建' }));
    await phone.expectCall('agent.create');
  });

  it('row 36: edits an Agent', async () => {
    const phone = await mountPhone({ route: { page: 'agent-edit', agentId: WORKER } });
    await waitFor(() => expect(shownPage()).toBe('agent-edit'));
    await phone.expectCall('agent.cell.get');
  });

  it('row 38: lists the Agents and members in the contacts', async () => {
    const phone = await mountPhone();
    const menu = await openMenu('我的账号');
    fireEvent.click(await menu.findByRole('menuitem', { name: '通讯录' }));
    const agents = within(await screen.findByRole('region', { name: 'Agent' }));
    expect(await agents.findByText('worker')).toBeInTheDocument();
    await phone.expectCall('agent.list');
    await phone.expectCall('identity.users.list');
  });

  it('row 39: opens the organisation and its management page', async () => {
    const phone = await mountPhone({ route: { page: 'org', orgId: ORG, tab: 'members' } });
    await screen.findByRole('heading', { name: 'mobe dev' });
    await phone.expectCall('orgfs.members');
    await press('编辑组织');
    await waitFor(() => expect(shownPage()).toBe('org-manage'));
    expect(await screen.findByRole('tablist', { name: '管理组织页签' })).toBeInTheDocument();
  });

  it('row 40: creates an organisation, and names the account by its user name', async () => {
    const phone = await mountPhone();
    await inDevOrg();
    fireEvent.click(sidebar().getByRole('button', { name: '当前组织，点击切换' }));
    await press('加入或创建组织');
    const dialog = within(await screen.findByRole('dialog', { name: '加入或创建组织' }));
    expect(dialog.getAllByRole('tab').map(tab => tab.textContent)).toEqual(['创建', '用邀请链接加入', '申请加入']);
    fireEvent.click(dialog.getByRole('tab', { name: '创建' }));
    fireEvent.change(dialog.getByLabelText('组织名称'), { target: { value: 'mobe dev' } });
    fireEvent.click(dialog.getByRole('button', { name: '创建组织' }));
    await phone.expectCall('org.create', { name: 'mobe dev' });
    expect(document.body).not.toHaveTextContent(OWNER);
  });

  it('row 40: joins an organisation by its invitation', async () => {
    const phone = await mountPhone();
    await inDevOrg();
    const dialog = await openOrgDialog('用邀请链接加入');
    const { params } = example<object, { link: string }>('org.join.preview', 'target');
    fireEvent.change(dialog.getByLabelText('邀请码或邀请链接'), { target: { value: params.link } });
    fireEvent.click(dialog.getByRole('button', { name: '核对组织' }));
    await phone.expectCall('org.join.preview', { link: params.link });
    fireEvent.click(await dialog.findByRole('button', { name: '确认加入' }));
    await phone.expectCall('org.join.confirm', { operationId: 'example-operation' });
  });

  it('row 40: requests to join an organisation the user is not in', async () => {
    const { result } = example<OrgListResult>('org.list', 'multi-org-with-sub-org');
    const orgs = result.orgs.filter(row => row.name === 'acme lab').map(row => ({ ...row, current: true }));
    const phone = await mountPhone({ answers: { 'org.list': () => ({ ...result, orgs }) } });
    await waitFor(() => expect(sidebar().getByRole('button', { name: '当前组织，点击切换' })).toHaveTextContent('acme lab'));
    const dialog = await openOrgDialog('申请加入');
    const { params } = example<object, { address: string }>('org.request', 'joined');
    fireEvent.change(dialog.getByLabelText('组织地址'), { target: { value: params.address } });
    fireEvent.click(dialog.getByRole('button', { name: '申请加入' }));
    await phone.expectCall('org.request', { address: params.address });
  });
});
