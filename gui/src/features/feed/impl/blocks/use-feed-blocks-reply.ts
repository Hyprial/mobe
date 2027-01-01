/**
 * Decision record (GUI rework P5, 2026-12-09; conversation recap blocks #746, 2026-12-13):
 * - A continuation goes through the composed group-post capability (`conversations.post`), passed in as a
 *   structural port so the feed never imports chat-channels.
 * - A plain comment replies to the live recap `blockId` in `conversationId`; a directed reply replies to the
 *   chosen reply `messageId`. Both share read state with the source conversation.
 * - Only group sources take a continuation until direct conversations accept `replyTo` over HTTP: a direct source
 *   shows no composer. A group source the user cannot post to shows 「只有来源群成员可以续写。」
 * - Threads and drafts are keyed by `feedBlockKey(item)` (`conversationId/blockId`).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { readNavigationValue, writeNavigationValue } from '../../../../lib/navigation-state';
import type { FeedBlockRef } from '../../../../state/routes';
import type { FeedBlocksApi } from './feed-blocks-api';
import { FEED_COPY } from './feed-blocks-outcomes';
import { feedBlockKey } from './feed-blocks-filter';
import type { FeedComposerViewModel, FeedItem, FeedReply, FeedRepliesViewModel } from './feed-blocks-view-model';

export interface FeedReplyIntent {
  readonly conversationId: string;
  readonly message: string;
  readonly feedBlockId: string;
  readonly operationKey?: string;
  readonly replyTo?: string;
}

export interface FeedReplyOutcome {
  readonly status: string;
  readonly operationKey?: string;
  readonly reason?: string;
  readonly notice?: string;
  readonly code?: string;
  readonly source?: string;
}

/** The composed group-post capability, seen structurally. */
export interface FeedReplyPort {
  post(intent: FeedReplyIntent): Promise<FeedReplyOutcome>;
}

export interface ReplyTarget {
  readonly messageId: string;
  readonly author: string;
}

interface ComposerState {
  readonly replyTo: ReplyTarget | null;
  readonly draft: string;
  readonly busy: boolean;
  readonly notice: string | null;
  readonly operationKey: string | null;
}

interface ThreadState {
  readonly block: FeedBlockRef;
  readonly status: 'loading' | 'ready' | 'error';
  readonly refused: boolean;
  readonly replies: readonly FeedReply[];
  readonly composer: ComposerState;
}

export interface FeedReplyDeps {
  readonly draftScope?: string;
  readonly feed: FeedBlocksApi | undefined;
  readonly post: FeedReplyPort | undefined;
  readonly toast: (message: string) => void;
  readonly notifyUnavailable: (subject: string, detail: { readonly source?: string; readonly code?: string }) => void;
  readonly onSent: (block: FeedBlockRef) => void;
}

export interface FeedReplyController {
  readonly threads: ReadonlyMap<string, ThreadState>;
  readonly repliesFor: (item: FeedItem, items: FeedRepliesViewModel['items']) => FeedRepliesViewModel | null;
  readonly allReplies: readonly FeedReply[];
  readonly toggle: (block: FeedBlockRef) => void;
  readonly retry: (blockKey: string) => void;
  readonly open: (block: FeedBlockRef, replyTo: ReplyTarget | null) => void;
  readonly replyTo: (blockKey: string, target: ReplyTarget | null) => void;
  readonly setDraft: (blockKey: string, text: string) => void;
  readonly submit: (target: FeedItem) => void;
}

const EMPTY_COMPOSER: ComposerState = { replyTo: null, draft: '', busy: false, notice: null, operationKey: null };
const REPLIES_LIMIT = 50;
const REPLY_OPERATION_KEYS = new Map<string, string>();

interface ReplyInFlight {
  readonly token: symbol;
  readonly message: string;
  readonly replyTo: ReplyTarget | null;
  operationKey: string | null;
}

const REPLY_IN_FLIGHT = new Map<string, ReplyInFlight>();
const REPLY_LISTENERS = new Map<string, Set<() => void>>();
const REPLY_UNCERTAIN_MESSAGES = new Map<string, string>();

function notifyReplyListeners(key: string): void {
  for (const listener of REPLY_LISTENERS.get(key) ?? []) listener();
}

function sameReplyTarget(left: ReplyTarget | null, right: ReplyTarget | null): boolean {
  return left?.messageId === right?.messageId && left?.author === right?.author;
}

export function sentToast(item: FeedItem): string {
  return `已续写到与 ${item.conversationTitle ?? item.author.displayName} 的对话`;
}

