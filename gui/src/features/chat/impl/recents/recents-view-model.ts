/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.18, §2.3, §2.7, §3.2 R5, §3.3 Q3, layer D):
 * - One row per conversation the daemon lists: every direct conversation head (`c.` document id) and every group
 *   (`g.` id), newest first. A target without a conversation is not a recent conversation and gets no row.
 * - The row id is the id the route carries (`chat.conversationId`): the document id of a direct conversation, the
 *   group id of a group. The legacy send id never reaches the route.
 * - A direct row is named by the target the daemon listed for its peer; without one the peer address is shown
 *   as is rather than a guessed name.
 * - Preview text and unread counts come strictly from `conversations.unread.list`. Without that port (or for a
 *   conversation the port did not return), `preview` is null and `unread` is 0 so the row shows time only and no
 *   badge. When an item has `preview: null`, the row shows 「还没有消息」; a group preview prefixes `名：`.
 * - `hasPreview` distinguishes a real message excerpt from the empty-conversation placeholder so search only
 *   matches real previews.
 * - Avatars resolve through `features/avatar` keys (`avatarKey`); without resolved data, rows fall back cleanly
 *   to `defaultMobeLook` on their stable id.
 */
import { defaultMobeLook, type AvatarSubject, type MobeLook } from '../../../../components/avatar';
import { avatarKey, type AvatarKey, type ResolvedAvatar } from '../../../avatar';
import type { ConversationHead, GroupHead } from '../../../chat-channels';
import type { SessionTarget } from '../../../../state/gui-view-model';
import type { ConversationUnreadItem } from '../ports';

export interface RecentRowAvatar {
  readonly kind: 'agent' | 'person' | 'group';
  readonly stableId: string;
  readonly key: AvatarKey;
  readonly image?: string | null;
  readonly look?: MobeLook | null;
}

export interface RecentRow {
  readonly conversationId: string;
  readonly kind: 'direct' | 'group';
  readonly peer?: string;
  readonly title: string;
  readonly avatar: RecentRowAvatar;
  readonly lastMessageAtMs: number;
  readonly preview: string | null;
  readonly hasPreview: boolean;
  readonly fallbackSubtitle?: string;
  readonly unread: number;
}

export type RecentsStatus = 'loading' | 'ready' | 'empty' | 'unconfirmed' | 'error' | 'unavailable';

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
  readonly groupsUnknown?: boolean;
}

export interface RecentsEnrichment {
  readonly unread?: ReadonlyMap<string, ConversationUnreadItem>;
  readonly avatars?: ReadonlyMap<AvatarKey, ResolvedAvatar>;
}

const NO_MESSAGES_PREVIEW = '还没有消息';
const BODY_OMITTED_PREVIEW = '这条消息没有保存正文。';

function formatPreview(
  kind: 'direct' | 'group',
  item: ConversationUnreadItem | undefined,
): { readonly preview: string | null; readonly hasPreview: boolean; readonly unread: number } {
  if (!item) return { preview: null, hasPreview: false, unread: 0 };
  const unread = item.unreadCount > 0 ? item.unreadCount : 0;
  if (item.preview === null) {
    return { preview: NO_MESSAGES_PREVIEW, hasPreview: false, unread };
  }
  const excerpt = item.preview.excerpt.trim() || (item.preview.bodyOmitted ? BODY_OMITTED_PREVIEW : '');
  if (!excerpt) {
    return { preview: NO_MESSAGES_PREVIEW, hasPreview: false, unread };
  }
  const author = item.preview.fromDisplayName.trim();
  const preview = kind === 'group' && author ? `${author}：${excerpt}` : excerpt;
  return { preview, hasPreview: true, unread };
}

function directAvatarKey(person: boolean, stableId: string): AvatarKey {
  if (person) {
    const owner = stableId.startsWith('user:') ? stableId.slice('user:'.length) : stableId;
    return avatarKey({ kind: 'user', owner });
  }
  return avatarKey({ kind: 'agent', agentId: stableId });
}

function buildAvatar(
  kind: 'agent' | 'person' | 'group',
  stableId: string,
  key: AvatarKey,
  avatars: ReadonlyMap<AvatarKey, ResolvedAvatar> | undefined,
): RecentRowAvatar {
  const resolved = avatars?.get(key);
  return {
    kind,
    stableId,
    key,
    ...(resolved ? { image: resolved.image, look: resolved.look } : {}),
  };
}

