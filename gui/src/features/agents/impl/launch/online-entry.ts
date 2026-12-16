import { useEffect, useState } from 'react';
import type { AgentEditPorts } from '../edit/use-agent-edit-controller';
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

export function directoryRow(rows: readonly AgentDirectoryRow[] | null, agentId: string): AgentDirectoryRow | null {
  const byId = rows?.find(row => row.agentId === agentId);
  return byId ?? rows?.find(row => row.actor === agentId) ?? null;
}

function matchesMember(uri: string, agent: AgentDirectoryRow, member: string) {
  return member === agent.uri ? uri === agent.uri : isMemberTarget(uri, agent, member);
}

export async function readTrialEntry(ports: AgentEditPorts | undefined, agentId: string) {
  if (!ports?.list || !ports.cellGet) return null;
  try {
    const [rows, { cell }] = await Promise.all([ports.list(), ports.cellGet(agentId)]);
    const candidates = rows.filter(row => row.agentId === agentId);
    const agent = candidates[0];
    const entry = effectiveEntry(draftFromCell(cell));
    if (!agent || candidates.length !== 1 || !entry) return null;
    return { uri: agent.uri, matches: (uri: string) => matchesMember(uri, agent, entry) };
  } catch {
    return null;
  }
}

export function useOnlineMembers(agent: AgentDirectoryRow | null, cell: CellDocument | null, read?: ReadTargets) {
  const [seen, setSeen] = useState<{
    agent: AgentDirectoryRow; cell: CellDocument; read: ReadTargets; members: string[];
  }>();
  useEffect(() => {
    if (!agent || !cell || !read) return;
    let live = true;
    void read().then(rows => {
      if (!live) return;
      const members = cell.members.filter(member => member.role === 'harness' && rows.some(row =>
        row.targetKind === 'agent' && row.deliverable && row.status === 'online'
        && matchesMember(row.targetUri, agent, member.ref)
      )).map(member => member.ref);
      setSeen({ agent, cell, read, members });
    }).catch(() => { if (live) setSeen(undefined); });
    return () => { live = false; };
  }, [agent, cell, read]);
  return seen && seen.agent === agent && seen.cell === cell && seen.read === read ? seen.members : [];
}
