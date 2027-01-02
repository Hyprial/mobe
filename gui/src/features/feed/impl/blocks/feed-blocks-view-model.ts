/**
 * Decision record (GUI rework P5, 2026-12-09; conversation recap blocks #746, 2026-12-13):
 * - Views receive `{ model, actions }` only. Everything a card shows is mapped here from the daemon's flat
 *   live-block `FeedItem`; there is no `postId` or `parent` continuation post.
 * - A card is a link only in the liked and saved lists (D13). Every visible feed item belongs to a readable
 *   conversation, so 「查看对话」 jumps straight to `(conversationId, blockId)`.
 * - Last-edited time (`editedAtMs`) renders alongside the publish time so readers know when a live recap block
 *   was updated while comments stay attached.
 * - Avatars map subject ids (`user:<owner>` or `a.<id>`) via `avatarKey` with `defaultMobeLook` fallback.
 */
import { defaultMobeLook, type AvatarSubject, type MobeLook } from '../../../../components/avatar';
import { avatarKey, type AvatarKey } from '../../../avatar';
import { feedBlockKey, type FeedHeader, type FeedList } from './feed-blocks-filter';

export interface FeedParty {
  readonly id: string;
  readonly kind: 'user' | 'agent';
  readonly displayName: string;
}

export interface FeedItem {
  readonly conversationId: string;
  readonly blockId: string;
  readonly ref: string;
  readonly conversationKind: 'group' | 'direct';
  readonly conversationTitle: string | null;
  readonly org: string | null;
  readonly author: FeedParty;
  readonly message: string;
  readonly sourceMessage: { readonly messageId: string; readonly authorName: string; readonly excerpt: string } | null;
  readonly tags: readonly string[];
  readonly createdAtMs: number;
  readonly editedAtMs: number | null;
  readonly publishedBy: FeedParty;
  readonly publishedAtMs: number;
  readonly publishedVersionMs: number;
  readonly canReply: boolean;
  readonly canUnpublish: boolean;
  readonly remoteOnly?: boolean;
  readonly likeCount: number;
  readonly liked: boolean;
  readonly saved: boolean;
  readonly replyCount: number;
  readonly unread: boolean;
}

export interface FeedReply {
  readonly messageId: string;
  readonly from: FeedParty;
  readonly message: string;
  readonly createdAtMs: number;
  readonly replyTo: { readonly messageId: string; readonly authorName: string; readonly excerpt: string } | null;
}

export interface FeedRelatedEvent {
  readonly eventId: string;
  readonly kind: 'reply' | 'mention';
  readonly from: FeedParty;
  readonly conversationId: string;
  readonly blockId: string;
  readonly blockExcerpt: string;
  readonly messageId: string;
  readonly excerpt: string;
  readonly atMs: number;
  readonly unread: boolean;
}

export interface FeedAvatar {
  readonly look: MobeLook | null;
  readonly image: string | null;
}

/** Loaded avatars keyed by the shared loader's key. */
export type FeedAvatars = ReadonlyMap<AvatarKey, FeedAvatar>;

export type FeedStatus = 'loading' | 'ready' | 'empty' | 'error' | 'unavailable';

export interface FeedReplyItemViewModel {
  readonly nested?: boolean;
  readonly messageId: string;
  readonly author: string;
  readonly avatar: AvatarSubject;
  readonly quote: string | null;
  readonly text: string;
}

export type FeedComposerViewModel =
  | {
    readonly mode: 'open';
    readonly replyTo: { readonly messageId: string; readonly author: string } | null;
    readonly draft: string;
    readonly busy: boolean;
    readonly notice: string | null;
  }
  | { readonly mode: 'not-member' };

export interface FeedRepliesViewModel {
  readonly status: 'loading' | 'ready' | 'error';
  readonly items: readonly FeedReplyItemViewModel[];
  readonly composer: FeedComposerViewModel | null;
  readonly errorText: string | null;
  readonly retryable: boolean;
}

export interface FeedCardViewModel {
  readonly blockKey: string;
  readonly conversationId: string;
  readonly blockId: string;
  readonly author: { readonly name: string; readonly avatar: AvatarSubject };
  readonly publishedBy: string;
  readonly publishedAtMs: number;
  readonly publishedVersionMs: number;
  readonly source: { readonly kind: 'group' | 'direct'; readonly title: string | null };
  readonly timeLabel: string;
  readonly editedLabel: string | null;
  readonly message: string;
  readonly sourceMessage: { readonly messageId: string; readonly authorName: string; readonly excerpt: string } | null;
  readonly tags: readonly string[];
  readonly unread: boolean;
  readonly canUnpublish: boolean;
  readonly remoteOnly?: boolean;
  readonly likeCount: number;
  readonly liked: boolean;
  readonly saved: boolean;
  readonly replyCount: number;
  readonly pending: { readonly like: boolean; readonly save: boolean; readonly unpublish: boolean };
  readonly asLink: boolean;
  readonly targeted: boolean;
  readonly replies: FeedRepliesViewModel | null;
}

