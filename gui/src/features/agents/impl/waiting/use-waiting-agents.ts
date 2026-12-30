/**
 * Decision record (#2907, 2026-12-25):
 * - `useWaitingAgents` lists the directory rows whose program is not at its input box, with the shared text. A row does
 *   not name the member that receives messages, so the cell is read once when an Agent starts to need the user. Until
 *   that answer, and if it fails, there is no command. Nothing is read for an Agent that only starts or that waits for
 *   a model.
 * - `useAgentRun` is the run state the directory last reported for one Agent, as a value to compare. A page that read
 *   its own facts reads them again when it changes. Both use the shared directory store and add no timer.
 */
import { useEffect, useMemo, useState } from 'react';
import type { AgentDirectoryRow, AgentsApi } from '../api';
import { useAgentDirectory } from '../api/use-agent-directory';
import { draftFromCell, effectiveEntry } from '../edit/cell-draft';
import { directoryRow } from '../launch/online-entry';
import { WAITING_TEXT, attachCommand, needsUser, waitingText } from './waiting-text';

export interface WaitingAgent {
  readonly agentId: string;
  readonly uri: string;
  readonly name: string;
  readonly text: string;
  readonly needsUser: boolean;
  readonly command: string | null;
}

const RELAXED_POLL_MS = 10_000;
const NO_ROWS: readonly AgentDirectoryRow[] = [];

export function useWaitingAgents(api: AgentsApi | undefined, rows: readonly AgentDirectoryRow[]): readonly WaitingAgent[] {
  const [entries, setEntries] = useState<Readonly<Record<string, string | null>>>({});
  const waiting = useMemo(() => rows.flatMap((row) => {
    const kind = row.runState.waiting;
    if (!kind || row.deleting) return [];
    const text = waitingText(kind, row.harness);
    return [{ row, agentId: row.agentId ?? row.actor, text, needsUser: needsUser(text) }];
  }), [rows]);
  const asked = JSON.stringify(waiting.filter((item) => item.needsUser && item.text !== WAITING_TEXT.model).map((item) => item.agentId).sort());
  useEffect(() => {
    let live = true;
    for (const agentId of JSON.parse(asked) as string[]) {
      const keep = (entry: string | null) => { if (live) setEntries((known) => ({ ...known, [agentId]: entry })); };
      api?.cellGet?.(agentId).then(({ cell }) => keep(effectiveEntry(draftFromCell(cell))), () => keep(null));
    }
    return () => { live = false; };
  }, [api, asked]);
  return useMemo(() => waiting.map(({ row, ...item }) => {
    const entry = item.needsUser ? entries[item.agentId] ?? null : null;
    return {
      ...item,
      uri: row.uri,
      name: row.displayName || row.actor,
      command: entry === null ? null : attachCommand(row.actor, entry === row.uri ? null : entry),
    };
  }), [waiting, entries]);
}

/** The rows of the last successful directory read; none after a failed one, so an old wait is not shown as current. */
export function useWaitingDirectory(api: AgentsApi | undefined): readonly WaitingAgent[] {
  const directory = useAgentDirectory(api, RELAXED_POLL_MS);
  return useWaitingAgents(api, directory.error === undefined ? directory.rows : NO_ROWS);
}

export function useAgentRun(api: AgentsApi | undefined, agentId: string): string | undefined {
  const { rows, error } = useAgentDirectory(api, RELAXED_POLL_MS);
  const row = error === undefined ? directoryRow(rows, agentId) : null;
  return row ? JSON.stringify(row.runState) : undefined;
}
