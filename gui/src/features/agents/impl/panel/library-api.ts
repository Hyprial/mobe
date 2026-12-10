/**
 * Decision record (GUI rework P2 layer 5, 2026-12-09; P2-plan §1.7, §3.3-C2, owner decision #5):
 * - `agent.library.list` is one of C's declared-but-unimplemented methods: a real daemon leaves it out of the session
 *   catalog, so the port is absent and the panel renders no 资料库 tab. The Contract Mock serves the examples.
 * - The panel shows the first page only (stage 2: rows are not clickable and there is no 更多); `nextCursor` is kept on
 *   the result so a later layer can page without changing the port.
 */
import { accessRefusal, type MethodAccess } from '../../../../client';
import type { AgentLibraryListResult } from '../../../../client/generated/types';
import { callAgentMethod, type AgentsClient } from '../api/client';

export type LibraryItem = AgentLibraryListResult['items'][number];

export interface LibraryPage {
  readonly items: readonly LibraryItem[];
  readonly nextCursor: string | null;
}

export type LibraryPort = (name: string) => Promise<LibraryPage>;

/** The library port for one connection, or undefined when the session may not call `agent.library.list`. */
export function createLibraryPort(client: AgentsClient, access: MethodAccess): LibraryPort | undefined {
  const handler = client.agent?.library?.list;
  if (typeof handler !== 'function' || accessRefusal(access, 'agent.library.list') !== null) return undefined;
  return async (name) => {
    const result = await callAgentMethod('agent.library.list', handler, { name }, access);
    return { items: Array.isArray(result.items) ? result.items : [], nextCursor: result.nextCursor ?? null };
  };
}
