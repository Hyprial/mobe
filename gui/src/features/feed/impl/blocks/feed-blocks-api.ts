/**
 * Decision record (conversation recap blocks #746, 2026-12-13):
 * - The only place that names `feed.*`. Every call first checks `accessRefusal`; a refused method returns
 *   `method-refused` without dispatch.
 * - All block-scoped operations (`feed.blocks.get`, `feed.blocks.like.set`, `feed.blocks.save.set`, `feed.blocks.replies.list`,
 *   `feed.blocks.publish`, `feed.blocks.read`) address live conversation blocks by `(conversationId, blockId)`.
 * - `feed.blocks.publish`, `feed.blocks.like.set`, `feed.blocks.save.set`, and `feed.blocks.read` are target-value writes with no
 *   `idempotencyKey`; after an unknown answer the caller reads live state again and never resends automatically.
 */
import { accessRefusal, type MethodAccess } from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';
import type { FeedBlocksRecoverParams, FeedBlocksRecoverResult } from '../../../../client/generated/types';
import type { FeedBlockRef } from '../../../../state/routes';
import type { FeedItem, FeedParty, FeedRelatedEvent, FeedReply } from './feed-blocks-view-model';
import { readFailure, writeFailure, type FeedReadOutcome, type FeedWriteOutcome } from './feed-blocks-outcomes';

export interface FeedListQuery {
  readonly org?: string;
  readonly list?: 'all' | 'liked' | 'saved';
  readonly tag?: string;
  readonly conversationId?: string;
  readonly cursor?: string;
  readonly limit?: number;
}

export interface FeedListPage {
  readonly items: readonly FeedItem[];
  readonly total: number;
  readonly nextCursor: string | null;
}

export interface FeedGetAnswer {
  readonly item: FeedItem;
}

export interface FeedLikeAnswer {
  readonly conversationId: string;
  readonly blockId: string;
  readonly liked: boolean;
  readonly likeCount: number;
}

export interface FeedSaveAnswer {
  readonly conversationId: string;
  readonly blockId: string;
  readonly saved: boolean;
}

export interface FeedReadAnswer {
  readonly cleared: readonly FeedBlockRef[];
}

export interface FeedStatusAnswer {
  readonly relatedUnread: number;
  readonly hasUnreadPosts: boolean;
}

export interface FeedRelatedQuery {
  readonly org?: string;
  readonly cursor?: string;
  readonly limit?: number;
}

export interface FeedRelatedPage {
  readonly items: readonly FeedRelatedEvent[];
  readonly nextCursor: string | null;
}

export interface FeedRepliesQuery {
  readonly conversationId: string;
  readonly blockId: string;
  readonly cursor?: string;
  readonly limit?: number;
}

export interface FeedRepliesPage {
  readonly replies: readonly FeedReply[];
  readonly nextCursor: string | null;
}

export interface FeedResolveAnswer {
  readonly conversationId: string;
  readonly blockId: string;
  readonly org: string | null;
}

export interface FeedPublishRequest {
  readonly conversationId: string;
  readonly blockId: string;
  readonly published: boolean;
  readonly expectedMessage?: string;
  readonly expectedTags?: readonly string[];
  readonly expectedEditedAtMs?: number | null;
  readonly expectedPublishedAtMs?: number | null;
  readonly expectedPublishedVersionMs?: number | null;
  readonly expectedOperationKey?: string;
  readonly publicationOperationKey?: string;
  readonly confirmOnly?: boolean;
}

export interface FeedPublishAnswer {
  readonly conversationId: string;
  readonly blockId: string;
  readonly published: boolean;
  readonly publishedBy: FeedParty | null;
  readonly publishedAtMs: number | null;
  readonly publishedVersionMs: number | null;
  readonly operationConfirmed?: boolean;
}

export type RecoveryState = FeedBlocksRecoverResult['state'];

export interface RecoveryPage {
  readonly items: readonly FeedItem[];
  readonly nextCursor: string | null;
  readonly total: number | null;
  readonly state: RecoveryState;
  readonly ticket: string;
}

