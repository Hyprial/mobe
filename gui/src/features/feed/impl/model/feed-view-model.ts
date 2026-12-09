/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.3–§1.5, §2 view-model types, §3 avatars):
 * - Views receive `{ model, actions }` only. Everything a card shows is mapped here from the daemon's post; the
 *   ids a view does not show (conversation, recap message, ref) stay with the controller.
 * - A card is a link only in the liked and saved lists (D13); 「查看对话」 needs `source.openable`.
 * - Avatars: the daemon's post carries no avatar. Publisher, replier and related actor are mapped by subject id
 *   (`user:<owner>` is a person, `a.<id>` an Agent) to the shared loader's key, built only with `avatarKey`
 *   (P2 `features/avatar`); other prefixes get no key. A look or image from the loader wins; a key the map lacks
 *   falls back on `defaultMobeLook(<subject id>)` with no image, the loader's own fallback.
 * - The reply draft lives in the controller, so a sent reply clears it and a blank or unknown one keeps it.
 * - Times: today as `HH:MM`, yesterday as 「昨天 HH:MM」, earlier as 「M月D日」, all in local time.
 */
import { defaultMobeLook, type AvatarSubject, type MobeLook } from '../../../../components/avatar';
import { avatarKey, type AvatarKey } from '../../../avatar';
import type {
  FeedListResult,
  FeedRelatedListResult,
  FeedRepliesListResult,
} from '../../../../client/generated/types';
import type { FeedHeader, FeedList } from './feed-filter';

export type FeedPost = FeedListResult['posts'][number];
export type FeedRelatedEvent = FeedRelatedListResult['items'][number];
export type FeedReply = FeedRepliesListResult['replies'][number];
export type FeedSubject = FeedPost['publisher'];

export interface FeedAvatar {
  readonly look: MobeLook | null;
  readonly image: string | null;
}

/** Loaded avatars keyed by the shared loader's key. */
export type FeedAvatars = ReadonlyMap<AvatarKey, FeedAvatar>;

export type FeedStatus = 'loading' | 'ready' | 'empty' | 'error' | 'unavailable';

export interface FeedReplyItemViewModel {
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
  readonly postId: string;
  readonly publisher: { readonly name: string; readonly avatar: AvatarSubject };
  readonly source: { readonly kind: 'group' | 'direct'; readonly title: string | null; readonly openable: boolean };
  readonly timeLabel: string;
  readonly summary: string;
  readonly tags: readonly string[];
  readonly parent: { readonly postId: string; readonly summary: string } | null;
  readonly unread: boolean;
  readonly likeCount: number;
  readonly liked: boolean;
  readonly saved: boolean;
  readonly replyCount: number;
  readonly pending: { readonly like: boolean; readonly save: boolean };
  readonly asLink: boolean;
  readonly targeted: boolean;
  readonly replies: FeedRepliesViewModel | null;
}

export interface FeedRelatedItemViewModel {
  readonly eventId: string;
  readonly kind: 'reply' | 'mention';
  readonly actor: { readonly name: string; readonly avatar: AvatarSubject };
  readonly excerpt: string;
  readonly post: { readonly postId: string; readonly summary: string };
  readonly messageId: string;
  readonly timeLabel: string;
  readonly unread: boolean;
}

export interface FeedViewModel {
  readonly status: FeedStatus;
  readonly header: FeedHeader;
  readonly cards: readonly FeedCardViewModel[];
  readonly related: readonly FeedRelatedItemViewModel[];
  readonly focusPostId: string | null;
  readonly hasMore: boolean;
  readonly loadingMore: boolean;
  readonly shareDialog: { readonly postId: string; readonly link: string } | null;
  readonly copiedPostId: string | null;
  readonly errorText: string | null;
}

export interface FeedActions {
  readonly onSelectList?: (list: FeedList) => void;
  readonly onOpenRelated?: (eventId: string) => void;
  readonly onRelatedVisible?: (eventId: string, visible: boolean) => void;
  readonly onTag?: (tag: string) => void;
  readonly onClearFilter?: () => void;
  readonly onOpenSource?: (postId: string) => void;
  readonly onOpenPost?: (postId: string) => void;
  readonly onOpenParent?: (postId: string) => void;
  readonly onToggleLike?: (postId: string) => void;
  readonly onToggleSave?: (postId: string) => void;
  readonly onShare?: (postId: string) => void;
  readonly onCopyShareLink?: () => void;
  readonly onCloseShare?: () => void;
  readonly onToggleReplies?: (postId: string) => void;
  readonly onRetryReplies?: (postId: string) => void;
  readonly onReplyTo?: (postId: string, target: { readonly messageId: string; readonly author: string } | null) => void;
  readonly onDraftChange?: (postId: string, text: string) => void;
  readonly onSubmitReply?: (postId: string) => void;
  readonly onCardVisible?: (postId: string, visible: boolean) => void;
  readonly onLoadMore?: () => void;
  readonly onRetry?: () => void;
}

export interface CardContext {
  readonly list: FeedList;
  readonly nowMs: number;
  readonly avatars: FeedAvatars;
  readonly pending?: { readonly like: boolean; readonly save: boolean };
  readonly targeted?: boolean;
  readonly replies?: FeedRepliesViewModel | null;
}

const NO_PENDING = { like: false, save: false } as const;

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

export function avatarSubjectOf(subject: FeedSubject, avatars: FeedAvatars): AvatarSubject {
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
  posts: readonly FeedPost[],
  replies: readonly FeedReply[],
  related: readonly FeedRelatedEvent[],
): readonly AvatarKey[] {
  const keys = new Set<AvatarKey>();
  for (const id of [
    ...posts.map((post) => post.publisher.id),
    ...replies.map((reply) => reply.from.id),
    ...related.map((event) => event.from.id),
  ]) {
    const key = feedAvatarKey(id);
    if (key !== null) keys.add(key);
  }
  return [...keys];
}

export function toCardViewModel(post: FeedPost, context: CardContext): FeedCardViewModel {
  return {
    postId: post.postId,
    publisher: { name: post.publisher.displayName, avatar: avatarSubjectOf(post.publisher, context.avatars) },
    source: { kind: post.source.kind, title: post.source.title, openable: post.source.openable },
    timeLabel: feedTimeLabel(post.createdAtMs, context.nowMs),
    summary: post.summary,
    tags: post.tags,
    parent: post.parent,
    unread: post.unread,
    likeCount: post.likeCount,
    liked: post.liked,
    saved: post.saved,
    replyCount: post.replyCount,
    pending: context.pending ?? NO_PENDING,
    asLink: context.list === 'liked' || context.list === 'saved',
    targeted: context.targeted ?? false,
    replies: context.replies ?? null,
  };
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
    post: event.post,
    messageId: event.messageId,
    timeLabel: feedTimeLabel(event.atMs, nowMs),
    unread: event.unread,
  };
}

/** The one sentence the byline reads as: 「X 在 Y」 for a group source, the publisher alone for a direct one. */
export function bylineText(card: Pick<FeedCardViewModel, 'publisher' | 'source'>): string {
  return card.source.kind === 'group' ? `${card.publisher.name} 在 ${card.source.title ?? '对话'}` : card.publisher.name;
}

/** The phrase a related event row uses for its kind. */
export function relatedPhrase(kind: 'reply' | 'mention'): string {
  return kind === 'reply' ? '回复了你' : '提到了你';
}
