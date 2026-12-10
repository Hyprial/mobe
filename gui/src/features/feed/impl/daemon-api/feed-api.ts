/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §3, C-methods §2.0/§2.3, contract at intg 30475dc1d7):
 * - The only place that names `feed.*`. Every call first asks `accessRefusal`; a refused method is answered as
 *   `method-refused` without dispatch, which is also what a real daemon without the method gives
 *   (`METHOD_NOT_FOUND`, `DECLARED_ONLY`) until W4 implements it.
 * - The organisation parameter is `org` and is omitted when no organisation is being viewed. `feed.ref.resolve`
 *   takes only `ref`.
 * - Target-value writes (`feed.like.set`, `feed.save.set`, `feed.read`) carry no key; after an unknown result the
 *   caller reads the state again. `feed.publish` carries an `idempotencyKey` (43 base64url characters, memory
 *   only); after an unknown result `confirm()` sends the same key once more when the person asks, and the
 *   daemon's `replayed: true` answer counts as accepted. Nothing is resent automatically.
 * - A publish is accepted only when the answer echoes the key as `operationId` and carries a post; anything else
 *   is unknown, so the GUI never claims an unverified share. `alreadyPublished` is a success carrying the
 *   existing post.
 */
import { accessRefusal, type MethodAccess } from '../../../../client';
import type {
  FeedGetResult,
  FeedLikeSetResult,
  FeedListParams,
  FeedListResult,
  FeedReadParams,
  FeedReadResult,
  FeedRefResolveResult,
  FeedRelatedListParams,
  FeedRelatedListResult,
  FeedRepliesListParams,
  FeedRepliesListResult,
  FeedSaveSetResult,
  FeedStatusResult,
} from '../../../../client/generated/types';
import type { GeneratedClient } from '../../../../client/generated';
import type { FeedPost } from '../model/feed-view-model';
import { readFailure, writeFailure, type FeedReadOutcome, type FeedWriteOutcome } from './feed-outcomes';

export interface FeedPublishIntent {
  readonly conversationId: string;
  readonly recapId: string;
  readonly org?: string | null;
}

export const FEED_PUBLISH_COPY = {
  unknown: '分享结果未知；请点「重新确认」核对是否已分享。',
  keyFailed: '无法生成分享操作键，分享未开始。',
  refused: 'daemon 明确拒绝了本次分享。',
  refusals: {
    RECAP_SUPERSEDED: '这张小结已更新，请使用最新成果。',
    ORG_SPACE_NOT_JOINED: '这个组织的动态空间尚未就绪，暂时无法分享。',
    RECAP_NOT_FOUND: '这张小结已不存在，本次未分享。',
    CONVERSATION_NOT_FOUND: '这个对话已不存在，本次未分享。',
    CONVERSATION_NOT_MEMBER: '你已不在这个对话里，本次未分享。',
    INVALID_ARGUMENT: '分享参数无效，本次未分享。',
  } as Readonly<Record<string, string>>,
} as const;

export type FeedPublishOutcome =
  | {
    readonly status: 'accepted';
    readonly post: FeedPost;
    readonly alreadyPublished: boolean;
    readonly replayed: boolean;
  }
  | { readonly status: 'refused'; readonly code: string; readonly notice: string }
  | { readonly status: 'unknown'; readonly notice: string; readonly confirm: () => Promise<FeedPublishOutcome> }
  | { readonly status: 'not-started'; readonly code: string | null; readonly notice: string }
  | { readonly status: 'method-refused'; readonly code: string; readonly source: string };

export interface FeedApi {
  readonly list: (params: FeedListParams) => Promise<FeedReadOutcome<FeedListResult>>;
  readonly get: (postId: string, org: string | null) => Promise<FeedReadOutcome<FeedGetResult>>;
  readonly setLiked: (postId: string, liked: boolean) => Promise<FeedWriteOutcome<FeedLikeSetResult>>;
  readonly setSaved: (postId: string, saved: boolean) => Promise<FeedWriteOutcome<FeedSaveSetResult>>;
  readonly markRead: (ids: FeedReadParams) => Promise<FeedWriteOutcome<FeedReadResult>>;
  readonly status: (org: string | null) => Promise<FeedReadOutcome<FeedStatusResult>>;
  readonly related: (params: FeedRelatedListParams) => Promise<FeedReadOutcome<FeedRelatedListResult>>;
  readonly replies: (params: FeedRepliesListParams) => Promise<FeedReadOutcome<FeedRepliesListResult>>;
  readonly resolveRef: (ref: string) => Promise<FeedReadOutcome<FeedRefResolveResult>>;
  readonly publish: (intent: FeedPublishIntent) => Promise<FeedPublishOutcome>;
}

export interface FeedApiOptions {
  readonly access?: MethodAccess;
  readonly randomBytes?: (count: number) => Uint8Array;
}

type FeedClient = Partial<Pick<GeneratedClient, 'feed'>>;

