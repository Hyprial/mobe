/**
 * Live facts about a cell's members, read beside the edit page's load.
 * - `useTerminalReread`: opening a saved harness member reads the cell snapshot again. Until that answer, and if it
 *   fails, the terminal facts read earlier are dropped, so an old wait is never shown as current. An answer that
 *   arrives after a newer load is ignored. Another run state of the Agent in the directory does the same, also with no
 *   member open; the first one only marks where the page started. The last read wins.
 * - While new settings of a member wait for the end of its turn, the cell is read again every five seconds. The
 *   directory reports only the entry member, so nothing else would end that text. Such a read keeps the text until its
 *   answer, and drops it when it fails.
 */
import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import type { AgentEditPorts } from '../edit/use-agent-edit-controller';
import type { AgentCellGetResult, TargetsResult } from '../../../../client/generated/types';
import type { AgentDirectoryRow } from '../api';
import type { AgentEditMode, EditorTarget } from '../edit/agent-edit-view-model';
import { draftFromCell, effectiveEntry, type CellDocument } from '../edit/cell-draft';

export type ReadTargets = () => Promise<TargetsResult['targets']>;

/** The run state the directory last reported (`useAgentRun`); a page reads its own facts again when it changes. */
export interface FollowsRun {
  readonly liveRun?: string;
}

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

/** The editor of the member that waits for a model, when the page was opened to choose one (#3026). */
export function modelChoiceEditor(mode: AgentEditMode, row: AgentDirectoryRow | null): { readonly editor?: EditorTarget } {
  const member = mode.kind === 'edit' && mode.chooseModel ? row?.waitingForModel?.[0]?.member : undefined;
  return member === undefined ? {} : { editor: { kind: 'member', ref: member } };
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

type Snapshot = AgentCellGetResult['snapshot'];

export function useTerminalReread(
  member: string | null,
  agentId: string | null,
  readCell: AgentEditPorts['cellGet'],
  loadSeq: RefObject<number>,
  patch: (change: (state: { readonly snapshot: Snapshot }) => { readonly snapshot: Snapshot }) => void,
  run?: string,
  snapshot?: Snapshot,
) {
  const turn = useRef(0);
  const followed = useRef<string | undefined>(undefined);
  const reread = useCallback((quiet = false) => {
    if (!readCell || !agentId) return;
    const mine = ++turn.current;
    const seq = loadSeq.current;
    const drop = () => patch(({ snapshot }) => ({
      snapshot: snapshot && { ...snapshot, members: snapshot.members.map((row) => ({ ...row, terminal: undefined })) },
    }));
    if (!quiet) drop();
    readCell(agentId).then((got) => {
      if (mine === turn.current && seq === loadSeq.current) patch(() => ({ snapshot: got.snapshot }));
    }).catch(() => { if (quiet && mine === turn.current && seq === loadSeq.current) drop(); });
  }, [agentId, loadSeq, patch, readCell]);
  useEffect(() => () => { turn.current += 1; }, [reread]);
  useEffect(() => { if (member) reread(); }, [member, reread]);
  useEffect(() => {
    if (run === undefined || run === followed.current) return;
    const first = followed.current === undefined;
    followed.current = run;
    if (!first) reread();
  }, [run, reread]);
  useEffect(() => {
    if (!snapshot?.members.some((row) => row.terminal?.waitingForTurnEnd)) return;
    const timer = setTimeout(reread, 5000, true);
    return () => clearTimeout(timer);
  }, [snapshot, reread]);
}
