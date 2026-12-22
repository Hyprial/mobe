import type { ConversationMessage } from '../../../state/gui-view-model';
import type { ConnectedChatEntry } from './connected-chat-types';
import { CHAT_SEND_PENDING_NOTICE } from './daemon-api';

export function heldByAbandonedKey(entry: ConnectedChatEntry): boolean {
  if (entry.operation?.status === 'unknown') return true;
  return entry.operation?.status === 'not-sent'
    && entry.operation.error === CHAT_SEND_PENDING_NOTICE;
}

let nextIntent = 0;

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
