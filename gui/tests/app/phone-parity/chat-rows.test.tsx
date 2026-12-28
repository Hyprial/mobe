/**
 * Rows of `phone-parity.md` in the chat, the new-chat pages and the object panels, on a phone whose computer serves
 * the full method table (#2429, 2026-12-24).
 *
 * - No contract example holds a chat with another person, an agent reply about 待办, or a member whose owner or adder
 *   has left. Rows 11, 24, 25, 29 to 32 and 34 write those answers (`answers` in `support.tsx`).
 * - Rows 25, 30 to 34 also run without a name. An opaque account id must not stand in for one.
 */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type {
  ConversationsAdmissionResult, ConversationsGetResult, ConversationsHistoryResult, MessageSendResult, OrgfsMembersResult,
} from '../../../src/client/generated/types';
import {
  CONTACT, CONTACT_CHAT, DIRECT, GROUP, ORG, OWNER, contactAnswers, example, mountPhone, openConversation, openMenu,
  people, press, shownPage,
} from './support';

const MOBE = 'a.mobeaaaaaaaaaaaaaaaaaaaaaa';
const OWNER_GONE = `u.ou_${'c'.repeat(32)}`;
const ADDER_GONE = `u.ou_${'d'.repeat(32)}`;

function departedGroup(): ConversationsGetResult {
  const { result } = example<ConversationsGetResult>('conversations.get', 'release-group');
  const helper = 'a.helperaaaaaaaaaaaaaaaaaaaa';
  return { ...result, members: [...result.members, {
    addedBy: `user:${ADDER_GONE}`, address: `agent:${OWNER_GONE}:node:${helper}`, canPublish: false, displayName: 'helper',
    joinedAtMs: 1790000120003, kind: 'agent', manager: false, memberId: helper,
  }] };
}

async function openGroupPanel(options?: Parameters<typeof mountPhone>[0]) {
  const phone = await mountPhone(options);
  await openConversation(GROUP);
  await press('打开对象面板');
  const members = within(await screen.findByRole('list', { name: '群聊成员' }));
  await members.findByText('worker');
  return { phone, members };
}

