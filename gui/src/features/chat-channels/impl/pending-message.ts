import type { ConversationMessage } from '../../../state/gui-view-model';

import type { ConnectedChatEntry } from './connected-chat-types';

let nextIntent = 0;

export function matchesPendingReceipt(entry: ConnectedChatEntry | undefined, key: string, conversationId: string): boolean {
  return !!entry && !entry.historyRevoked && entry.operation?.status === 'unknown'
    && entry.operation.requestId === key
    && (entry.conversationId === null || entry.conversationId === conversationId);
}

export function pendingMessage(targetId: string, authorId: string, text: string): ConversationMessage {
  return {
    id: `local:send:${++nextIntent}`,
    targetId,
    author: 'user',
    authorId,
    text,
    createdAt: new Date().toISOString(),
    delivery: 'pending',
  };
}

export function appendReceipt(
  current: readonly ConversationMessage[],
  message: ConversationMessage,
): readonly ConversationMessage[] {
  return current.some(row => row.id === message.id) ? current : [...current, message];
}