function composerFor(item: FeedItem, state: ComposerState, port: FeedReplyPort | undefined): FeedComposerViewModel | null {
  if (port === undefined || item.conversationKind !== 'group') return null;
  if (!item.canReply) return { mode: 'not-member' };
  return { mode: 'open', replyTo: state.replyTo, draft: state.draft, busy: state.busy, notice: state.notice };
}

function replyDrafts(scope?: string) {
  const memory = new Map<string, ComposerState>();
  const key = (id: string) => JSON.stringify(['feed-reply', scope, id]);
  const operationKey = (id: string) => JSON.stringify([scope, id]);
  return {
    begin(id: string, message: string, replyTo: ReplyTarget | null, operationKeyValue: string | null): symbol {
      const token = Symbol();
      REPLY_IN_FLIGHT.set(operationKey(id), { token, message, replyTo, operationKey: operationKeyValue });
      return token;
    },
    isCurrent(id: string, token: symbol, message: string, replyTo: ReplyTarget | null): boolean {
      const flight = REPLY_IN_FLIGHT.get(operationKey(id));
      return flight?.token === token && flight.message === message && sameReplyTarget(flight.replyTo, replyTo);
    },
    setOperation(id: string, token: symbol, value: string | null): boolean {
      const flight = REPLY_IN_FLIGHT.get(operationKey(id));
      if (!flight || flight.token !== token) return false;
      flight.operationKey = value;
      notifyReplyListeners(operationKey(id));
      return true;
    },
    clearInFlight(id: string, token: symbol): void {
      const key = operationKey(id);
      if (REPLY_IN_FLIGHT.get(key)?.token === token) {
        REPLY_IN_FLIGHT.delete(key);
        notifyReplyListeners(key);
      }
    },
    invalidate(id: string): void {
      REPLY_IN_FLIGHT.delete(operationKey(id));
    },
    subscribe(id: string, listener: () => void): () => void {
      const key = operationKey(id);
      const listeners = REPLY_LISTENERS.get(key) ?? new Set<() => void>();
      listeners.add(listener);
      REPLY_LISTENERS.set(key, listeners);
      return () => {
        listeners.delete(listener);
        if (listeners.size === 0) REPLY_LISTENERS.delete(key);
      };
    },
    save(id: string, value: ComposerState) {
      const keep = value.draft.length > 0 && !value.busy;
      if (keep) memory.set(id, value);
      else memory.delete(id);
      if (scope) {
        if (value.operationKey === null) {
          const previous = REPLY_OPERATION_KEYS.get(operationKey(id));
          REPLY_OPERATION_KEYS.delete(operationKey(id));
          if (previous !== undefined) REPLY_UNCERTAIN_MESSAGES.delete(previous);
        } else {
          REPLY_OPERATION_KEYS.set(operationKey(id), value.operationKey);
        }
      }
      if (!scope) return;
      writeNavigationValue(key(id), keep
        ? [value.draft, value.replyTo, value.notice !== null, value.operationKey]
        : undefined);
    },
    load(id: string): ComposerState {
      const flight = REPLY_IN_FLIGHT.get(operationKey(id));
      if (flight) {
        return {
          draft: flight.message,
          replyTo: flight.replyTo,
          busy: true,
          notice: null,
          operationKey: flight.operationKey,
        };
      }
      const saved = memory.get(id);
      if (saved) return saved;
      const pendingOperationKey = scope ? REPLY_OPERATION_KEYS.get(operationKey(id)) ?? null : null;
      if (!scope) return EMPTY_COMPOSER;
      const stored = readNavigationValue(key(id));
      if (!Array.isArray(stored)) return { ...EMPTY_COMPOSER, operationKey: pendingOperationKey };
      const [draft, replyTo, uncertain, storedOperationKey] = stored;
      if (typeof draft !== 'string' || (replyTo !== null && (typeof replyTo?.messageId !== 'string'
        || typeof replyTo?.author !== 'string'))) return { ...EMPTY_COMPOSER, operationKey: pendingOperationKey };
      const restoredOperationKey = pendingOperationKey ?? (typeof storedOperationKey === 'string' ? storedOperationKey : null);
      if (uncertain && restoredOperationKey !== null) REPLY_UNCERTAIN_MESSAGES.set(restoredOperationKey, draft);
      return { draft, replyTo, busy: false, notice: uncertain ? FEED_COPY.replyUnknown : null, operationKey: restoredOperationKey };
    },
  };
}

