import type { ConversationMessage } from '../../../state/gui-view-model';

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
