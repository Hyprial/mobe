import type { TargetsResult } from '../../../../client/generated/types';
import type { AgentDirectoryRow } from '../api';
import { draftFromCell, effectiveEntry, type CellDocument } from '../edit/cell-draft';

export type ReadTargets = () => Promise<TargetsResult['targets']>;

function isMemberTarget(uri: string, agent: AgentDirectoryRow, member: string): boolean {
  const at = agent.uri.lastIndexOf(':');
  if (at < 0) return false;
  const prefix = `${agent.uri.slice(0, at + 1)}${agent.actor}@`;
  if (!uri.startsWith(prefix)) return false;
  try {
    return decodeURIComponent(uri.slice(prefix.length)) === member;
  } catch {
    return false;
  }
}

export async function onlineEntry(agent: AgentDirectoryRow, cell: CellDocument, targets?: ReadTargets): Promise<string | null> {
  const member = effectiveEntry(draftFromCell(cell));
  if (!member || member === agent.uri || !targets) return null;
  try {
    const rows = await targets();
    return rows.some((row) => row.targetKind === 'agent' && row.status === 'online'
      && isMemberTarget(row.targetUri, agent, member)) ? member : null;
  } catch {
    return null;
  }
}
