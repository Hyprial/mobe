/**
 * Decision record (main-agent line S3a, 2026-12-20; journey A1, decision d-agent-journey, contract README
 * 「Main Agent and Agent reset」):
 * - The main Agent (default name mobe) is an ordinary Agent whose `agent.list` row carries `main: true`. It is
 *   recognised by that marker and its agent id or address, never by its display name.
 * - Exactly one `main: true` row with an agent id is a main Agent. No such row, or more than one, is "not there
 *   yet": the sidebar slot shows a retryable read error and nothing opens a guessed conversation.
 * - "Needs a harness" follows the contract: the row's `preferredHarness` is null and `agent.cell.get` gives no
 *   `kind` for the entry member (without `cell.entry`, for any harness member). Setting a member kind changes no
 *   row field, so the row alone cannot say a harness was chosen. Without a cell read the prompt is not claimed.
 *   The field names live here only.
 * - #1304: choosing a harness or binding one during startup does not confirm a successful first start. Keep
 *   the setup visit until a current observation shows the same Agent idle or in a turn. After a reload,
 *   a matching released program and observed stop distinguish a previous deactivation from an early bind.
 *   A failed launch, retained binding or uncertain observation cannot establish a completed first start.
 * - #2237: while claude-agent-sdk downloads, the main Agent is starting, not failed, whatever `startupFailure` says;
 *   `startNote` carries the daemon's sentence about that download or its failure.
 * - Recents hide the main Agent's direct rows by address or agent id; its unread count moves to the pinned slot.
 */
import { isDownloading, startNoteOf, type AgentDirectoryRow, type AgentsApi } from '../../../agents';
import type { RecentRow } from '../recents/recents-view-model';

export type MainAgentCell = Awaited<ReturnType<NonNullable<AgentsApi['cellGet']>>>['cell'];

export interface MainAgent {
  readonly agentId: string;
  readonly uri: string;
  readonly actor: string;
  readonly name: string;
  readonly setup: 'choose' | 'start' | 'check' | null;
  readonly stopped: 'stopped' | 'failed' | null;
  readonly startNote?: string;
}

export function mainRowOf(rows: readonly AgentDirectoryRow[]): AgentDirectoryRow | null {
  const marked = rows.filter(row => row.main === true);
  if (marked.length !== 1) return null;
  const [row] = marked;
  return row.agentId && row.uri ? row : null;
}

function record(value: unknown): Readonly<Record<string, unknown>> | null {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

export function needsHarness(row: AgentDirectoryRow, cell: MainAgentCell | null): boolean {
  if (row.preferredHarness || !cell) return false;
  const data = record(cell.params['cell.members']) ?? {};
  const kindOf = (ref: string) => {
    const kind = record(data[ref])?.kind;
    return typeof kind === 'string' && kind.length > 0;
  };
  const entry = cell.params['cell.entry'];
  if (typeof entry === 'string' && entry) return !kindOf(entry);
  return !cell.members.some(member => member.role === 'harness' && kindOf(member.ref));
}

function setupOf(row: AgentDirectoryRow, configured: boolean, continuing: boolean, stopped: MainAgent['stopped'], downloading: boolean): MainAgent['setup'] {
  const run = row.runState;
  if (run.runtime === 'online' && run.summaryState === 'normal') return null;
  if (configured && (run.starting || downloading || stopped === 'failed')) return 'start';
  if (!continuing && row.lastHarness === undefined) return null;
  if (!configured) return 'check';
  if (!continuing && stopped === 'stopped' && !row.harness && row.lastHarness && row.lastHarness === row.preferredHarness) return null;
  return row.lastHarness === null || stopped ? 'start' : 'check';
}

export function mainAgentOf(rows: readonly AgentDirectoryRow[], cell: MainAgentCell | null = null, previous?: MainAgent): MainAgent | null {
  const row = mainRowOf(rows);
  if (!row?.agentId) return null;
  const missing = needsHarness(row, cell);
  const configured = Boolean(row.preferredHarness) || (cell !== null && !missing);
  const startNote = configured ? startNoteOf(row) : null;
  const downloading = isDownloading(startNote);
  const failed = configured && row.startupFailure && row.runState.runtime !== 'online' && !row.runState.starting;
  const offline = configured && row.runState.runtime === 'offline' && row.runState.summaryState === 'abnormal';
  const stopped = downloading ? null : failed ? 'failed' : offline ? 'stopped' : null;
  const continuing = previous?.agentId === row.agentId && previous.uri === row.uri && previous.setup !== null;
  return {
    agentId: row.agentId,
    uri: row.uri,
    actor: row.actor,
    name: row.displayName || row.actor,
    setup: missing ? 'choose' : setupOf(row, configured, continuing, stopped, downloading),
    stopped,
    ...(startNote ? { startNote } : {}),
  };
}

export function isMainTarget(main: Pick<MainAgent, 'uri' | 'agentId'> | null, targetId: string | null | undefined, agentId?: string | null): boolean {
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

export function harnessPrompt(name: string) {
  const spaced = LATIN_EDGE.test(name) ? ` ${name} ` : name;
  return { title: `为${spaced}接入 AI`, label: `给${spaced}选一个 harness` };
}
