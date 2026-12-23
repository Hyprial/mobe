/**
 * Decision record (GUI rework P1, 2026-12-20; P1-plan §1.1, §1.18, §2.3, §2.7, §3.2 R5, §3.3 Q3, layer D):
 * - One row represents one conversation object. Direct heads are grouped by peer and group heads are grouped by
 *   their group id. A target without a conversation is not a recent object and gets no row.
 * - The newest conversation supplies the row's route id, preview, timestamp, title and avatar. `conversationIds`
 *   retains every conversation in the object, ordered newest first. Opening the route id exposes the other direct
 *   conversations through the existing chat tabs.
 * - Unread counts sum across the object's conversations. Preview text and unread counts come strictly from
 *   `conversations.unread.list`. Without that port (or for a conversation the port did not return), `preview` is
 *   null and that conversation contributes 0 unread. When an item has `preview: null`, the row shows 「还没有消息」;
 *   a group preview prefixes `名：`.
 * - `hasPreview` distinguishes a real message excerpt from the empty-conversation placeholder so search only
 *   matches real previews.
 * - Avatars resolve through `features/avatar` keys (`avatarKey`); without resolved data, rows fall back cleanly
 *   to `defaultMobeLook` on their stable id.
 */
import { defaultMobeLook, type AvatarSubject, type MobeLook } from '../../../../components/avatar';
import { avatarKey, type AvatarKey, type ResolvedAvatar } from '../../../avatar';
import { directNames, type ConversationHead, type DirectoryListing, type GroupHead } from '../../../chat-channels';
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
  readonly objectId: string;
  readonly conversationId: string;
  readonly conversationIds: readonly string[];
  readonly kind: 'direct' | 'group';
  readonly title: string;
  readonly avatar: RecentRowAvatar;
  readonly lastMessageAtMs: number;
  readonly preview: string | null;
  readonly hasPreview: boolean;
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
  readonly listing?: DirectoryListing;
  readonly sessions: readonly ConversationHead[];
  readonly groups: readonly GroupHead[];
  readonly groupsUnknown?: boolean;
}

export interface RecentsEnrichment {
  readonly names?: ReadonlyMap<string, string>;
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

/** Merges one conversation into the row for its object, keeping newest metadata and summed unread counts. */
function mergeRecentRow(rows: Map<string, RecentRow>, row: RecentRow): void {
  const key = `${row.kind}:${row.objectId}`;
  const known = rows.get(key);
  if (!known) {
    rows.set(key, row);
    return;
  }
  const hasConversation = known.conversationIds.includes(row.conversationId);
  const isNewer = row.lastMessageAtMs > known.lastMessageAtMs
    || (row.lastMessageAtMs === known.lastMessageAtMs && row.conversationId.localeCompare(known.conversationId) < 0);
  const conversationIds = hasConversation
    ? known.conversationIds
    : isNewer ? [row.conversationId, ...known.conversationIds] : [...known.conversationIds, row.conversationId];
  rows.set(key, {
    ...(isNewer ? row : known),
    conversationIds,
    unread: hasConversation ? (isNewer ? row.unread : known.unread) : known.unread + row.unread,
  });
}

/** Builds sorted recent object rows from directory heads, optional unread summaries, and optional avatars. */
export function recentRows(
  source: Pick<RecentsSource, 'targets' | 'listing' | 'sessions' | 'groups'>,
  enrichment?: RecentsEnrichment,
): RecentRow[] {
  const targets = new Map(source.targets.map(target => [target.id, target]));
  const names = directNames(source.sessions.map(head => head.peer), source.targets, source.listing, enrichment?.names);
  const rows = new Map<string, RecentRow>();
  for (const head of source.sessions) {
    const target = targets.get(head.peer);
    const person = head.peer.startsWith('user:');
    const stableId = target?.agentId ?? head.peer;
    const key = directAvatarKey(person, stableId);
    const summary = formatPreview('direct', enrichment?.unread?.get(head.documentId));
    mergeRecentRow(rows, {
      objectId: head.peer,
      conversationId: head.documentId,
      conversationIds: [head.documentId],
      kind: 'direct',
      title: names.get(head.peer)!.title,
      avatar: buildAvatar(person ? 'person' : 'agent', stableId, key, enrichment?.avatars),
      lastMessageAtMs: head.lastMessageAtMs,
      ...summary,
    });
  }
  for (const group of source.groups) {
    const key = avatarKey({ kind: 'group', conversationId: group.conversationId });
    const summary = formatPreview('group', enrichment?.unread?.get(group.conversationId));
    mergeRecentRow(rows, {
      objectId: group.conversationId,
      conversationId: group.conversationId,
      conversationIds: [group.conversationId],
      kind: 'group',
      title: group.title,
      avatar: buildAvatar('group', group.conversationId, key, enrichment?.avatars),
      lastMessageAtMs: group.lastMessageAtMs,
      ...summary,
    });
  }
  return [...rows.values()].sort((a, b) => b.lastMessageAtMs - a.lastMessageAtMs
    || a.conversationId.localeCompare(b.conversationId));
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
