/**
 * Decision record (main-agent line S3a, 2026-12-20; journey A1, decision d-agent-journey):
 * - The main Agent (default name mobe) is an ordinary Agent whose `agent.list` row carries `main: true`. It is
 *   recognised by that marker and its agent id or address, never by its display name.
 * - Exactly one `main: true` row with an agent id is a main Agent. No such row, or more than one, is "not there
 *   yet": the sidebar slot shows a retryable read error and nothing opens a guessed conversation.
 * - The wire field names this module reads are kept here only (`main`, and the harness facts behind
 *   `needsHarness`), so the contract's definition replaces them in one place.
 * - Recents hide the main Agent's direct rows by address or agent id; its unread count moves to the pinned slot.
 */
import type { AgentDirectoryRow } from '../../../agents';
import type { RecentRow } from '../recents/recents-view-model';

type WireRow = AgentDirectoryRow & { readonly main?: unknown };

export interface MainAgent {
  readonly agentId: string;
  readonly uri: string;
  readonly actor: string;
  readonly name: string;
  readonly needsHarness: boolean;
}

export function isMainRow(row: AgentDirectoryRow): boolean {
  return (row as WireRow).main === true;
}

export function needsHarness(row: AgentDirectoryRow): boolean {
  return !row.harness && !row.preferredHarness;
}

export function mainAgentOf(rows: readonly AgentDirectoryRow[]): MainAgent | null {
  const marked = rows.filter(isMainRow);
  if (marked.length !== 1) return null;
  const [row] = marked;
  if (!row.agentId || !row.uri) return null;
  return {
    agentId: row.agentId,
    uri: row.uri,
    actor: row.actor,
    name: row.displayName || row.actor,
    needsHarness: needsHarness(row),
  };
}

export function isMainTarget(main: MainAgent | null, targetId: string | null | undefined, agentId?: string | null): boolean {
  if (!main) return false;
  return (Boolean(targetId) && targetId === main.uri) || (Boolean(agentId) && agentId === main.agentId);
}

function isMainRecent(main: MainAgent, row: RecentRow): boolean {
  return row.kind === 'direct' && (row.objectId === main.uri || row.avatar.stableId === main.agentId);
}

export function withoutMainAgent(rows: readonly RecentRow[], main: MainAgent | null): readonly RecentRow[] {
  return main ? rows.filter(row => !isMainRecent(main, row)) : rows;
}

export function mainAgentRecents(rows: readonly RecentRow[], main: MainAgent | null) {
  const own = main ? rows.filter(row => isMainRecent(main, row)) : [];
  return {
    conversationIds: own.flatMap(row => row.conversationIds),
    unread: own.reduce((sum, row) => sum + row.unread, 0),
  };
}

const LATIN_EDGE = /^[\x21-\x7e]|[\x21-\x7e]$/u;

export function harnessPrompt(name: string): string {
  const spaced = LATIN_EDGE.test(name) ? ` ${name} ` : name;
  return `给${spaced}选一个 harness`;
}
