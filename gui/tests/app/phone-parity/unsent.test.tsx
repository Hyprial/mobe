import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { expect, it } from 'vitest';
import type { ConversationsMembersLeaveStatusResult, ConversationsPostResult, MessageSendResult, OnboardingStatusResult } from '../../../src/client/generated/types';
import { CONTACT, CONTACT_CHAT, GROUP, ORG, contactAnswers, example, mountPhone, openConversation, press } from './support';

for (const group of [true, false]) {
  const chat = group ? GROUP : CONTACT_CHAT;
  const method = group ? 'conversations.post' : 'message.send';
  const destination = group ? { conversationId: GROUP } : { to: [CONTACT] };
  it.each(['not-dispatched', 'unknown', 'new input', 'cleared', 'different owner'])(
    `${method} loses the connection during the same send (%s)`, async scenario => {
      const { result } = example<ConversationsMembersLeaveStatusResult>('conversations.members.leave.status', 'own-admission');
      const account = example<OnboardingStatusResult>('onboarding.status', 'first-run-recorded').result;
      let owner = 'op';
      let reject!: (failure: object) => void;
      const first = new Promise<never>((_, fail) => { reject = fail; });
      let attempted = false;
      const writes: object[] = [];
      function accepted(params: object) {
        if (!attempted) {
          attempted = true;
          return first;
        }
        writes.push(params);
      }
      const phone = await mountPhone({
        bindingScope: 'test-unsent',
        cases: { 'conversations.list': 'with-groups', 'conversations.history': 'group-page' },
        answers: {
          ...contactAnswers('王芳'),
          'onboarding.status': () => ({ ...account, owner }),
          'conversations.members.leave.status': () => ({
            ...result, items: [{ ...result.items[0], account: 'user:op', organization: ORG, conversationId: GROUP }],
          }),
          'conversations.post': async params => {
            await accepted(params);
            const { result } = example<ConversationsPostResult>('conversations.post', 'owner-posts-reply');
            return { ...result, actingPrincipal: 'user:op', operationId: String(params.idempotencyKey) };
          },
          'message.send': async params => {
            await accepted(params);
            const { result } = example<MessageSendResult>('message.send', 'accepted-agent-send');
            const conversationId = String(params.conversationId ?? 'dc.private-conversation');
            return {
              ...result, actingPrincipal: 'user:op', operationId: String(params.idempotencyKey), conversationId,
              deliveries: [{ ...result.deliveries[0], conversationId, target: CONTACT }],
            };
          },
        },
      });
      await openConversation(chat);
      const input = await screen.findByRole('textbox', { name: '发消息' });
      await waitFor(() => expect(input).toBeEnabled());
      const original = '手机发送时断线';
      const newer = '较新的输入';
      fireEvent.change(input, { target: { value: original } });
      await press('发送');
      await phone.expectCall(method, { ...destination, message: original });
      if (scenario === 'new input' || scenario === 'cleared') {
        fireEvent.change(input, { target: { value: newer } });
        if (scenario === 'cleared') fireEvent.change(input, { target: { value: '' } });
      }
      const failure = scenario === 'unknown'
        ? { code: 'IPC_TIMEOUT', dispatch: 'unknown' }
        : { code: 'HOST_BRIDGE_TRANSPORT_ERROR', dispatch: 'not-dispatched' };
      await act(async () => reject({ ...failure, message: 'offline' }));
      await screen.findByText('尚未连接到目标电脑');
      if (scenario === 'different owner') owner = 'other';
      const reads = phone.called('conversations.history').length;
      await press('重新连接');
      const restored = await screen.findByRole('textbox', { name: '发消息' });
      await waitFor(() => expect(phone.called('conversations.history').length).toBeGreaterThan(reads));
      const expected = scenario === 'not-dispatched' ? original : scenario === 'new input' ? newer : '';
      await waitFor(() => expect(restored).toHaveValue(expected));
      expect(phone.called(method)).toHaveLength(1);
      expect(writes).toEqual([]);
      if (!expected) return;
      await press('发送');
      await waitFor(() => expect(writes).toEqual([expect.objectContaining({ ...destination, message: expected })]));
      await waitFor(() => expect(restored).toHaveValue(''));
      expect(phone.called(method)).toHaveLength(2);
    },
  );
}