describe('phone chat with the full method table', () => {
  it('row 24: sends a message to a contact', async () => {
    const phone = await mountPhone({ answers: {
      ...contactAnswers('王芳'),
      'message.send': ({ idempotencyKey, conversationId, to }) => {
        const { result } = example<MessageSendResult>('message.send', 'accepted-agent-send');
        const stored = String(conversationId ?? 'dc.private-conversation');
        return { ...result, operationId: String(idempotencyKey), conversationId: stored,
          deliveries: [{ ...result.deliveries[0], conversationId: stored, target: (to as readonly string[])[0] }] };
      },
    } });
    await openConversation(CONTACT_CHAT);
    await waitFor(() => expect(document.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-kind', 'direct'));
    fireEvent.change(await screen.findByRole('textbox', { name: '发消息' }), { target: { value: '周五见' } });
    await press('发送');
    await phone.expectCall('message.send', { to: [CONTACT], message: '周五见' });
    expect(screen.queryByText('不能从手机给联系人发消息，只能查看。')).toBeNull();
  });

  it('row 24: opens a contact by address', async () => {
    const phone = await mountPhone({ route: { page: 'chat', targetUri: CONTACT, orgId: ORG }, answers: contactAnswers('王芳') });
    await phone.expectCall('targets', { kind: 'user' });
    await waitFor(() => expect(document.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-kind', 'direct'));
    expect(screen.queryByText('不能从手机给联系人发消息，只能查看。')).toBeNull();
  });

  it.each([['王芳', false], [null, true]])('row 25: a contact named %j shows its address: %s', async (name, shown) => {
    await mountPhone({ answers: contactAnswers(name) });
    await openConversation(CONTACT_CHAT);
    await waitFor(() => expect(document.querySelector('[data-page="chat"]')).toHaveAttribute('data-chat-kind', 'direct'));
    await screen.findByRole('textbox', { name: '发消息' });
    expect(screen.queryByText('高级', { selector: 'summary' }) !== null).toBe(shown);
    expect(document.body.textContent?.includes(CONTACT)).toBe(shown);
  });

  it('row 26: shows the conversations of the group and creates one', async () => {
    const phone = await mountPhone();
    await openConversation(GROUP);
    const tabs = within(await screen.findByRole('tablist', { name: 'release 的对话' }));
    expect(await tabs.findByRole('tab', { name: 'release · planning' })).toBeInTheDocument();
    await phone.expectCall('conversations.group.list', { groupId: GROUP });
    await screen.findByRole('button', { name: '在 release 新建对话' });
    expect(screen.queryByText('待实现')).toBeNull();
    await press('在 release 新建对话');
    const dialog = within(await screen.findByRole('dialog', { name: '新建群内对话' }));
    fireEvent.change(dialog.getByLabelText('对话标题'), { target: { value: 'planning' } });
    fireEvent.click(dialog.getByRole('button', { name: '创建对话' }));
    await phone.expectCall('conversations.group.create', { groupId: GROUP, title: 'planning' });
  });

  it('row 27: publishes and unpublishes a recap', async () => {
    const phone = await mountPhone({ cases: { 'conversations.history': 'group-page-with-recap' } });
    await openConversation(GROUP);
    fireEvent.click((await screen.findAllByRole('button', { name: '发布到动态' }))[0]);
    await phone.expectCall('feed.blocks.publish', { conversationId: GROUP, published: true });
    fireEvent.click((await screen.findAllByRole('button', { name: '下架' }))[0]);
    const prompt = screen.getByRole('dialog');
    expect(prompt).toHaveTextContent('下架后，动态列表将不再显示这条内容。聊天里的原文和引用仍可见。');
    expect(phone.called('feed.blocks.publish')).toHaveLength(1);
    fireEvent.click(within(prompt).getByRole('button', { name: '取消' }));
    expect(phone.called('feed.blocks.publish')).toHaveLength(1);
    fireEvent.click((await screen.findAllByRole('button', { name: '下架' }))[0]);
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '确认下架' }));
    await phone.expectCall('feed.blocks.publish', { conversationId: GROUP, published: false });
    expect(phone.called('feed.blocks.publish')).toHaveLength(2);
  });

  it.each([['王芳', '王芳'], [null, '联系人']])('row 27: names the publisher %j of a private recap as %s', async (name, shown) => {
    const answers = contactAnswers(name);
    await mountPhone({ answers: { ...answers, 'conversations.history': (params) => {
      const page = answers['conversations.history']?.(params);
      const recap = example<ConversationsHistoryResult>('conversations.history', 'group-page-with-recap').result.entries
        .find(row => 'published' in row && row.published === true);
      expect(recap).toBeDefined();
      return page && { ...page, entries: [...page.entries, {
        ...recap!, conversationId: 'dc.private-conversation', from: CONTACT, to: `user:${OWNER}`, publishedBy: CONTACT,
      }] };
    } } });
    await openConversation(CONTACT_CHAT);
    expect(await screen.findByText(`${shown} 已发布到动态`)).toBeInTheDocument();
    if (name) expect(document.body).not.toHaveTextContent(CONTACT);
  });

  it('row 27: edits a recap of the user, and reads its own publication as such', async () => {
    const phone = await mountPhone({ cases: { 'conversations.history': 'group-page-with-recap' } });
    await openConversation(GROUP);
    expect(await screen.findByText('已发布到动态')).toBeInTheDocument();
    await press('编辑');
    fireEvent.change(await screen.findByLabelText('小结正文'), { target: { value: 'reviewer is back.' } });
    await press('保存');
    await phone.expectCall('conversations.block.edit', {
      conversationId: GROUP, blockId: '7a3c5e1f-9b2d-5f4a-8c6e-2d4f6a8b0c1e', message: 'reviewer is back.',
    });
  });

  it('row 29: 「创建待办助手」 opens the prepared Agent form', async () => {
    await mountPhone({ answers: { 'conversations.history': ({ conversationId }) => {
      if (conversationId !== DIRECT) return undefined;
      const { result } = example<ConversationsHistoryResult>('conversations.history', 'default-conversation-message');
      const [asked] = result.entries;
      return { ...result, entries: [
        { ...asked, message: '帮我整理今天的待办。' },
        { ...asked, messageId: 'message-2', createdAtMs: asked.createdAtMs + 1000, intent: 'reply', from: asked.to, to: asked.from,
          message: '先订会议室，再整理材料。' },
      ] };
    } } });
    await openConversation(DIRECT);
    await press('创建待办助手');
    await waitFor(() => expect(shownPage()).toBe('agent-create'));
    expect(within(await screen.findByRole('region', { name: '创建 Agent' })).getByLabelText(/^名字/)).toHaveValue('待办助手');
  });

  it.each([['王芳', '王芳'], [null, '联系人']])('row 30: lists a person named %j as %s beside the Agents', async (name, shown) => {
    const phone = await mountPhone({ answers: contactAnswers(name) });
    await press('新建对话');
    const row = (id: string) => document.querySelector(`[data-page="chat-new"] [data-target-id="${id}"]`);
    await waitFor(() => expect(row(CONTACT)).toHaveTextContent(shown));
    expect(row(CONTACT)).not.toHaveTextContent(CONTACT);
    expect(row('agent:alice:node:worker')).toHaveTextContent('worker');
    await phone.expectCall('targets', { kind: 'user' });
  });

  it('rows 31 and 32: names the owner of an Agent and who added it', async () => {
    const { phone, members } = await openGroupPanel();
    await phone.expectCall('identity.users.list');
    const row = members.getByRole('button', { name: /^worker/ });
    expect(row).toHaveTextContent('由你添加');
    expect(document.body).not.toHaveTextContent(OWNER);
  });

  it('rows 31 and 32: names an owner and an adder who are no longer in the group', async () => {
    const { phone, members } = await openGroupPanel({ answers: {
      'conversations.get': departedGroup, 'identity.users.list': people({ [OWNER_GONE]: '陈明', [ADDER_GONE]: '刘洋' }),
    } });
    await phone.expectCall('identity.users.list');
    const row = await members.findByRole('button', { name: /^helper/ });
    await waitFor(() => expect(row).toHaveTextContent('陈明 的 Agent'));
    expect(row).toHaveTextContent('由 刘洋 添加');
  });

  it('rows 31 and 32: leaves out an owner and an adder without a name', async () => {
    const { phone, members } = await openGroupPanel({ answers: {
      'conversations.get': departedGroup, 'identity.users.list': people({}),
    } });
    await phone.expectCall('identity.users.list');
    const row = await members.findByRole('button', { name: /^helper/ });
    expect(row).toHaveTextContent('设备 node');
    expect(document.body).not.toHaveTextContent(OWNER_GONE);
    expect(document.body).not.toHaveTextContent(ADDER_GONE);
  });

  it.each([
    [{ [OWNER_GONE]: '陈明' }, '陈明'],
    [{}, `联系人 · ${OWNER_GONE.slice(-4)}`],
  ])('row 33: approves an application with the names %j as %s', async (names, shown) => {
    const { result } = example<ConversationsAdmissionResult>('conversations.admission', 'pending');
    const [item] = result.items;
    const { phone } = await openGroupPanel({ answers: {
      'identity.users.list': people(names),
      'conversations.admission': () => ({ ...result, items: [{ ...item, applicant: `user:${OWNER_GONE}` }] }),
    } });
    await press('审批入群申请');
    expect(await screen.findByText(`${shown} 申请加入「release」`)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(OWNER_GONE);
    await press('预批一次（60 秒）');
    await phone.expectCall('conversations.admission', { action: 'approve', conversationId: GROUP, request: item.request });
  });

  it('row 33: hides the account id of an Agent that applies', async () => {
    const { result } = example<ConversationsAdmissionResult>('conversations.admission', 'pending');
    const applicant = `agent:${OWNER_GONE}:node:helper`;
    await openGroupPanel({ answers: {
      'conversations.admission': () => ({ ...result, items: [{ ...result.items[0], applicant }] }),
    } });
    await press('审批入群申请');
    expect(await screen.findByText(`未知 Agent · ${applicant.slice(-4)} 申请加入「release」`)).toBeInTheDocument();
    expect(document.body).not.toHaveTextContent(OWNER_GONE);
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

  it.each([
    [{ [OWNER_GONE]: '陈明' }, '陈明', '陈明'],
    [{}, `联系人 · ${OWNER_GONE.slice(-4)}`, '联系人'],
  ])('row 34: names a person outside every group with the names %j', async (names, listed, title) => {
    const { result } = example<OrgfsMembersResult>('orgfs.members', 'mobe-dev-members');
    const phone = await mountPhone({ answers: {
      'identity.users.list': people(names),
      'orgfs.members': ({ spaceId }) => (`group-${spaceId}` === ORG
        ? { members: [...result.members!, { ...result.members![0], user: `user:${OWNER_GONE}` }] } : undefined),
    } });
    const menu = await openMenu('我的账号');
    fireEvent.click(await menu.findByRole('menuitem', { name: '通讯录' }));
    const members = within(await screen.findByRole('region', { name: /^成员/ }));
    fireEvent.click(await members.findByText(listed));
    await waitFor(() => expect(document.querySelector('.chat-panel__identity h2')?.textContent).toBe(title));
    await phone.expectCall('identity.users.list');
    expect(document.body).not.toHaveTextContent(OWNER_GONE);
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
