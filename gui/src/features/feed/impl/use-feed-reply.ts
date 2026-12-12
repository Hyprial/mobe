/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.5, §3 续写, B07, B12, D03, owner decision #37):
 * - A continuation goes through the composed group-post capability (`conversations.post`), passed in as a
 *   structural port so the feed never imports chat-channels. Its outcome copy is the port's own `notice`.
 * - A plain comment replies to the source recap message; a directed reply replies to the chosen message. Neither
 *   repeats the quote in the input.
 * - Only group sources take a continuation until direct conversations accept `replyTo` over HTTP (C §2.11): a
 *   direct source shows no composer. A group source the user cannot post to shows 「只有来源群成员可以续写。」
 * - A blank draft is not sent and stays. Sent: the draft clears, replies and the post are read again so the count is
 *   the daemon's, and a toast names the conversation. Unknown: the draft stays with the unknown notice; nothing is
 *   resent automatically, and pressing 「续写」 again is a new attempt with a new key, as in group chat.
 * - A refused method is reported once through the unavailable notice and changes nothing else.
 * - A failed replies read can be retried in place; a refused one cannot, since asking again changes nothing and the
 *   unavailable notice already said why.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { FeedApi } from './daemon-api/feed-api';
import { FEED_COPY } from './daemon-api/feed-outcomes';
import type { FeedComposerViewModel, FeedPost, FeedReply, FeedRepliesViewModel } from './model/feed-view-model';

export interface FeedReplyIntent {
  readonly conversationId: string;
  readonly message: string;
  readonly replyTo?: string;
}

export interface FeedReplyOutcome {
  readonly status: string;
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
}

interface ThreadState {
  readonly status: 'loading' | 'ready' | 'error';
  readonly refused: boolean;
  readonly replies: readonly FeedReply[];
  readonly composer: ComposerState;
}

export interface FeedReplyDeps {
  readonly draftScope?: string;
  readonly feed: FeedApi | undefined;
  readonly post: FeedReplyPort | undefined;
  readonly toast: (message: string) => void;
  readonly notifyUnavailable: (subject: string, detail: { readonly source?: string; readonly code?: string }) => void;
  readonly onSent: (postId: string) => void;
}

export interface FeedReplyController {
  readonly threads: ReadonlyMap<string, ThreadState>;
  readonly repliesFor: (post: FeedPost, items: FeedRepliesViewModel['items']) => FeedRepliesViewModel | null;
  readonly allReplies: readonly FeedReply[];
  readonly toggle: (postId: string) => void;
  readonly retry: (postId: string) => void;
  readonly open: (postId: string, replyTo: ReplyTarget | null) => void;
  readonly replyTo: (postId: string, target: ReplyTarget | null) => void;
  readonly setDraft: (postId: string, text: string) => void;
  readonly submit: (post: FeedPost) => void;
}

const EMPTY_COMPOSER: ComposerState = { replyTo: null, draft: '', busy: false, notice: null };
const REPLIES_LIMIT = 50;

export function sentToast(post: FeedPost): string {
  return `已续写到与 ${post.source.title ?? post.publisher.displayName} 的对话`;
}

function composerFor(post: FeedPost, state: ComposerState, port: FeedReplyPort | undefined): FeedComposerViewModel | null {
  if (port === undefined || post.source.kind !== 'group') return null;
  if (!post.source.canReply) return { mode: 'not-member' };
  return { mode: 'open', replyTo: state.replyTo, draft: state.draft, busy: state.busy, notice: state.notice };
}