/** Projects one recent row's avatar metadata onto the shared `Avatar` primitive subject. */
export function recentAvatarSubject(row: Pick<RecentRow, 'title' | 'avatar'>): AvatarSubject {
  if (row.avatar.kind === 'group') {
    return { kind: 'group', name: row.title, image: row.avatar.image ?? null, members: [] };
  }
  return {
    kind: row.avatar.kind,
    name: row.title,
    image: row.avatar.image ?? null,
    look: row.avatar.look !== undefined ? row.avatar.look : defaultMobeLook(row.avatar.stableId),
  };
}

function withDuplicatePeerSubtitles(rows: readonly RecentRow[]): RecentRow[] {
  const counts = new Map<string, number>();
  for (const row of rows) {
    if (row.kind !== 'direct' || row.hasPreview) continue;
    const peer = row.peer ?? row.avatar.stableId;
    counts.set(peer, (counts.get(peer) ?? 0) + 1);
  }
  return rows.map(row => {
    if (row.kind !== 'direct' || row.hasPreview) return row;
    const peer = row.peer ?? row.avatar.stableId;
    if ((counts.get(peer) ?? 0) < 2) return row;
    return { ...row, fallbackSubtitle: `对话 · ${row.conversationId.slice(-8)}` };
  });
}

/** Builds sorted recent conversation rows from directory heads, optional unread summaries, and optional avatars. */
export function recentRows(
  source: Pick<RecentsSource, 'targets' | 'sessions' | 'groups'>,
  enrichment?: RecentsEnrichment,
): RecentRow[] {
  const targets = new Map(source.targets.map(target => [target.id, target]));
  const rows = new Map<string, RecentRow>();
  for (const head of source.sessions) {
    const target = targets.get(head.peer);
    const person = head.peer.startsWith('user:');
    const stableId = target?.agentId ?? head.peer;
    const key = directAvatarKey(person, stableId);
    const summary = formatPreview('direct', enrichment?.unread?.get(head.documentId));
    const row: RecentRow = {
      conversationId: head.documentId,
      kind: 'direct',
      peer: head.peer,
      title: target?.displayName || head.peer,
      avatar: buildAvatar(person ? 'person' : 'agent', stableId, key, enrichment?.avatars),
      lastMessageAtMs: head.lastMessageAtMs,
      ...summary,
    };
    const known = rows.get(row.conversationId);
    if (!known || known.lastMessageAtMs < row.lastMessageAtMs) rows.set(row.conversationId, row);
  }
  for (const group of source.groups) {
    const known = rows.get(group.conversationId);
    if (known && known.lastMessageAtMs >= group.lastMessageAtMs) continue;
    const key = avatarKey({ kind: 'group', conversationId: group.conversationId });
    const summary = formatPreview('group', enrichment?.unread?.get(group.conversationId));
    rows.set(group.conversationId, {
      conversationId: group.conversationId,
      kind: 'group',
      title: group.title,
      avatar: buildAvatar('group', group.conversationId, key, enrichment?.avatars),
      lastMessageAtMs: group.lastMessageAtMs,
      ...summary,
    });
  }
  const sorted = [...rows.values()].sort((a, b) => b.lastMessageAtMs - a.lastMessageAtMs
    || a.conversationId.localeCompare(b.conversationId));
  return withDuplicatePeerSubtitles(sorted);
}

/** Projects the recent conversation source and optional enrichment onto the recents view model. */
export function recentsViewModel(
  source: RecentsSource | null,
  selectedId: string | null,
  now: number,
  enrichment?: RecentsEnrichment,
): RecentsViewModel {
  if (!source) return { status: 'unavailable', rows: [], selectedId, error: null, now };
  const rows = recentRows(source, enrichment);
  if (rows.length > 0) return { status: 'ready', rows, selectedId,
    error: source.groupsUnknown ? '会话列表可能不完整' : null, now };
  if (source.status === 'loading') return { status: 'loading', rows, selectedId, error: null, now };
  if (source.status === 'error') return { status: 'error', rows, selectedId, error: source.error ?? null, now };
  return { status: source.groupsUnknown ? 'unconfirmed' : 'empty', rows, selectedId, error: null, now };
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
