/**
 * Decision record (GUI rework P2 layer 5, 2026-12-09; P2-plan §1.7, §3.3-C2, owner decision #5):
 * - `agent.library.list` is one of C's declared-but-unimplemented methods. The Contract Mock serves the examples.
 * - The panel shows the first page only (stage 2: rows are not clickable and there is no 更多); `nextCursor` is kept on
 *   the result so a later layer can page without changing the port.
 * Decision record (DEV-UI-05, 2026-12-12):
 * - When `client.agent.library.list` is absent the port is undefined and the 资料库 tab is hidden.
 * - When the handler exists on the generated client but `methodAccess` declines `agent.library.list`, the port carries
 *   its `refusal` so the panel renders the 资料库 tab, sends zero requests, reports refusal via `useNotifyUnavailable` on
 *   activation, and never synthesizes an empty list.
 */
import { accessRefusal, type MethodAccess, type MethodRefusal } from '../../../../client';
import type { AgentLibraryListResult } from '../../../../client/generated/types';
import { AgentRequestError } from '../api/agent-writes';
import { callAgentMethod, type AgentsClient } from '../api/client';

export type LibraryItem = AgentLibraryListResult['items'][number];

export interface LibraryPage {
  readonly items: readonly LibraryItem[];
  readonly nextCursor: string | null;
}

export interface LibraryPort {
  (name: string): Promise<LibraryPage>;
  readonly refusal?: MethodRefusal;
}

function validItem(item: LibraryItem): boolean {
  const text = (value: unknown, maxLength: number) => {
    if (typeof value !== 'string') return false;
    const length = Array.from(value).length;
    return length >= 1 && length <= maxLength;
  };
  return text(item?.id, Number.MAX_SAFE_INTEGER) && text(item.title, 200) && text(item.locator, 2048)
    && ['file', 'folder', 'link'].includes(item.kind)
    && ['orgfs', 'web', 'workspace'].includes(item.source)
    && Number.isSafeInteger(item.updatedAtMs) && item.updatedAtMs >= 0;
}

/** The library port for one connection, or undefined when the client lacks `agent.library.list`. */
export function createLibraryPort(client: AgentsClient, access: MethodAccess): LibraryPort | undefined {
  const handler = client.agent?.library?.list;
  if (typeof handler !== 'function') return undefined;
  const refusal = accessRefusal(access, 'agent.library.list');
  const read = async (name: string): Promise<LibraryPage> => {
    const result = await callAgentMethod('agent.library.list', handler, { name }, access);
    const { items, nextCursor } = result;
    if (!Array.isArray(items) || !items.every(validItem)
      || (nextCursor !== null && (typeof nextCursor !== 'string' || !nextCursor || !items.length))) {
      throw new AgentRequestError('AGENT_RESPONSE_INVALID', '资料库返回的信息不完整。', 'dispatched', null, false);
    }
    return { items, nextCursor };
  };
  return refusal ? Object.assign(read, { refusal }) : read;
}