export interface FeedBlocksApi {
  readonly recover?: (params: FeedBlocksRecoverParams) => Promise<FeedReadOutcome<RecoveryPage>>;
  readonly list: (params: FeedListQuery) => Promise<FeedReadOutcome<FeedListPage>>;
  readonly get: (block: FeedBlockRef, org: string | null) => Promise<FeedReadOutcome<FeedGetAnswer>>;
  readonly setLiked: (block: FeedBlockRef, liked: boolean) => Promise<FeedWriteOutcome<FeedLikeAnswer>>;
  readonly setSaved: (block: FeedBlockRef, saved: boolean) => Promise<FeedWriteOutcome<FeedSaveAnswer>>;
  readonly markRead: (items: readonly FeedBlockRef[]) => Promise<FeedWriteOutcome<FeedReadAnswer>>;
  readonly status: (org: string | null) => Promise<FeedReadOutcome<FeedStatusAnswer>>;
  readonly related: (params: FeedRelatedQuery) => Promise<FeedReadOutcome<FeedRelatedPage>>;
  readonly replies: (params: FeedRepliesQuery) => Promise<FeedReadOutcome<FeedRepliesPage>>;
  readonly resolveRef: (ref: string) => Promise<FeedReadOutcome<FeedResolveAnswer>>;
  readonly setPublished: (params: FeedPublishRequest) => Promise<FeedWriteOutcome<FeedPublishAnswer>>;
}

export interface FeedBlocksApiOptions {
  readonly access?: MethodAccess;
}

type FeedClient = Partial<Pick<GeneratedClient, 'feed'>>;

function orgParam(org: string | null | undefined): { readonly org?: string } {
  return org ? { org } : {};
}

export function createFeedBlocksApiFromClient(client: FeedClient, options: FeedBlocksApiOptions = {}): FeedBlocksApi {
  const refused = (method: string, params?: unknown) => {
    const refusal = accessRefusal(options.access, method, params);
    if (refusal !== null) return { status: 'method-refused' as const, code: refusal.code, source: method };
    if (!client.feed?.blocks) return { status: 'method-refused' as const, code: 'GUI_CAPABILITY_UNAVAILABLE', source: method };
    return null;
  };

  async function read<T>(method: string, params: unknown, call: (feed: GeneratedClient['feed']['blocks']) => Promise<T>): Promise<FeedReadOutcome<T>> {
    const refusal = refused(method, params);
    if (refusal !== null) return refusal;
    try {
      return { status: 'ok', value: await call(client.feed!.blocks) };
    } catch (error) {
      return readFailure<T>(error, method);
    }
  }

  async function write<T>(method: string, params: unknown, call: (feed: GeneratedClient['feed']['blocks']) => Promise<T>): Promise<FeedWriteOutcome<T>> {
    const refusal = refused(method, params);
    if (refusal !== null) return refusal;
    try {
      return { status: 'accepted', value: await call(client.feed!.blocks) };
    } catch (error) {
      return writeFailure<T>(error, method);
    }
  }

  const canRecover = typeof client.feed?.blocks.recover === 'function'
    && options.access?.('feed.blocks.recover', {})?.available === true;

  return {
    ...(canRecover ? {
      recover: (params: FeedBlocksRecoverParams) => read<RecoveryPage>('feed.blocks.recover', params, async (feed) => {
        const page = await feed.recover(params);
        return {
          ...page,
          items: page.items.map((item) => ({
            ...item,
            canReply: !item.remoteOnly && item.canReply,
            canUnpublish: !item.remoteOnly && item.canUnpublish,
            unread: !item.remoteOnly && Boolean(item.unread),
            liked: Boolean(item.liked),
            saved: Boolean(item.saved),
            likeCount: item.likeCount ?? 0,
            replyCount: item.replyCount ?? 0,
          })),
        };
      }),
    } : {}),
    list: (params) => read('feed.blocks.list', params, (feed) => feed.list(params)),
    get: (block, org) => {
      const params = { conversationId: block.conversationId, blockId: block.blockId, ...orgParam(org) };
      return read('feed.blocks.get', params, (feed) => feed.get(params));
    },
    setLiked: (block, liked) => {
      const params = { conversationId: block.conversationId, blockId: block.blockId, liked };
      return write('feed.blocks.like.set', params, (feed) => feed.like.set(params));
    },
    setSaved: (block, saved) => {
      const params = { conversationId: block.conversationId, blockId: block.blockId, saved };
      return write('feed.blocks.save.set', params, (feed) => feed.save.set(params));
    },
    markRead: (items) => {
      const params = { items: items.map(({ conversationId, blockId }) => ({ conversationId, blockId })) };
      return write('feed.blocks.read', params, (feed) => feed.read(params));
    },
    status: (org) => {
      const params = orgParam(org);
      return read('feed.blocks.status', params, (feed) => feed.status(params));
    },
    related: (params) => read('feed.blocks.related.list', params, (feed) => feed.related.list(params)),
    replies: (params) => read('feed.blocks.replies.list', params, (feed) => feed.replies.list(params)),
    resolveRef: (ref) => read('feed.blocks.ref.resolve', { ref }, (feed) => feed.ref.resolve({ ref })),
    setPublished: (params) => write('feed.blocks.publish', params, (feed) => {
      const { expectedTags, ...rest } = params;
      return feed.publish({ ...rest, ...(expectedTags ? { expectedTags: [...expectedTags] } : {}) });
    }),
  };
}
