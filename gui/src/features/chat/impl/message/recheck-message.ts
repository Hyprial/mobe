import type { MessageReadApi } from '../../../chat-channels';

export type RecheckMessage = (id: string, text: string, device?: boolean, signal?: AbortSignal) => Promise<string | null>;

export function messageRecheck(
  api: Pick<MessageReadApi, 'history'>,
  documentId: string,
  beginAccess?: () => { current(): boolean; granted(): void; denied(error: unknown): boolean },
): RecheckMessage {
  return async (id, text, device, signal) => {
    const visited = new Set<string>();
    let cursor: string | undefined;
    const replies = new Set<string>();
    for (let index = 0; index < 60; index++) {
      if (signal?.aborted) return null;
      const access = beginAccess?.();
      if (access && !access.current()) return null;
      let page;
      try {
        page = await api.history(documentId, cursor, cursor ? 'older' : 'tail');
      } catch (error) {
        if (error && typeof error === 'object' && 'code' in error &&
            (error.code === 'CONVERSATION_NOT_MEMBER' || error.code === 'CONVERSATION_NOT_FOUND')) {
          if (access?.denied(error) === false && !signal?.aborted) return '记录已更新，请重新核实。';
          return null;
        }
        if (signal?.aborted) return null;
        throw error;
      }
      if (access && !access.current()) return null;
      const complete = page.recordAvailable === true && page.pageCompleteness === 'complete';
      if (complete) access?.granted();
      if (signal?.aborted) return null;
      if (!complete) return '记录尚不完整，暂时无法核实。';
      for (const row of page.entries) {
        if (row.kind === 'message' && row.replyTo?.messageId === id && !row.bodyOmitted && row.message) {
          replies.add(row.from);
        }
      }
      const matches = page.entries.filter(row => row.messageId === id);
      const [row] = matches;
      if (row) {
        if (matches.length !== 1 || row.kind !== 'message' || row.bodyOmitted || row.message !== text) return null;
        const status = ['已写入原对话'];
        if (device) {
          const [peer] = row.states ?? [];
          const state = row.states?.length === 1 && peer?.agent === undefined ? peer?.state : undefined;
          if (row.editedAtMs !== undefined) status.push('送达未确认');
          else if (row.states === undefined && row.deliveryReceipt === 'expired') status.push('已过期，送达未确认');
          else if (state === 'read') status.push('对方已读');
          else if (state === 'delivered' || (!row.states && row.deliveryReceipt === 'delivered')) status.push('已送达对方设备');
          else status.push('送达未确认');
        }
        if (row.mentions?.length) {
          status.push(row.mentions.some(member => replies.has(member))
            ? '已收到被提及成员的回复' : '已查记录中没有被提及成员的回复');
        }
        return status.join('，');
      }
      const next = page.nextOlderCursor === undefined ? page.nextCursor : page.nextOlderCursor;
      if (!next) return null;
      if (visited.has(next)) break;
      cursor = next;
      visited.add(cursor);
    }
    return '未在已检查的历史中找到原消息。';
  };
}