export function useFeedReply({ feed, post: port, toast, notifyUnavailable, onSent, draftScope }: FeedReplyDeps): FeedReplyController {
  const drafts = useMemo(() => replyDrafts(draftScope), [draftScope]);
  const [threads, setThreads] = useState<ReadonlyMap<string, ThreadState>>(new Map());
  const threadsRef = useRef(threads);
  threadsRef.current = threads;
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const update = useCallback((blockKey: string, change: (thread: ThreadState) => ThreadState | null) => {
    setThreads((current) => {
      const thread = current.get(blockKey);
      if (!thread) return current;
      const next = new Map(current);
      const changed = change(thread);
      if (changed === null) next.delete(blockKey);
      else next.set(blockKey, changed);
      return next;
    });
  }, []);

  useEffect(() => {
    const unsubscribers = [...threads.keys()].map((blockKey) => drafts.subscribe(blockKey, () => {
      const settled = drafts.load(blockKey);
      update(blockKey, (thread) => thread.composer.busy && !settled.busy
        ? { ...thread, composer: settled }
        : thread);
    }));
    return () => { for (const unsubscribe of unsubscribers) unsubscribe(); };
  }, [drafts, threads, update]);

  const load = useCallback(async (block: FeedBlockRef) => {
    if (!feed) return;
    const blockKey = feedBlockKey(block);
    const outcome = await feed.replies({ conversationId: block.conversationId, blockId: block.blockId, limit: REPLIES_LIMIT });
    if (!mounted.current) return;
    if (outcome.status === 'method-refused') {
      notifyUnavailable('评论', { source: outcome.source, code: outcome.code });
      update(blockKey, (thread) => ({ ...thread, status: 'error', refused: true }));
      return;
    }
    update(blockKey, (thread) => (outcome.status === 'ok'
      ? { ...thread, status: 'ready', replies: outcome.value.replies }
      : { ...thread, status: 'error' }));
  }, [feed, notifyUnavailable, update]);

  const open = useCallback((block: FeedBlockRef, replyTo: ReplyTarget | null) => {
    const blockKey = feedBlockKey(block);
    const existing = threadsRef.current.get(blockKey);
    const saved = drafts.load(blockKey);
    const nextComposer = existing
      ? {
        ...existing.composer,
        replyTo,
        operationKey: sameReplyTarget(existing.composer.replyTo, replyTo) ? existing.composer.operationKey : null,
        busy: sameReplyTarget(existing.composer.replyTo, replyTo) ? existing.composer.busy : false,
        notice: sameReplyTarget(existing.composer.replyTo, replyTo) ? existing.composer.notice : null,
      }
      : (() => {
        const nextReplyTo = replyTo ?? saved.replyTo;
        return {
          ...saved,
          replyTo: nextReplyTo,
          operationKey: sameReplyTarget(saved.replyTo, nextReplyTo) ? saved.operationKey : null,
          busy: sameReplyTarget(saved.replyTo, nextReplyTo) ? saved.busy : false,
          notice: sameReplyTarget(saved.replyTo, nextReplyTo) ? saved.notice : null,
        };
      })();
    if (!sameReplyTarget(saved.replyTo, nextComposer.replyTo)) drafts.invalidate(blockKey);
    drafts.save(blockKey, nextComposer);
    setThreads((current) => {
      const next = new Map(current);
      const thread = current.get(blockKey);
      next.set(blockKey, thread
        ? { ...thread, composer: nextComposer }
        : { block, status: 'loading', refused: false, replies: [], composer: nextComposer });
      return next;
    });
    if (!existing) void load(block);
  }, [drafts, load]);

  const toggle = useCallback((block: FeedBlockRef) => {
    const blockKey = feedBlockKey(block);
    if (threadsRef.current.get(blockKey)?.composer.busy) return;
    if (threadsRef.current.has(blockKey)) {
      update(blockKey, () => null);
      return;
    }
    open(block, null);
  }, [open, update]);

  const retry = useCallback((blockKey: string) => {
    const thread = threadsRef.current.get(blockKey);
    if (!thread || thread.status !== 'error' || thread.refused) return;
    update(blockKey, (current) => ({ ...current, status: 'loading' }));
    void load(thread.block);
  }, [load, update]);

  const replyTo = useCallback((blockKey: string, target: ReplyTarget | null) => {
    const composer = threadsRef.current.get(blockKey)?.composer;
    if (!composer || composer.busy) return;
    const unchanged = sameReplyTarget(composer.replyTo, target);
    if (!unchanged && composer.operationKey !== null) REPLY_UNCERTAIN_MESSAGES.delete(composer.operationKey);
    const next = {
      ...composer,
      replyTo: target,
      operationKey: unchanged ? composer.operationKey : null,
      notice: unchanged ? composer.notice : null,
    };
    drafts.save(blockKey, next);
    update(blockKey, (thread) => ({ ...thread, composer: next }));
  }, [drafts, update]);

  const setDraft = useCallback((blockKey: string, text: string) => {
    const composer = threadsRef.current.get(blockKey)?.composer;
    if (!composer || composer.busy) return;
    if (composer.draft !== text && composer.operationKey !== null) REPLY_UNCERTAIN_MESSAGES.delete(composer.operationKey);
    const changed = composer.draft !== text;
    const next = {
      ...composer,
      draft: text,
      operationKey: changed ? null : composer.operationKey,
      notice: changed ? null : composer.notice,
    };
    drafts.save(blockKey, next);
    update(blockKey, (thread) => ({ ...thread, composer: next }));
  }, [drafts, update]);

  const submit = useCallback((target: FeedItem) => {
    const block: FeedBlockRef = { conversationId: target.conversationId, blockId: target.blockId };
    const blockKey = feedBlockKey(block);
    const thread = threadsRef.current.get(blockKey);
    if (!port || !thread || thread.composer.busy || target.conversationKind !== 'group' || !target.canReply) return;
    const uncertainMessage = thread.composer.operationKey === null
      ? undefined
      : REPLY_UNCERTAIN_MESSAGES.get(thread.composer.operationKey);
    if (uncertainMessage !== undefined && uncertainMessage === thread.composer.draft) return;
    const message = thread.composer.draft;
    if (message.trim() === '') return;
    const replyToId = thread.composer.replyTo?.messageId ?? target.blockId;
    const operationKey = thread.composer.operationKey ?? undefined;
    if (operationKey === undefined && thread.composer.notice === FEED_COPY.replyUnknown) return;
    const flight = drafts.begin(blockKey, message, thread.composer.replyTo, operationKey ?? null);
    update(blockKey, (current) => ({ ...current, composer: { ...current.composer, busy: true, notice: null } }));
    drafts.save(blockKey, { ...thread.composer, notice: FEED_COPY.replyUnknown });
    void port.post({
      conversationId: target.conversationId,
      message,
      replyTo: replyToId,
      feedBlockId: target.blockId,
      ...(operationKey === undefined ? {} : { operationKey }),
    }).then((outcome) => {
      if (!drafts.isCurrent(blockKey, flight, message, thread.composer.replyTo)) return;
      const nextOperationKey = outcome.status === 'unknown'
        ? (outcome.operationKey ?? operationKey ?? null)
        : outcome.status === 'not-started' ? (operationKey ?? null) : null;
      if (outcome.status === 'unknown' && nextOperationKey !== null) {
        REPLY_UNCERTAIN_MESSAGES.set(nextOperationKey, message);
      } else if (nextOperationKey === null && operationKey !== undefined) {
        REPLY_UNCERTAIN_MESSAGES.delete(operationKey);
      }
      drafts.setOperation(blockKey, flight, nextOperationKey);
      if (drafts.load(blockKey).draft === message) {
        drafts.save(blockKey, outcome.status === 'accepted' ? EMPTY_COMPOSER : {
          ...thread.composer, notice: outcome.status === 'unknown' ? FEED_COPY.replyUnknown : null,
          operationKey: nextOperationKey,
        });
      }
      drafts.clearInFlight(blockKey, flight);
      if (!mounted.current) return;
      if (outcome.status === 'accepted') {
        update(blockKey, (current) => ({ ...current, composer: EMPTY_COMPOSER }));
        toast(sentToast(target));
        void load(block);
        onSent(block);
        return;
      }
      if (outcome.status === 'not-started' && outcome.reason === 'method-refused') {
        notifyUnavailable('续写', { source: outcome.source, code: outcome.code });
        update(blockKey, (current) => ({ ...current, composer: { ...current.composer, busy: false, operationKey: nextOperationKey } }));
        return;
      }
      const notice = outcome.status === 'unknown' ? FEED_COPY.replyUnknown : (outcome.notice ?? FEED_COPY.writeFailed);
      update(blockKey, (current) => ({
        ...current,
        composer: { ...current.composer, busy: false, notice, operationKey: nextOperationKey },
      }));
    });
  }, [drafts, load, notifyUnavailable, onSent, port, toast, update]);

  const repliesFor = useCallback((target: FeedItem, items: FeedRepliesViewModel['items']): FeedRepliesViewModel | null => {
    const thread = threads.get(feedBlockKey(target));
    if (!thread) return null;
    return {
      status: thread.status,
      items,
      composer: composerFor(target, thread.composer, port),
      errorText: thread.status === 'error' ? FEED_COPY.repliesFailed : null,
      retryable: thread.status === 'error' && !thread.refused,
    };
  }, [port, threads]);

  const allReplies = [...threads.values()].flatMap((thread) => thread.replies);

  return { threads, repliesFor, allReplies, toggle, retry, open, replyTo, setDraft, submit };
}
