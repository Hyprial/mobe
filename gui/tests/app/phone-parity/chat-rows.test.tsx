/**
 * Rows of `phone-parity.md` in the chat, the new-chat pages and the object panels, on a phone whose computer serves
 * the full method table (#2429, 2026-12-24).
 *
 * - No contract example holds a chat with another person, or an agent reply about 待办 or 行李. Rows 24, 25 and 30
 *   therefore check that the people directory is read and that the phone-only read-only text is gone. Row 29 has no
 *   case here; the page its buttons open is row 36.
 * - Rows 31, 32 and 34 use the published group, whose members all have names.
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { DIRECT, GROUP, OWNER, mountPhone, openConversation, openMenu, press, shownPage } from './support';

const MOBE = 'a.mobeaaaaaaaaaaaaaaaaaaaaaa';

async function openGroupPanel(options?: Parameters<typeof mountPhone>[0]) {
  const phone = await mountPhone(options);
  await openConversation(GROUP);
  await press('打开对象面板');
  const members = within(await screen.findByRole('list', { name: '群聊成员' }));
  await members.findByText('worker');
  return { phone, members };
}

describe('phone chat with the full method table', () => {
  it('rows 24 and 25: a contact chat reads the people directory', async () => {
    const phone = await mountPhone({ route: { page: 'chat', targetUri: 'user:u.ou_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' } });
    await phone.expectCall('targets', { kind: 'user' });
    await waitFor(() => expect(document.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-kind', 'direct'));
    expect(screen.queryByText('不能从手机给联系人发消息，只能查看。')).toBeNull();
  });

  it('row 26: shows the conversations of the group and creates one', async () => {
    const phone = await mountPhone();
    await openConversation(GROUP);
    const tabs = within(await screen.findByRole('tablist', { name: 'release 的对话' }));
    expect(await tabs.findByRole('tab', { name: 'planning' })).toBeInTheDocument();
    await phone.expectCall('conversations.group.list', { groupId: GROUP });
    await press('在 release 新建对话');
    const dialog = within(await screen.findByRole('dialog', { name: '新建群内对话' }));
    fireEvent.change(dialog.getByLabelText('对话标题'), { target: { value: 'planning' } });
    fireEvent.click(dialog.getByRole('button', { name: '创建对话' }));
    await phone.expectCall('conversations.group.create', { groupId: GROUP, title: 'planning' });
    expect(screen.queryByText('待实现')).toBeNull();
  });

  it('row 27: publishes and unpublishes a recap', async () => {
    const phone = await mountPhone({ cases: { 'conversations.history': 'group-page-with-recap' } });
    await openConversation(GROUP);
    fireEvent.click((await screen.findAllByRole('button', { name: '发布到动态' }))[0]);
    await phone.expectCall('feed.blocks.publish', { conversationId: GROUP, published: true });
    fireEvent.click((await screen.findAllByRole('button', { name: '下架' }))[0]);
    await phone.expectCall('feed.blocks.publish', { conversationId: GROUP, published: false });
  });

  it('row 30: the new chat page reads Agents and people', async () => {
    const phone = await mountPhone();
    await press('新建对话');
    await waitFor(() => expect(document.querySelector('[data-page="chat-new"] [data-target-id]')).not.toBeNull());
    await phone.expectCall('targets', { kind: 'agent' });
    await phone.expectCall('targets', { kind: 'user' });
  });

  it('rows 31 and 32: names the owner of an Agent and who added it', async () => {
    const { phone, members } = await openGroupPanel();
    await phone.expectCall('identity.users.list');
    const row = members.getByRole('button', { name: /^worker/ });
    expect(row).toHaveTextContent('由你添加');
    expect(document.body).not.toHaveTextContent(OWNER);
  });

  it('row 33: adds a member to the group', async () => {
    const { phone } = await openGroupPanel({ cases: { 'org.list': 'no-joined-orgs' } });
    await press('管理成员');
    await press('＋ 添加成员');
    fireEvent.click(await screen.findByRole('checkbox', { name: 'mobe' }));
    await press('下一步');
    await press('确认添加');
    await phone.expectCall('conversations.members.add', { conversationId: GROUP, member: MOBE });
  });

  it('row 33: removes a member and changes who may publish', async () => {
    const { phone } = await openGroupPanel();
    fireEvent.click(await screen.findByRole('switch', { name: '允许 worker 发布动态' }));
    await phone.expectCall('conversations.members.publish.set', { conversationId: GROUP, canPublish: true });
    await press('管理成员');
    await press('移除 reviewer');
    await press('确认移除');
    await phone.expectCall('conversations.members.remove', { conversationId: GROUP });
    expect(screen.queryByText(/当前会话无法审批入群申请/)).toBeNull();
  });

  it('row 34: names the person in the person panel', async () => {
    const { phone, members } = await openGroupPanel();
    fireEvent.click(members.getByRole('button', { name: /^alice/ }));
    expect(await screen.findByRole('heading', { name: 'alice' })).toBeInTheDocument();
    await phone.expectCall('identity.users.list');
  });

  it('row 35: opens the Agent panel with its state', async () => {
    const phone = await mountPhone();
    await openConversation(DIRECT);
    await press('打开对象面板');
    expect(await screen.findByRole('button', { name: '编辑资料' })).toBeInTheDocument();
    await phone.expectCall('agent.list');
    expect(screen.queryByText('这个会话读不到 Agent 列表')).toBeNull();
  });

  it('row 37: creates a group, without the phone user among the candidates', async () => {
    const phone = await mountPhone({ cases: { 'org.list': 'no-joined-orgs' } });
    const menu = await openMenu('新建');
    fireEvent.click(menu.getByRole('menuitem', { name: '新建群聊' }));
    await waitFor(() => expect(shownPage()).toBe('group-new'));
    await waitFor(() => expect(document.querySelector(`[data-candidate-id="${MOBE}"]`)).not.toBeNull());
    expect(document.querySelector(`[data-candidate-id="user:${OWNER}"]`)).toBeNull();
    fireEvent.change(screen.getByLabelText('群聊名称'), { target: { value: 'release' } });
    fireEvent.click(screen.getByRole('switch', { name: /^mobe/ }));
    await press('创建群聊');
    await phone.expectCall('conversations.create', { title: 'release', members: [MOBE] });
  });
});
