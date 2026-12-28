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
  readonly replyTo?: string;
}

export interface FeedReplyOutcome {
  readonly operationKey?: string;
  readonly status: string;
  readonly reason?: string;
  readonly notice?: string;
  readonly code?: string;
  readonly source?: string;
}

/** The composed group-post capability, seen structurally. */
export interface FeedReplyPort {
  post(intent: FeedReplyIntent, attempt?: { readonly retryKey?: string; readonly onDispatch?: (key: string) => void }): Promise<FeedReplyOutcome>;
}

export interface ReplyTarget {
  readonly messageId: string;
  readonly author: string;
}

interface ReplyAttempt {
  operationKey?: string;
}

interface ComposerState {
  readonly attempt?: ReplyAttempt;
  readonly needsEdit?: boolean;
  readonly replyTo: ReplyTarget | null;
  readonly draft: string;
  readonly busy: boolean;
  readonly notice: string | null;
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

const EMPTY_COMPOSER: ComposerState = { replyTo: null, draft: '', busy: false, notice: null };
const REPLIES_LIMIT = 50;

export function sentToast(item: FeedItem): string {
  return `已续写到与 ${item.conversationTitle ?? item.author.displayName} 的对话`;
}

function composerFor(item: FeedItem, state: ComposerState, port: FeedReplyPort | undefined): FeedComposerViewModel | null {
  if (port === undefined || item.conversationKind !== 'group') return null;
  if (!item.canReply) return { mode: 'not-member' };
  return {
    mode: 'open', replyTo: state.replyTo, draft: state.draft, busy: state.busy,
    notice: state.notice, needsEdit: state.needsEdit,
  };
}

const pendingBySession = new WeakMap<FeedReplyPort, Map<string, ComposerState>>();

function replyDrafts(scope?: string, port?: FeedReplyPort) {
  const memory = new Map<string, ComposerState>();
  const pending = (port && scope && pendingBySession.get(port)) || new Map<string, ComposerState>();
  if (port && scope) pendingBySession.set(port, pending);
  const key = (id: string) => JSON.stringify(['feed-reply', scope, id]);
  return {
    matches(id: string, attempt: ReplyAttempt) {
      return pending.get(key(id))?.attempt === attempt;
    },
    save(id: string, value: ComposerState) {
      const keep = value.draft.length > 0 && !value.busy;
      if (keep && value.attempt) pending.set(key(id), value);
      else pending.delete(key(id));
      if (keep && !value.attempt) memory.set(id, value);
      else memory.delete(id);
      if (!scope) return;
      writeNavigationValue(key(id), keep ? [value.draft, value.replyTo, !!value.attempt || !!value.needsEdit] : undefined);
    },
    load(id: string): ComposerState {
      const saved = pending.get(key(id)) ?? memory.get(id);
      if (saved) return saved;
      if (!scope) return EMPTY_COMPOSER;
      const stored = readNavigationValue(key(id));
      if (!Array.isArray(stored)) return EMPTY_COMPOSER;
      const [draft, replyTo, uncertain] = stored;
      if (typeof draft !== 'string' || (replyTo !== null && (typeof replyTo?.messageId !== 'string'
        || typeof replyTo?.author !== 'string'))) return EMPTY_COMPOSER;
      return { draft, replyTo, busy: false, notice: uncertain ? FEED_COPY.replyUnverified : null, needsEdit: !!uncertain };
    },
  };
}

function edited(state: ComposerState, draft: string, replyTo: ReplyTarget | null): ComposerState {
  if (state.draft === draft && state.replyTo?.messageId === replyTo?.messageId) return state;
  return { draft, replyTo, busy: false, notice: null };
}

export function useFeedReply({ feed, post: port, toast, notifyUnavailable, onSent, draftScope }: FeedReplyDeps): FeedReplyController {
  const drafts = useMemo(() => replyDrafts(draftScope, port), [draftScope, port]);
  const active = useRef(drafts);
  active.current = drafts;
  const posting = useMemo(() => new Set<string>(), [drafts]);
  const [view, setView] = useState({ drafts, threads: new Map<string, ThreadState>() });
  const threads = view.drafts === drafts ? view.threads : new Map<string, ThreadState>();
  const setThreads = useCallback((change: (current: Map<string, ThreadState>) => Map<string, ThreadState>) => {
    setView((previous) => ({ drafts, threads: change(previous.drafts === drafts ? previous.threads : new Map()) }));
  }, [drafts]);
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
  }, [setThreads]);

  const load = useCallback(async (block: FeedBlockRef) => {
    if (!feed) return;
    const blockKey = feedBlockKey(block);
    const saved = drafts.load(blockKey);
    const attempt = saved.attempt;
    const pendingOperationKey = attempt?.operationKey;
    const params = { conversationId: block.conversationId, blockId: block.blockId, limit: REPLIES_LIMIT };
    const outcome = await feed.replies(pendingOperationKey ? { ...params, pendingOperationKey } : params);
    if (!mounted.current || active.current !== drafts) return;
    if (outcome.status === 'method-refused') {
      notifyUnavailable('评论', { source: outcome.source, code: outcome.code });
      update(blockKey, (thread) => ({ ...thread, status: 'error', refused: true }));
      return;
    }
    const match = outcome.status === 'ok' ? outcome.value.confirmedReply : undefined;
    const confirmed = attempt && pendingOperationKey && match?.messageId && match.message === saved.draft
      && match.replyTo?.messageId === (saved.replyTo?.messageId ?? block.blockId)
      && drafts.matches(blockKey, attempt);
    if (confirmed) drafts.save(blockKey, EMPTY_COMPOSER);
    update(blockKey, (thread) => (outcome.status === 'ok'
      ? {
          ...thread, status: 'ready', replies: outcome.value.replies,
          composer: confirmed && thread.composer.attempt === attempt ? EMPTY_COMPOSER : thread.composer,
        }
      : { ...thread, status: 'error' }));
  }, [drafts, feed, notifyUnavailable, update]);

  const open = useCallback((block: FeedBlockRef, replyTo: ReplyTarget | null) => {
    const blockKey = feedBlockKey(block);
    const existing = threadsRef.current.get(blockKey);
    if (existing?.composer.busy) return;
    const saved = existing?.composer ?? drafts.load(blockKey);
    const composer = edited(saved, saved.draft, replyTo ?? saved.replyTo);
    if (composer !== saved) drafts.save(blockKey, composer);
    setThreads((current) => {
      const next = new Map(current);
      const thread = current.get(blockKey);
      next.set(blockKey, thread
        ? { ...thread, composer }
        : { block, status: 'loading', refused: false, replies: [], composer });
      return next;
    });
    if (!existing) void load(block);
  }, [drafts, load, setThreads]);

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
    const next = edited(composer, composer.draft, target);
    drafts.save(blockKey, next);
    update(blockKey, (thread) => ({ ...thread, composer: next }));
  }, [drafts, update]);

  const setDraft = useCallback((blockKey: string, text: string) => {
    const composer = threadsRef.current.get(blockKey)?.composer;
    if (!composer || composer.busy) return;
    const next = edited(composer, text, composer.replyTo);
    drafts.save(blockKey, next);
    update(blockKey, (thread) => ({ ...thread, composer: next }));
  }, [drafts, update]);

  const submit = useCallback((target: FeedItem) => {
    const block: FeedBlockRef = { conversationId: target.conversationId, blockId: target.blockId };
    const blockKey = feedBlockKey(block);
    const previous = threadsRef.current.get(blockKey)?.composer;
    if (!port || !previous || previous.busy || previous.needsEdit || posting.has(blockKey)
      || target.conversationKind !== 'group' || !target.canReply || !previous.draft.trim()) return;
    const retryKey = previous.attempt?.operationKey;
    const attempt: ReplyAttempt = { operationKey: retryKey };
    const pending = { ...previous, attempt, notice: FEED_COPY.replyUnknown };
    posting.add(blockKey);
    drafts.save(blockKey, pending);
    update(blockKey, (current) => ({ ...current, composer: { ...pending, busy: true, notice: null } }));
    void port.post({
      conversationId: target.conversationId,
      message: previous.draft,
      replyTo: previous.replyTo?.messageId ?? target.blockId,
      feedBlockId: target.blockId,
    }, { retryKey, onDispatch: (key) => { attempt.operationKey = key; } }).then((outcome) => {
      posting.delete(blockKey);
      if (!drafts.matches(blockKey, attempt)) return;
      attempt.operationKey ??= outcome.operationKey;
      const refused = outcome.status === 'not-started' && outcome.reason === 'method-refused';
      const uncertain = outcome.status === 'unknown' || !!retryKey;
      const composer = outcome.status === 'accepted' ? EMPTY_COMPOSER : uncertain
        ? { ...pending, needsEdit: !attempt.operationKey }
        : { ...previous, notice: refused ? null : (outcome.notice ?? FEED_COPY.writeFailed) };
      drafts.save(blockKey, composer);
      if (!mounted.current || active.current !== drafts) return;
      update(blockKey, (current) => current.composer.attempt === attempt ? { ...current, composer } : current);
      if (outcome.status === 'accepted') {
        toast(sentToast(target));
        void load(block);
        onSent(block);
        return;
      }
      if (refused) notifyUnavailable('续写', { source: outcome.source, code: outcome.code });
      if (uncertain && attempt.operationKey) void load(block);
    });
  }, [drafts, load, notifyUnavailable, onSent, port, posting, toast, update]);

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
