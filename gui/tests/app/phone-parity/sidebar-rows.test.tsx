/**
 * Rows of `phone-parity.md` that live in the sidebar, on a phone whose computer serves the full method table
 * (#2429, 2026-12-24). Each test names its row, finds the entry, uses it and checks the method that answers it.
 */
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { OnboardingStatusResult, OrgfsMembersResult } from '../../../src/client/generated/types';
import {
  CONTACT, CONTACT_CHAT, GROUP, ORG, contactAnswers, example, mountComputer, mountPhone, openConversation, openMenu, people, press, shownPage, sidebar,
} from './support';

describe('phone sidebar with the full method table', () => {
  it('row 2: shows the main Agent and opens its chat', async () => {
    const phone = await mountPhone();
    const card = await screen.findByRole('button', { name: /^和 mobe 对话/ });
    await phone.expectCall('agent.list');
    fireEvent.click(card);
    await waitFor(() => expect(screen.getByRole('button', { name: /^和 mobe 对话/ })).toHaveAttribute('aria-current', 'true'));
    expect(shownPage()).toBe('chat');
    expect(screen.queryByText('主 Agent 读取失败')).toBeNull();
  });

  it('row 3: offers to sign the computer out on the computer only', async () => {
    await mountPhone();
    await screen.findByText('mobe dev');
    expect((await openMenu('我的账号')).queryByRole('menuitem', { name: '退出本机登录' })).toBeNull();
    cleanup();
    await mountComputer();
    await waitFor(async () => {
      if (!screen.queryByRole('menu', { name: '账号' })) fireEvent.click(sidebar().getByRole('button', { name: '我的账号' }));
      expect(await screen.findByRole('menuitem', { name: '退出本机登录' })).toBeInTheDocument();
    });
  });

  it('row 4: lists the organisation and the contacts in the account menu', async () => {
    const phone = await mountPhone();
    await waitFor(() => expect(sidebar().getByRole('button', { name: '当前组织，点击切换' })).toHaveTextContent('mobe dev'));
    const menu = await openMenu('我的账号');
    expect(document.querySelector('.app-account-menu__line')).toHaveTextContent('mobe dev');
    fireEvent.click(menu.getByRole('menuitem', { name: '通讯录' }));
    await waitFor(() => expect(shownPage()).toBe('contacts'));
    await phone.expectCall('identity.users.list');
  });

  it('row 5: shows the current organisation and switches it', async () => {
    const { result: login } = example<OnboardingStatusResult>('onboarding.status', 'first-run-recorded');
    const { result: roster } = example<OrgfsMembersResult>('orgfs.members', 'mobe-dev-members');
    const phone = await mountPhone({ answers: {
      'onboarding.status': () => ({ ...login, owner: 'alice' }),
      'orgfs.members': ({ spaceId }) => ({ members: roster.members!.map(row => ({ ...row, space_id: spaceId, uidRef: 'u.ou_aaaaaaaaaaaaaaaa' })) }),
    } });
    const pill = await screen.findByRole('button', { name: '当前组织，点击切换' });
    await waitFor(() => expect(pill).toHaveTextContent('mobe dev'));
    await phone.expectCall('org.list');
    fireEvent.click(pill);
    const switcher = within(await screen.findByRole('group', { name: '切换组织' }));
    fireEvent.click(switcher.getByRole('button', { name: 'mobe design' }));
    await waitFor(() => expect(screen.getByRole('button', { name: '当前组织，点击切换' })).toHaveTextContent('mobe design'));
    await phone.expectCall('orgfs.members', { spaceId: '6f1d2c3b-4a5e-4f60-8a7b-9c0d1e2f3a4b' });
    expect(phone.called('org.use')).toEqual([]);
  });

  it('row 6: offers a new Agent, a new group and an invitation', async () => {
    const phone = await mountPhone();
    await waitFor(() => expect(sidebar().getByRole('button', { name: '当前组织，点击切换' })).toHaveTextContent('mobe dev'));
    const menu = await openMenu('新建');
    expect(menu.getByRole('menuitem', { name: '创建 Agent' })).toBeInTheDocument();
    expect(menu.getByRole('menuitem', { name: '新建群聊' })).toBeInTheDocument();
    fireEvent.click(menu.getByRole('menuitem', { name: /邀请成员.*mobe dev/ }));
    await press('生成邀请链接');
    await phone.expectCall('org.invite', { org: ORG });
  });

  it('row 7: reads the notifications without asking first', async () => {
    const phone = await mountPhone();
    fireEvent.click(await sidebar().findByRole('button', { name: /^通知/ }));
    await waitFor(() => expect(document.querySelector('.notifications-list li')).not.toBeNull());
    await phone.expectCall('notifications.list');
    expect(screen.queryByRole('button', { name: '查看通知' })).toBeNull();
  });

  it('row 8: opens the feed with its items', async () => {
    const phone = await mountPhone();
    fireEvent.click(await sidebar().findByRole('button', { name: /^动态/ }));
    await waitFor(() => expect(shownPage()).toBe('feed'));
    await phone.expectCall('feed.blocks.recover', { limit: 20 });
    expect(await screen.findByText(/^worker drafted the settings page layout/)).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByRole('button', { name: '查看动态' })).toBeNull());
  });

  it('row 9: opens the services', async () => {
    const phone = await mountPhone();
    fireEvent.click(await sidebar().findByRole('button', { name: '服务' }));
    expect(await screen.findByRole('tab', { name: '共享给我' })).toBeInTheDocument();
    await phone.expectCall('network.exposures');
  });

  it('row 10: shows the group preview and unread count, and marks the group read', async () => {
    const phone = await mountPhone({ cases: { 'conversations.unread.list': 'group' } });
    await waitFor(() => expect(document.querySelector(`[data-conversation-id="${GROUP}"]`)).toHaveTextContent('tagged the release'));
    expect(document.querySelector(`[data-conversation-id="${GROUP}"]`)).toHaveTextContent('1 条未读');
    await openConversation(GROUP);
    await phone.expectCall('conversations.read.mark', {
      conversationId: GROUP, throughMessageId: 'e92ae14b-dccb-57c9-ae32-6ec373320caa',
    });
  });

  it('row 11: names a contact chat from the target directory', async () => {
    const phone = await mountPhone({ answers: contactAnswers('王芳') });
    await phone.expectCall('targets', { kind: 'user' });
    await waitFor(() => expect(document.querySelector(`[data-conversation-id="${CONTACT_CHAT}"]`)).toHaveTextContent('王芳'));
    expect(document.querySelector(`[data-conversation-id="${CONTACT_CHAT}"]`)).not.toHaveTextContent('联系人');
  });

  it('row 11: names a contact chat from the people directory when the target directory has no name', async () => {
    const names = people({ [CONTACT.slice('user:'.length)]: '王芳' });
    const phone = await mountPhone({ answers: { ...contactAnswers(null), 'identity.users.list': names } });
    await phone.expectCall('identity.users.list');
    await waitFor(() => expect(document.querySelector(`[data-conversation-id="${CONTACT_CHAT}"]`)).toHaveTextContent('王芳'));
  });

  it('row 13: finds every page from the search', async () => {
    await mountPhone();
    await screen.findByRole('button', { name: '当前组织，点击切换' });
    fireEvent.click(await sidebar().findByRole('button', { name: '搜索' }));
    const box = await screen.findByRole('searchbox', { name: '搜索对话' });
    for (const name of ['通讯录', '组织', '动态', '创建 Agent']) {
      fireEvent.change(box, { target: { value: name } });
      const results = within(screen.getByRole('group', { name: '搜索对话' }));
      expect(await results.findByRole('button', { name })).toBeInTheDocument();
    }
    fireEvent.click(within(screen.getByRole('group', { name: '搜索对话' })).getByRole('button', { name: '创建 Agent' }));
    await waitFor(() => expect(shownPage()).toBe('agent-create'));
  });
});