export interface FeedRelatedItemViewModel {
  readonly eventId: string;
  readonly kind: 'reply' | 'mention';
  readonly actor: { readonly name: string; readonly avatar: AvatarSubject };
  readonly excerpt: string;
  readonly conversationId: string;
  readonly blockId: string;
  readonly blockExcerpt: string;
  readonly messageId: string;
  readonly timeLabel: string;
  readonly unread: boolean;
}

export interface FeedViewModel {
  readonly status: FeedStatus;
  readonly recovery?: 'syncing' | 'partial' | 'complete' | 'unpaired';
  readonly header: FeedHeader;
  readonly cards: readonly FeedCardViewModel[];
  readonly related: readonly FeedRelatedItemViewModel[];
  readonly focusBlockKey: string | null;
  readonly hasMore: boolean;
  readonly loadingMore: boolean;
  readonly shareDialog: { readonly blockKey: string; readonly link: string } | null;
  readonly copiedBlockKey: string | null;
  readonly errorText: string | null;
}

export interface FeedUnpublishConfirmation {
  readonly publishedAtMs: number;
  readonly publishedVersionMs: number;
}

export interface FeedActions {
  readonly onSelectList?: (list: FeedList) => void;
  readonly onOpenRelated?: (eventId: string) => void;
  readonly onRelatedVisible?: (eventId: string, visible: boolean) => void;
  readonly onTag?: (tag: string) => void;
  readonly onClearFilter?: () => void;
  readonly onOpenSource?: (blockKey: string) => void;
  readonly onOpenBlock?: (blockKey: string) => void;
  readonly onToggleLike?: (blockKey: string) => void;
  readonly onToggleSave?: (blockKey: string) => void;
  readonly onUnpublish?: (blockKey: string, confirmation?: FeedUnpublishConfirmation) => void;
  readonly onShare?: (blockKey: string) => void;
  readonly onCopyShareLink?: () => void;
  readonly onCloseShare?: () => void;
  readonly onToggleReplies?: (blockKey: string) => void;
  readonly onRetryReplies?: (blockKey: string) => void;
  readonly onReplyTo?: (blockKey: string, target: { readonly messageId: string; readonly author: string } | null) => void;
  readonly onDraftChange?: (blockKey: string, text: string) => void;
  readonly onSubmitReply?: (blockKey: string) => void;
  readonly onCardVisible?: (blockKey: string, visible: boolean) => void;
  readonly onLoadMore?: () => void;
  readonly onRetry?: () => void;
}

export interface CardContext {
  readonly list: FeedList;
  readonly nowMs: number;
  readonly avatars: FeedAvatars;
  readonly pending?: { readonly like: boolean; readonly save: boolean; readonly unpublish: boolean };
  readonly targeted?: boolean;
  readonly replies?: FeedRepliesViewModel | null;
}

const NO_PENDING = { like: false, save: false, unpublish: false } as const;

function pad(value: number): string {
  return String(value).padStart(2, '0');
}

function startOfDay(ms: number): number {
  const date = new Date(ms);
  date.setHours(0, 0, 0, 0);
  return date.getTime();
}

export function feedTimeLabel(atMs: number, nowMs: number): string {
  const date = new Date(atMs);
  const clock = `${pad(date.getHours())}:${pad(date.getMinutes())}`;
  const dayDiff = Math.round((startOfDay(nowMs) - startOfDay(atMs)) / 86_400_000);
  if (dayDiff <= 0) return clock;
  if (dayDiff === 1) return `昨天 ${clock}`;
  return `${date.getMonth() + 1}月${date.getDate()}日`;
}

/** The avatar kind of a daemon subject id, or null when it is neither a person nor an Agent. */
export function subjectKind(id: string): 'person' | 'agent' | null {
  if (id.startsWith('user:')) return 'person';
  if (id.startsWith('a.')) return 'agent';
  return null;
}

/** The shared loader's key for a daemon subject id, or null when it is neither a person nor an Agent. */
export function feedAvatarKey(id: string): AvatarKey | null {
  const kind = subjectKind(id);
  if (kind === 'person') return avatarKey({ kind: 'user', owner: id.slice('user:'.length) });
  if (kind === 'agent') return avatarKey({ kind: 'agent', agentId: id });
  return null;
}

