/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.18, §2.7):
 * - One row per conversation the daemon lists: every direct conversation head (`c.` document id) and every group
 *   (`g.` id), newest first. A target without a conversation is not a recent conversation and gets no row.
 * - The row id is the id the route carries (`chat.conversationId`): the document id of a direct conversation, the
 *   group id of a group. The legacy send id never reaches the route.
 * - A direct row is named by the target the daemon listed for its peer; without one the peer address is shown
 *   as is rather than a guessed name.
 * - Preview text and unread counts come from `conversations.unread.list` in a later layer; until then the row
 *   shows its time only.
 */
import type { ConversationHead, GroupHead } from '../../../chat-channels';
import type { SessionTarget } from '../../../../state/gui-view-model';

export interface RecentRow {
  readonly conversationId: string;
  readonly kind: 'direct' | 'group';
  readonly title: string;
  readonly avatar: { readonly kind: 'agent' | 'person' | 'group'; readonly stableId: string };
  readonly lastMessageAtMs: number;
}

export type RecentsStatus = 'loading' | 'ready' | 'empty' | 'error' | 'unavailable';

export interface RecentsViewModel {
  readonly status: RecentsStatus;
  readonly rows: readonly RecentRow[];
  readonly selectedId: string | null;
  readonly error: string | null;
  readonly now: number;
}

export interface RecentsActions {
  readonly onOpen: (conversationId: string) => void;
  readonly onRetry?: () => void;
  readonly onNew?: () => void;
}

export interface RecentsSource {
  readonly status: 'loading' | 'ready' | 'error';
  readonly error?: string;
  readonly targets: readonly SessionTarget[];
  readonly sessions: readonly ConversationHead[];
  readonly groups: readonly GroupHead[];
}

export function recentRows(source: Pick<RecentsSource, 'targets' | 'sessions' | 'groups'>): RecentRow[] {
  const targets = new Map(source.targets.map(target => [target.id, target]));
  const rows = new Map<string, RecentRow>();
  for (const head of source.sessions) {
    const target = targets.get(head.peer);
    const person = head.peer.startsWith('user:');
    const row: RecentRow = {
      conversationId: head.documentId,
      kind: 'direct',
      title: target?.displayName || head.peer,
      avatar: { kind: person ? 'person' : 'agent', stableId: target?.agentId ?? head.peer },
      lastMessageAtMs: head.lastMessageAtMs,
    };
    const known = rows.get(row.conversationId);
    if (!known || known.lastMessageAtMs < row.lastMessageAtMs) rows.set(row.conversationId, row);
  }
  for (const group of source.groups) {
    const known = rows.get(group.conversationId);
    if (known && known.lastMessageAtMs >= group.lastMessageAtMs) continue;
    rows.set(group.conversationId, {
      conversationId: group.conversationId,
      kind: 'group',
      title: group.title,
      avatar: { kind: 'group', stableId: group.conversationId },
      lastMessageAtMs: group.lastMessageAtMs,
    });
  }
  return [...rows.values()].sort((a, b) => b.lastMessageAtMs - a.lastMessageAtMs
    || a.conversationId.localeCompare(b.conversationId));
}

export function recentsViewModel(
  source: RecentsSource | null,
  selectedId: string | null,
  now: number,
): RecentsViewModel {
  if (!source) return { status: 'unavailable', rows: [], selectedId, error: null, now };
  const rows = recentRows(source);
  if (rows.length > 0) return { status: 'ready', rows, selectedId, error: null, now };
  if (source.status === 'loading') return { status: 'loading', rows, selectedId, error: null, now };
  if (source.status === 'error') return { status: 'error', rows, selectedId, error: source.error ?? null, now };
  return { status: 'empty', rows, selectedId, error: null, now };
}

function pad(value: number): string {
  return String(value).padStart(2, '0');
}

/** 「15:30」 today, 「昨天」 yesterday, 「12/3」 this year, 「2025/12/3」 before. */
export function recentTime(atMs: number, now: number): string {
  const at = new Date(atMs);
  const today = new Date(now);
  const dayStart = new Date(today.getFullYear(), today.getMonth(), today.getDate()).getTime();
  if (atMs >= dayStart) return `${pad(at.getHours())}:${pad(at.getMinutes())}`;
  if (atMs >= dayStart - 86_400_000) return '昨天';
  if (at.getFullYear() === today.getFullYear()) return `${at.getMonth() + 1}/${at.getDate()}`;
  return `${at.getFullYear()}/${at.getMonth() + 1}/${at.getDate()}`;
}