function replyDrafts(scope?: string) {
  const memory = new Map<string, ComposerState>();
  const key = (id: string) => JSON.stringify(['feed-reply', scope, id]);
  return {
    save(id: string, value: ComposerState) {
      const keep = value.draft.length > 0 && !value.busy;
      if (keep) memory.set(id, value);
      else memory.delete(id);
      if (!scope) return;
      try {
        if (keep) sessionStorage.setItem(key(id), JSON.stringify([value.draft, value.replyTo, value.notice !== null]));
        else sessionStorage.removeItem(key(id));
      } catch { return; }
    },
    load(id: string): ComposerState {
      const saved = memory.get(id);
      if (saved) return saved;
      if (!scope) return EMPTY_COMPOSER;
      try {
        const [draft, replyTo, uncertain] = JSON.parse(sessionStorage.getItem(key(id)) ?? '[]');
        if (typeof draft !== 'string' || (replyTo !== null && (typeof replyTo?.messageId !== 'string'
          || typeof replyTo?.author !== 'string'))) return EMPTY_COMPOSER;
        return { draft, replyTo, busy: false, notice: uncertain ? FEED_COPY.replyUnknown : null };
      } catch { return EMPTY_COMPOSER; }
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

  const update = useCallback((postId: string, change: (thread: ThreadState) => ThreadState | null) => {
    setThreads((current) => {
      const thread = current.get(postId);
      if (!thread) return current;
      const next = new Map(current);
      const changed = change(thread);
      if (changed === null) next.delete(postId);
      else next.set(postId, changed);
      return next;
    });
  }, []);

  const load = useCallback(async (postId: string) => {
    if (!feed) return;
    const outcome = await feed.replies({ postId, limit: REPLIES_LIMIT });
    if (!mounted.current) return;
    if (outcome.status === 'method-refused') {
      notifyUnavailable('评论', { source: outcome.source, code: outcome.code });
      update(postId, (thread) => ({ ...thread, status: 'error', refused: true }));
      return;
    }
    update(postId, (thread) => (outcome.status === 'ok'
      ? { ...thread, status: 'ready', replies: outcome.value.replies }
      : { ...thread, status: 'error' }));
  }, [feed, notifyUnavailable, update]);

  const open = useCallback((postId: string, replyTo: ReplyTarget | null) => {
    const existing = threadsRef.current.get(postId);
    const saved = drafts.load(postId);
    setThreads((current) => {
      const next = new Map(current);
      const thread = current.get(postId);
      next.set(postId, thread
        ? { ...thread, composer: { ...thread.composer, replyTo } }
        : { status: 'loading', refused: false, replies: [], composer: { ...saved, replyTo: replyTo ?? saved.replyTo } });
      return next;
    });
    if (!existing) void load(postId);
  }, [drafts, load]);

  const toggle = useCallback((postId: string) => {
    if (threadsRef.current.get(postId)?.composer.busy) return;
    if (threadsRef.current.has(postId)) {
      update(postId, () => null);
      return;
    }
    open(postId, null);
  }, [open, update]);

  const retry = useCallback((postId: string) => {
    const thread = threadsRef.current.get(postId);
    if (!thread || thread.status !== 'error' || thread.refused) return;
    update(postId, (current) => ({ ...current, status: 'loading' }));
    void load(postId);
  }, [load, update]);

  const replyTo = useCallback((postId: string, target: ReplyTarget | null) => {
    const composer = threadsRef.current.get(postId)?.composer;
    if (!composer || composer.busy) return;
    drafts.save(postId, { ...composer, replyTo: target });
    update(postId, (thread) => ({ ...thread, composer: { ...thread.composer, replyTo: target } }));
  }, [drafts, update]);

  const setDraft = useCallback((postId: string, text: string) => {
    const composer = threadsRef.current.get(postId)?.composer;
    if (!composer || composer.busy) return;
    drafts.save(postId, { ...composer, draft: text });
    update(postId, (thread) => ({ ...thread, composer: { ...thread.composer, draft: text } }));
  }, [drafts, update]);

  const submit = useCallback((target: FeedPost) => {
    const postId = target.postId;
    const thread = threadsRef.current.get(postId);
    if (!port || !thread || thread.composer.busy || target.source.kind !== 'group' || !target.source.canReply) return;
    const message = thread.composer.draft;
    if (message.trim() === '') return;
    const replyToId = thread.composer.replyTo?.messageId ?? target.source.recapMessageId;
    update(postId, (current) => ({ ...current, composer: { ...current.composer, busy: true, notice: null } }));
    drafts.save(postId, { ...thread.composer, notice: FEED_COPY.replyUnknown });
    void port.post({ conversationId: target.source.conversationId, message, replyTo: replyToId }).then((outcome) => {
      if (drafts.load(postId).draft === message) {
        drafts.save(postId, outcome.status === 'accepted' ? EMPTY_COMPOSER : {
          ...thread.composer, notice: outcome.status === 'unknown' ? FEED_COPY.replyUnknown : null,
        });
      }
      if (!mounted.current) return;
      if (outcome.status === 'accepted') {
        update(postId, (current) => ({ ...current, composer: EMPTY_COMPOSER }));
        toast(sentToast(target));
        void load(postId);
        onSent(postId);
        return;
      }
      if (outcome.status === 'not-started' && outcome.reason === 'method-refused') {
        notifyUnavailable('续写', { source: outcome.source, code: outcome.code });
        update(postId, (current) => ({ ...current, composer: { ...current.composer, busy: false } }));
        return;
      }
      const notice = outcome.status === 'unknown' ? FEED_COPY.replyUnknown : (outcome.notice ?? FEED_COPY.writeFailed);
      update(postId, (current) => ({ ...current, composer: { ...current.composer, busy: false, notice } }));
    });
  }, [drafts, load, notifyUnavailable, onSent, port, toast, update]);

  const repliesFor = useCallback((target: FeedPost, items: FeedRepliesViewModel['items']): FeedRepliesViewModel | null => {
    const thread = threads.get(target.postId);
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
