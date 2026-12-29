import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { ConversationsMembersLeaveStatusResult, OnboardingStatusResult } from '../../../src/client/generated/types';
import { CONTACT, CONTACT_CHAT, GROUP, ORG, OWNER, contactAnswers, example, mountPhone, openConversation, press } from './support';

it.each(['same', 'other member', 'other account'])('checks the original phone group and identity (%s)', async change => {
  const { result } = example<ConversationsMembersLeaveStatusResult>('conversations.members.leave.status', 'own-admission');
  const account = example<OnboardingStatusResult>('onboarding.status', 'first-run-recorded').result;
  const member = change === 'other member' ? CONTACT : `user:${OWNER}`;
  let owner = `user:${OWNER}`;
  const phone = await mountPhone({
    bindingScope: 'test-phone',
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
  if (change === 'other account') owner = CONTACT;
  await press('重新连接');
  const restored = await screen.findByRole('textbox', { name: '发消息' });
  await waitFor(() => expect(phone.called('conversations.members.leave.status').length).toBeGreaterThan(memberships));
  await waitFor(() => expect(phone.called('conversations.history').length).toBeGreaterThan(reads));
  if (change !== 'same') {
    expect(restored).toHaveValue('');
    expect(phone.called('conversations.post')).toEqual([]);
    return;
  }
  await waitFor(() => expect(restored).toHaveValue(text));
  expect(phone.called('conversations.post')).toEqual([]);
  await press('发送');
  await phone.expectCall('conversations.post', { conversationId: GROUP, message: text });
  expect(phone.called('conversations.post')).toHaveLength(1);
});

it('reopens the direct conversation without posting before the user presses send', async () => {
  const account = example<OnboardingStatusResult>('onboarding.status', 'first-run-recorded').result;
  const phone = await mountPhone({
    bindingScope: 'test-direct',
    answers: {
      ...contactAnswers('王芳'),
      'onboarding.status': () => ({ ...account, owner: `user:${OWNER}` }),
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