const KEY_PATTERN = /^[A-Za-z0-9_-]{43}$/;

function newKey(randomBytes: (count: number) => Uint8Array): string {
  const bytes = randomBytes(32);
  if (!(bytes instanceof Uint8Array) || bytes.length !== 32) throw new Error('invalid random source');
  let binary = '';
  for (const byte of bytes) binary += String.fromCharCode(byte);
  const key = btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  if (!KEY_PATTERN.test(key)) throw new Error('invalid operation key');
  return key;
}

function orgParam(org: string | null | undefined): { readonly org?: string } {
  return org ? { org } : {};
}

function isObject(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

export function createFeedApiFromClient(client: FeedClient, options: FeedApiOptions = {}): FeedApi {
  const randomBytes = options.randomBytes
    ?? ((count: number) => globalThis.crypto.getRandomValues(new Uint8Array(count)));
  const refused = (method: string, params?: unknown) => {
    const refusal = accessRefusal(options.access, method, params);
    if (refusal !== null) return { status: 'method-refused' as const, code: refusal.code, source: method };
    if (!client.feed) return { status: 'method-refused' as const, code: 'GUI_CAPABILITY_UNAVAILABLE', source: method };
    return null;
  };

  async function read<T>(method: string, params: unknown, call: (feed: GeneratedClient['feed']) => Promise<T>): Promise<FeedReadOutcome<T>> {
    const refusal = refused(method, params);
    if (refusal !== null) return refusal;
    try {
      return { status: 'ok', value: await call(client.feed as GeneratedClient['feed']) };
    } catch (error) {
      return readFailure<T>(error, method);
    }
  }

  async function write<T>(method: string, params: unknown, call: (feed: GeneratedClient['feed']) => Promise<T>): Promise<FeedWriteOutcome<T>> {
    const refusal = refused(method, params);
    if (refusal !== null) return refusal;
    try {
      return { status: 'accepted', value: await call(client.feed as GeneratedClient['feed']) };
    } catch (error) {
      return writeFailure<T>(error, method);
    }
  }

  async function sendPublish(params: { conversationId: string; recapId: string; org?: string; idempotencyKey: string }): Promise<FeedPublishOutcome> {
    const outcome = await write('feed.publish', params, (feed) => feed.publish(params));
    switch (outcome.status) {
      case 'accepted': {
        const value = outcome.value;
        if (!isObject(value) || value.operationId !== params.idempotencyKey || !isObject(value.post)
          || typeof value.post.postId !== 'string') {
          return unknownPublish(params);
        }
        return {
          status: 'accepted',
          post: value.post,
          alreadyPublished: value.alreadyPublished === true,
          replayed: value.replayed === true,
        };
      }
      case 'refused':
        return {
          status: 'refused',
          code: outcome.code,
          notice: FEED_PUBLISH_COPY.refusals[outcome.code] ?? FEED_PUBLISH_COPY.refused,
        };
      case 'unknown':
        return unknownPublish(params);
      case 'not-started':
        return { status: 'not-started', code: outcome.code, notice: `分享未开始：${outcome.code ?? '未知原因'}。` };
      default:
        return outcome;
    }
  }

  function unknownPublish(params: { conversationId: string; recapId: string; org?: string; idempotencyKey: string }): FeedPublishOutcome {
    return { status: 'unknown', notice: FEED_PUBLISH_COPY.unknown, confirm: () => sendPublish(params) };
  }

  return {
    list: (params) => read('feed.list', params, (feed) => feed.list(params)),
    get: (postId, org) => {
      const params = { postId, ...orgParam(org) };
      return read('feed.get', params, (feed) => feed.get(params));
    },
    setLiked: (postId, liked) => write('feed.like.set', { postId, liked }, (feed) => feed.like.set({ postId, liked })),
    setSaved: (postId, saved) => write('feed.save.set', { postId, saved }, (feed) => feed.save.set({ postId, saved })),
    markRead: (ids) => write('feed.read', ids, (feed) => feed.read(ids)),
    status: (org) => {
      const params = orgParam(org);
      return read('feed.status', params, (feed) => feed.status(params));
    },
    related: (params) => read('feed.related.list', params, (feed) => feed.related.list(params)),
    replies: (params) => read('feed.replies.list', params, (feed) => feed.replies.list(params)),
    resolveRef: (ref) => read('feed.ref.resolve', { ref }, (feed) => feed.ref.resolve({ ref })),
    async publish(intent) {
      const early = refused('feed.publish', intent);
      if (early !== null) return early;
      let idempotencyKey: string;
      try {
        idempotencyKey = newKey(randomBytes);
      } catch {
        return { status: 'not-started', code: null, notice: FEED_PUBLISH_COPY.keyFailed };
      }
      return sendPublish({
        conversationId: intent.conversationId,
        recapId: intent.recapId,
        ...orgParam(intent.org),
        idempotencyKey,
      });
    },
  };
}