export function avatarSubjectOf(subject: FeedParty, avatars: FeedAvatars): AvatarSubject {
  const kind = subjectKind(subject.id) ?? (subject.kind === 'agent' ? 'agent' : 'person');
  const key = feedAvatarKey(subject.id);
  const loaded = key === null ? undefined : avatars.get(key);
  return {
    kind,
    name: subject.displayName,
    look: loaded?.look ?? defaultMobeLook(subject.id),
    image: loaded?.image ?? null,
  };
}

/** Avatar keys of everyone shown on the page, without duplicates, for one avatar request. */
export function feedAvatarKeys(
  items: readonly FeedItem[],
  replies: readonly FeedReply[],
  related: readonly FeedRelatedEvent[],
): readonly AvatarKey[] {
  const keys = new Set<AvatarKey>();
  for (const id of [
    ...items.map((item) => item.author.id),
    ...replies.map((reply) => reply.from.id),
    ...related.map((event) => event.from.id),
  ]) {
    const key = feedAvatarKey(id);
    if (key !== null) keys.add(key);
  }
  return [...keys];
}

export function toCardViewModel(item: FeedItem, context: CardContext): FeedCardViewModel {
  return {
    blockKey: feedBlockKey(item),
    conversationId: item.conversationId,
    blockId: item.blockId,
    author: { name: item.author.displayName, avatar: avatarSubjectOf(item.author, context.avatars) },
    publishedBy: item.publishedBy.displayName,
    publishedAtMs: item.publishedAtMs,
    publishedVersionMs: item.publishedVersionMs,
    source: { kind: item.conversationKind, title: item.conversationTitle },
    timeLabel: feedTimeLabel(item.publishedAtMs, context.nowMs),
    editedLabel: item.editedAtMs !== null ? `编辑于 ${feedTimeLabel(item.editedAtMs, context.nowMs)}` : null,
    message: item.message,
    sourceMessage: item.sourceMessage,
    tags: item.tags,
    unread: item.unread,
    canUnpublish: item.canUnpublish,
    ...(item.remoteOnly ? { remoteOnly: true } : {}),
    likeCount: item.likeCount,
    liked: item.liked,
    saved: item.saved,
    replyCount: item.replyCount,
    pending: context.pending ?? NO_PENDING,
    asLink: context.list === 'liked' || context.list === 'saved',
    targeted: context.targeted ?? false,
    replies: item.remoteOnly ? null : context.replies ?? null,
  };
}

export function replyItems(replies: readonly FeedReply[], avatars: FeedAvatars): FeedReplyItemViewModel[] {
  const ids = new Set(replies.map(row => row.messageId));
  const children = new Map<string, FeedReply[]>();
  const roots: FeedReply[] = [];
  for (const reply of replies) {
    const parent = reply.replyTo?.messageId;
    if (!parent || !ids.has(parent)) {
      roots.push(reply);
      continue;
    }
    const bucket = children.get(parent) ?? [];
    bucket.push(reply);
    children.set(parent, bucket);
  }

  const result: FeedReplyItemViewModel[] = [];
  const seen = new Set<string>();
  for (const root of [...roots, ...replies]) {
    const stack = [root];
    while (stack.length) {
      const reply = stack.pop()!;
      if (seen.has(reply.messageId)) continue;
      seen.add(reply.messageId);
      result.push({ ...toReplyItem(reply, avatars), nested: reply !== root });
      const branch = children.get(reply.messageId);
      if (branch) stack.push(...branch.reverse());
    }
  }
  return result;
}

export function toReplyItem(reply: FeedReply, avatars: FeedAvatars): FeedReplyItemViewModel {
  return {
    messageId: reply.messageId,
    author: reply.from.displayName,
    avatar: avatarSubjectOf(reply.from, avatars),
    quote: reply.replyTo === null ? null : `${reply.replyTo.authorName}：${reply.replyTo.excerpt}`,
    text: reply.message,
  };
}

export function toRelatedItem(event: FeedRelatedEvent, nowMs: number, avatars: FeedAvatars): FeedRelatedItemViewModel {
  return {
    eventId: event.eventId,
    kind: event.kind,
    actor: { name: event.from.displayName, avatar: avatarSubjectOf(event.from, avatars) },
    excerpt: event.excerpt,
    conversationId: event.conversationId,
    blockId: event.blockId,
    blockExcerpt: event.blockExcerpt,
    messageId: event.messageId,
    timeLabel: feedTimeLabel(event.atMs, nowMs),
    unread: event.unread,
  };
}

export function bylineText(card: Pick<FeedCardViewModel, 'author' | 'source'>): string {
  return card.source.kind === 'group' ? `${card.author.name} 在 ${card.source.title ?? '对话'}` : card.author.name;
}

/** The phrase a related event row uses for its kind. */
export function relatedPhrase(kind: 'reply' | 'mention'): string {
  return kind === 'reply' ? '回复了你' : '提到了你';
}
