import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import type {
  ConversationsGetResult, ConversationsGroupListResult, ConversationsHistoryResult, ConversationsListResult,
  ConversationsMembersLeaveStatusResult, OnboardingStatusResult,
} from '../../../src/client/generated/types';
import { CONTACT, CONTACT_CHAT, GROUP, ORG, OWNER, contactAnswers, example, mountPhone, openConversation, press } from './support';

it.each(['same', 'other member', 'other account', 'missing owner', 'opaque owner'])('checks the original phone group and identity (%s)', async change => {
  const { result } = example<ConversationsMembersLeaveStatusResult>('conversations.members.leave.status', 'own-admission');
  const account = example<OnboardingStatusResult>('onboarding.status', 'first-run-recorded').result;
  const member = change === 'other member' ? CONTACT : 'user:op';
  let owner: string | null = 'op';
  const phone = await mountPhone({
    bindingScope: 'test-phone', ownerName: '显示名称',
    cases: { 'conversations.list': 'with-groups', 'conversations.history': 'group-page' },
    answers: {
      'onboarding.status': () => ({ ...account, owner }),
      'conversations.members.leave.status': () => ({
        ...result, items: [{ ...result.items[0], account: member, organization: ORG, conversationId: GROUP }],
      }),
    },
  });
  await openConversation(GROUP);
  const text = '离线留稿不应自动发送';
  const box = await screen.findByRole('textbox', { name: '发消息' });
  await waitFor(() => expect(box).toBeEnabled());
  fireEvent.change(box, { target: { value: text } });
  await act(async () => { phone.lose(); });
  await screen.findByText('尚未连接到目标电脑');
  expect(screen.queryByRole('textbox')).toBeNull();
  const memberships = phone.called('conversations.members.leave.status').length;
  const reads = phone.called('conversations.history').length;
  if (change === 'other account') owner = 'different-owner';
  if (change === 'missing owner') owner = null;
  if (change === 'opaque owner') owner = CONTACT;
  await press('重新连接');
  const restored = await screen.findByRole('textbox', { name: '发消息' });
  await waitFor(() => expect(phone.called('conversations.members.leave.status').length).toBeGreaterThan(memberships));
  await waitFor(() => expect(phone.called('conversations.history').length).toBeGreaterThan(reads));
  if (change !== 'same') {
    expect(restored).toHaveValue('');
    fireEvent.change(restored, { target: { value: '资格不足' } });
    fireEvent.keyDown(restored, { key: 'Enter' });
    expect(phone.called('conversations.post')).toEqual([]);
    return;
  }
  await waitFor(() => expect(restored).toHaveValue(text));
  expect(phone.called('conversations.post')).toEqual([]);
  await press('发送');
  await phone.expectCall('conversations.post', { conversationId: GROUP, message: text });
  expect(phone.called('conversations.post')).toHaveLength(1);
});

it.each(['own root', 'own local', 'own topic', 'shared topic', 'shared without admission', 'rejoined topic'])(
  'checks root membership and the selected group conversation for %s', async kind => {
    const self = 'user:op';
    const own = kind.startsWith('own');
    const creator = own ? self : CONTACT;
    const account = example<OnboardingStatusResult>('onboarding.status', 'first-run-recorded').result;
    const list = example<ConversationsListResult>('conversations.list', 'with-groups').result;
    const topics = example<ConversationsGroupListResult>('conversations.group.list', 'planning').result;
    const detail = example<ConversationsGetResult>('conversations.get', 'release-group').result;
    const head = list.conversations.find(row => row.kind === 'group')!;
    const selected = kind.endsWith('topic') ? topics.conversations[1].conversationId : GROUP;
    const history = example<ConversationsHistoryResult>('conversations.history', 'group-page').result;
    const admission = example<ConversationsMembersLeaveStatusResult>('conversations.members.leave.status', 'own-admission').result;
    let joinId = 'first';
    const phone = await mountPhone({
      bindingScope: 'group-phone',
      cases: kind === 'own local' ? { 'org.list': 'no-joined-orgs' } : {},
      answers: {
        'onboarding.status': () => ({ ...account, owner: 'op' }),
        'conversations.list': () => ({
          ...list, participant: self, conversations: topics.conversations.map(row => ({
            ...head, title: row.title, conversationId: row.conversationId, groupId: GROUP,
          })),
        }),
        'conversations.history': ({ conversationId }) => ({
          ...history, conversationId, entries: history.entries.map(row => ({ ...row, conversationId })),
        }),
        'conversations.get': params => ({
          ...detail, conversationId: Reflect.get(params, 'conversationId'), self, createdBy: creator,
          canManageMembers: own && selected === GROUP,
          members: [{ ...detail.members[0], memberId: self, manager: own, addedBy: creator }],
        }),
        'conversations.group.list': () => ({
          ...topics, conversations: topics.conversations.map(row => ({ ...row, createdBy: creator })),
        }),
        'conversations.members.leave.status': () => ({
          next: null, items: own || kind === 'shared without admission' ? []
            : [{ ...admission.items[0], account: self, organization: ORG, conversationId: GROUP, joinId }],
        }),
      },
    });
    await openConversation(selected);
    const text = '原群原话题';
    const box = await screen.findByRole('textbox', { name: '发消息' });
    await phone.expectCall('conversations.group.list', { groupId: GROUP });
    fireEvent.change(box, { target: { value: text } });
    if (kind === 'shared without admission') {
      fireEvent.keyDown(box, { key: 'Enter' });
      expect(phone.called('conversations.post')).toEqual([]);
      return;
    }
    await screen.findByRole('button', { name: '发送' });
    await act(async () => { phone.lose(); });
    await screen.findByText('尚未连接到目标电脑');
    if (kind === 'rejoined topic') joinId = 'second';
    await press('重新连接');
    const restored = await screen.findByRole('textbox', { name: '发消息' });
    await waitFor(() => expect(phone.called('conversations.group.list').length).toBeGreaterThan(1));
    expect(phone.called('conversations.post')).toEqual([]);
    if (kind === 'rejoined topic') {
      expect(restored).toHaveValue('');
      return;
    }
    await waitFor(() => expect(restored).toHaveValue(text));
    await press('发送');
    await phone.expectCall('conversations.post', { conversationId: selected, message: text });
    expect(phone.called('conversations.post')).toHaveLength(1);
  },
);

it.each(['multi-org-with-sub-org', 'no-joined-orgs', 'legacy key'])('restores direct text with %s before a manual send', async orgs => {
  const account = example<OnboardingStatusResult>('onboarding.status', 'first-run-recorded').result;
  const phone = await mountPhone({
    bindingScope: 'test-direct',
    cases: orgs === 'legacy key' ? {} : { 'org.list': orgs },
    answers: {
      ...contactAnswers('王芳'),
      'onboarding.status': () => ({ ...account, owner: orgs === 'legacy key' ? `user:${OWNER}` : 'op' }),
    },
  });
  await openConversation(CONTACT_CHAT);
  const text = '私聊断线留稿';
  const box = await screen.findByRole('textbox', { name: '发消息' });
  await waitFor(() => expect(box).toBeEnabled());
  fireEvent.change(box, { target: { value: text } });
  await act(async () => { phone.lose(); });
  await screen.findByText('尚未连接到目标电脑');
  await press('重新连接');
  const restored = await screen.findByRole('textbox', { name: '发消息' });
  await waitFor(() => expect(restored).toHaveValue(text));
  expect(phone.called('message.send')).toEqual([]);
  await press('发送');
  await phone.expectCall('message.send', { to: [CONTACT], message: text });
  expect(phone.called('message.send')).toHaveLength(1);
});
