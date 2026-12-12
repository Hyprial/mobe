/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.3–§1.8, §2, §3, D02, D13, B05, B08, B09, H07/H09, #37, #40):
 * - The route is the only filter state. The list is read again when the port, the filter or the viewed
 *   organisation changes; 「与我有关」 reads `feed.related.list`, every other list `feed.list`. The loaded list is
 *   kept with the filter and organisation it was read for, and a different one renders as loading: the frame
 *   after a new filter is chosen used to draw the previous list's cards under the new header.
 * - `ORG_SPACE_NOT_JOINED` makes the page unavailable with its own sentence and no retry; a refused method is
 *   reported once through the unavailable notice; any other failure is an error with 「重试」.
 * - Like and save show the daemon's answer, never a guess: the button is pending until the answer arrives. A refused
 *   or unknown answer reads the post again (`feed.get`) and says so. Unliking in 「我赞过的」 or unsaving in
 *   「我的收藏」 removes only that card (B09); a post list left with no card and no further page is `empty`, so the
 *   page shows the filtered empty state, not a blank list.
 * - Every list load starts a new generation. An answer to a request sent for an earlier generation (加载更多, a
 *   like or save that would remove a card, a reread, a focus read) changes nothing in the list on screen: the list,
 *   the organisation or a retry replaced it while the request was out. A like or save answer still updates the
 *   post's own flags where the new list shows it, since they are the daemon's answer.
 * - 加载更多 that fails says 「动态加载失败」; a refused method goes through the unavailable notice.
 * - Unread clears only after the dwell rule (1200 ms fully visible, window focused, no popover open); opening the
 *   page alone clears nothing. A cleared post or related message refreshes the sidebar entry.
 * - Focus: `route.postId` targets one card once per navigation and list, highlighted for 1.5 s by its own timer; a
 *   post not in the list is read with `feed.get` and shown first, unless the user has left that post by the time
 *   it answers. Nothing is read while the page is unavailable. A gone post says 「原动态已不存在或你无权查看。」;
 *   `ORG_SPACE_NOT_JOINED` makes the page unavailable with its sentence, as the list read does (plan §3).
 * - Share copies `post.ref` as is. Copied: 「链接已复制。」 beside the button for 2 s. The clipboard refused: the
 *   full-link dialog opens (B08).
 * - Landing: `route.shareLink` is resolved with `feed.ref.resolve { ref }` only, then the route becomes
 *   `{ page:'feed', postId }`. A result outside the viewed organisation (when one is viewed) stays on the full list
 *   with the mismatch toast; the feed never switches organisation. An answer that arrives after the route or the
 *   organisation changed is dropped. Leaving the link route forgets it, so the same link opened again lands again.
 *   Only a reference error says the link is wrong; a daemon or transport failure says 「动态加载失败」.
 * - Clicking a related row opens its post with the replies open and the reply aimed at that message; it clears
 *   nothing by itself.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useAvatars, type AvatarPorts } from '../../avatar';
import type { FeedFilter, GuiRoute } from '../../../state/routes';
import type { FeedApi } from './daemon-api/feed-api';
import { FEED_COPY, NOT_JOINED, isPostGone, type FeedReadOutcome, type FeedWriteOutcome } from './daemon-api/feed-outcomes';
import { feedHeader, feedListOf, feedListParams, feedRoute, routeForList, type FeedList } from './model/feed-filter';
import { isFeedRef } from './model/feed-ref';
import { refreshFeedStatus } from './model/feed-store';
import {
  feedAvatarKeys,
  toCardViewModel,
  toRelatedItem,
  toReplyItem,
  type FeedActions,
  type FeedPost,
  type FeedRelatedEvent,
  type FeedStatus,
  type FeedViewModel,
} from './model/feed-view-model';
import { createDwellTracker, type DwellTracker } from './model/read-dwell';
import { useFeedReply, type FeedReplyPort } from './use-feed-reply';

export const FEED_TARGET_MS = 1500;
export const FEED_COPIED_MS = 2000;

export interface FeedClipboard {
  writeText(text: string): Promise<void>;
}

export interface FeedControllerInput {
  readonly draftOwner?: string | null;
  readonly feed: FeedApi | undefined;
  readonly avatar?: AvatarPorts;
  readonly reply?: FeedReplyPort;
  readonly route: { readonly filter?: FeedFilter; readonly postId?: string; readonly shareLink?: string };
  readonly viewedOrg: string | null;
  readonly popoverOpen: boolean;
  readonly navigate: (route: GuiRoute) => void;
  readonly toast: (message: string) => void;
  readonly notifyUnavailable: (subject: string, detail: { readonly source?: string; readonly code?: string }) => void;
  readonly clipboard?: FeedClipboard | null;
  readonly now?: () => number;
}

interface ListState {
  readonly status: FeedStatus;
  readonly errorText: string | null;
  readonly posts: readonly FeedPost[];
  readonly related: readonly FeedRelatedEvent[];
  readonly total: number | null;
  readonly nextCursor: string | null;
  readonly loadingMore: boolean;
}

const LOADING: ListState = { status: 'loading', errorText: null, posts: [], related: [], total: null, nextCursor: null, loadingMore: false };
const NO_PENDING = { like: false, save: false };

function withoutPost(state: ListState, postId: string): ListState {
  if (!state.posts.some((post) => post.postId === postId)) return state;
  const posts = state.posts.filter((post) => post.postId !== postId);
  const total = state.total === null ? null : Math.max(0, state.total - 1);
  const status = posts.length === 0 && state.nextCursor === null && state.status === 'ready' ? 'empty' : state.status;
  return { ...state, posts, total, status };
}

function refFailureCopy(code: string | null): string {
  if (isPostGone(code)) return FEED_COPY.postUnavailable;
  if (code === NOT_JOINED) return FEED_COPY.notJoined;
  if (code === 'FEED_REF_INVALID' || code === 'INVALID_ARGUMENT') return FEED_COPY.refInvalid;
  return FEED_COPY.loadFailed;
}

function defaultClipboard(): FeedClipboard | null {
  return typeof navigator !== 'undefined' && navigator.clipboard ? navigator.clipboard : null;
}

function windowFocused(): boolean {
  return typeof document === 'undefined' || document.hasFocus();
}

function filterKey(filter: FeedFilter | undefined): string {
  if (filter === undefined) return 'all';
  if (filter.kind === 'tag') return `tag:${filter.tag}`;
  if (filter.kind === 'conversation') return `conversation:${filter.conversationId}`;
  return filter.kind;
}

export function useFeedController(input: FeedControllerInput): { readonly model: FeedViewModel; readonly actions: FeedActions } {
  const { feed, route, viewedOrg, navigate, toast, notifyUnavailable } = input;
  const now = input.now ?? Date.now;
  const clipboard = input.clipboard === undefined ? defaultClipboard() : input.clipboard;
  const list: FeedList = feedListOf(route.filter);
  const key = filterKey(route.filter);

  const listKey = `${key}|${viewedOrg ?? ''}`;
  const [loaded, setState] = useState<ListState>(LOADING);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const state = loadedKey === listKey ? loaded : LOADING;
  const [reload, setReload] = useState(0);
  const [pending, setPending] = useState<ReadonlyMap<string, { like: boolean; save: boolean }>>(new Map());
  const [shareDialog, setShareDialog] = useState<{ postId: string; link: string } | null>(null);
  const [copiedPostId, setCopiedPostId] = useState<string | null>(null);
  const [targetedPostId, setTargetedPostId] = useState<string | null>(null);
  const [focused, setFocused] = useState(windowFocused);
  const stateRef = useRef(state);
  stateRef.current = state;
  const routedPostId = useRef(route.postId);
  routedPostId.current = route.postId;
  const generation = useRef(0);
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const setPosts = useCallback((change: (posts: readonly FeedPost[]) => readonly FeedPost[]) => {
    setState((current) => ({ ...current, posts: change(current.posts) }));
  }, []);

  const refused = useCallback((subject: string, outcome: { readonly source: string; readonly code: string }) => {
    notifyUnavailable(subject, { source: outcome.source, code: outcome.code });
  }, [notifyUnavailable]);

  const failedRead = useCallback(<T,>(outcome: Exclude<FeedReadOutcome<T>, { status: 'ok' }>): Partial<ListState> => {
    if (outcome.status === 'method-refused') {
      refused('动态', outcome);
      return { status: 'unavailable', errorText: null };
    }
    if (outcome.code === NOT_JOINED) return { status: 'unavailable', errorText: FEED_COPY.notJoined };
    return { status: 'error', errorText: FEED_COPY.loadFailed };
  }, [refused]);

  useEffect(() => {
    if (!feed) return undefined;
    let live = true;
    generation.current += 1;
    setState(LOADING);
    setLoadedKey(listKey);
    const params = feedListParams(route.filter, viewedOrg);
    if (params === null) {
      void feed.related({ limit: 20, ...(viewedOrg === null ? {} : { org: viewedOrg }) }).then((outcome) => {
        if (!live) return;
        if (outcome.status !== 'ok') {
          setState({ ...LOADING, ...failedRead(outcome) });
          return;
        }
        const { items, nextCursor } = outcome.value;
        setState({ ...LOADING, status: items.length === 0 ? 'empty' : 'ready', related: items, nextCursor });
      });
    } else {
      void feed.list(params).then((outcome) => {
        if (!live) return;
        if (outcome.status !== 'ok') {
          setState({ ...LOADING, ...failedRead(outcome) });
          return;
        }
        const { posts, nextCursor, total } = outcome.value;
        setState({ ...LOADING, status: posts.length === 0 ? 'empty' : 'ready', posts, nextCursor, total });
      });
    }
    return () => { live = false; };
  }, [feed, key, viewedOrg, listKey, reload, failedRead]);

  const loadMore = useCallback(() => {
    const current = stateRef.current;
    if (!feed || current.nextCursor === null || current.loadingMore) return;
    const cursor = current.nextCursor;
    const started = generation.current;
    setState((s) => ({ ...s, loadingMore: true }));
    const params = feedListParams(route.filter, viewedOrg, cursor);
    const done = (outcome: FeedReadOutcome<unknown>, change: (s: ListState) => Partial<ListState>) => {
      if (!mounted.current || generation.current !== started) return;
      setState((s) => ({ ...s, loadingMore: false, ...(outcome.status === 'ok' ? change(s) : {}) }));
      if (outcome.status === 'method-refused') refused('动态', outcome);
      else if (outcome.status === 'error') toast(FEED_COPY.loadFailed);
    };
    if (params === null) {
      void feed.related({ limit: 20, cursor, ...(viewedOrg === null ? {} : { org: viewedOrg }) }).then((outcome) => {
        done(outcome, (s) => {
          if (outcome.status !== 'ok') return {};
          const known = new Set(s.related.map((item) => item.eventId));
          return { related: [...s.related, ...outcome.value.items.filter((item) => !known.has(item.eventId))], nextCursor: outcome.value.nextCursor };
        });
      });
      return;
    }
    void feed.list(params).then((outcome) => {
      done(outcome, (s) => {
        if (outcome.status !== 'ok') return {};
        const known = new Set(s.posts.map((post) => post.postId));
        return { posts: [...s.posts, ...outcome.value.posts.filter((post) => !known.has(post.postId))], nextCursor: outcome.value.nextCursor, total: outcome.value.total };
      });
    });
  }, [feed, refused, route.filter, toast, viewedOrg]);

  const reread = useCallback(async (postId: string) => {
    if (!feed) return;
    const started = generation.current;
    const outcome = await feed.get(postId, viewedOrg);
    if (!mounted.current || generation.current !== started) return;
    if (outcome.status === 'ok') {
      const fresh = outcome.value.post;
      setPosts((posts) => posts.map((post) => (post.postId === postId ? fresh : post)));
    } else if (outcome.status === 'error' && isPostGone(outcome.code)) {
      setState((s) => withoutPost(s, postId));
      toast(FEED_COPY.postUnavailable);
    }
  }, [feed, setPosts, toast, viewedOrg]);

  const toggle = useCallback((postId: string, field: 'like' | 'save') => {
    const post = stateRef.current.posts.find((item) => item.postId === postId);
    if (!feed || !post || pending.get(postId)?.[field]) return;
    const started = generation.current;
    const mark = (value: boolean) => setPending((current) => {
      const next = new Map(current);
      next.set(postId, { ...(current.get(postId) ?? NO_PENDING), [field]: value });
      return next;
    });
    mark(true);
    const request: Promise<FeedWriteOutcome<{ liked?: boolean; likeCount?: number; saved?: boolean }>> = field === 'like'
      ? feed.setLiked(postId, !post.liked)
      : feed.setSaved(postId, !post.saved);
    void request.then((outcome) => {
      if (!mounted.current) return;
      mark(false);
      if (outcome.status === 'accepted') {
        const value = outcome.value;
        const removed = generation.current === started && (
          (field === 'like' && list === 'liked' && value.liked === false)
          || (field === 'save' && list === 'saved' && value.saved === false));
        if (removed) {
          setState((s) => withoutPost(s, postId));
          return;
        }
        setPosts((posts) => posts.map((item) => (item.postId !== postId ? item : field === 'like'
          ? { ...item, liked: value.liked ?? item.liked, likeCount: value.likeCount ?? item.likeCount }
          : { ...item, saved: value.saved ?? item.saved })));
        return;
      }
      if (outcome.status === 'method-refused') {
        refused(field === 'like' ? '喜欢' : '收藏', outcome);
        return;
      }
      toast(FEED_COPY.writeFailed);
      void reread(postId);
    });
  }, [feed, list, pending, refused, reread, setPosts, toast]);

  const markPostsRead = useCallback((postId: string) => {
    if (!feed) return;
    void feed.markRead({ postIds: [postId] }).then((outcome) => {
      if (!mounted.current || outcome.status !== 'accepted') return;
      const cleared = new Set(outcome.value.clearedPostIds);
      setPosts((posts) => posts.map((post) => (cleared.has(post.postId) ? { ...post, unread: false } : post)));
      void refreshFeedStatus(feed, viewedOrg);
    });
  }, [feed, setPosts, viewedOrg]);

  const markRelatedRead = useCallback((eventId: string) => {
    const event = stateRef.current.related.find((item) => item.eventId === eventId);
    if (!feed || !event) return;
    void feed.markRead({ messageIds: [event.messageId] }).then((outcome) => {
      if (!mounted.current || outcome.status !== 'accepted') return;
      const cleared = new Set(outcome.value.clearedMessageIds);
      setState((s) => ({ ...s, related: s.related.map((item) => (cleared.has(item.messageId) ? { ...item, unread: false } : item)) }));
      void refreshFeedStatus(feed, viewedOrg);
    });
  }, [feed, viewedOrg]);

  const markPostsReadRef = useRef(markPostsRead);
  markPostsReadRef.current = markPostsRead;
  const markRelatedReadRef = useRef(markRelatedRead);
  markRelatedReadRef.current = markRelatedRead;
  const postDwell = useRef<DwellTracker | null>(null);
  const relatedDwell = useRef<DwellTracker | null>(null);
  const gateOpen = focused && !input.popoverOpen;
  useEffect(() => {
    postDwell.current = createDwellTracker({ onDwell: (id) => markPostsReadRef.current(id), gate: gateOpen });
    relatedDwell.current = createDwellTracker({ onDwell: (id) => markRelatedReadRef.current(id), gate: gateOpen });
    return () => {
      postDwell.current?.dispose();
      relatedDwell.current?.dispose();
      postDwell.current = null;
      relatedDwell.current = null;
    };
  }, [key, viewedOrg]);
  useEffect(() => {
    postDwell.current?.setGate(gateOpen);
    relatedDwell.current?.setGate(gateOpen);
  }, [gateOpen]);
  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const onFocus = () => setFocused(true);
    const onBlur = () => setFocused(false);
    window.addEventListener('focus', onFocus);
    window.addEventListener('blur', onBlur);
    return () => {
      window.removeEventListener('focus', onFocus);
      window.removeEventListener('blur', onBlur);
    };
  }, []);

  const targeted = useRef<{ readonly route: object; readonly listKey: string } | null>(null);
  useEffect(() => {
    const postId = route.postId;
    if (!feed || postId === undefined || state.status === 'loading' || state.status === 'unavailable') return;
    if (targeted.current?.route === route && targeted.current.listKey === listKey) return;
    targeted.current = { route, listKey };
    if (stateRef.current.posts.some((post) => post.postId === postId)) {
      setTargetedPostId(postId);
      return;
    }
    const started = generation.current;
    void feed.get(postId, viewedOrg).then((outcome) => {
      if (!mounted.current || generation.current !== started || routedPostId.current !== postId) return;
      if (outcome.status === 'ok') {
        const post = outcome.value.post;
        setState((s) => ({
          ...s,
          status: 'ready',
          posts: s.posts.some((item) => item.postId === postId) ? s.posts : [post, ...s.posts],
        }));
        setTargetedPostId(postId);
      } else if (outcome.status === 'method-refused') {
        refused('动态', outcome);
      } else if (outcome.code === NOT_JOINED) {
        setState({ ...LOADING, status: 'unavailable', errorText: FEED_COPY.notJoined });
      } else {
        toast(isPostGone(outcome.code) ? FEED_COPY.postUnavailable : FEED_COPY.loadFailed);
      }
    });
  }, [feed, listKey, refused, route, state.status, toast, viewedOrg]);

  useEffect(() => {
    if (targetedPostId === null) return undefined;
    const timer = setTimeout(() => { if (mounted.current) setTargetedPostId(null); }, FEED_TARGET_MS);
    return () => clearTimeout(timer);
  }, [targetedPostId]);

  const landed = useRef<string | null>(null);
  useEffect(() => {
    const ref = route.shareLink;
    if (ref === undefined) {
      landed.current = null;
      return undefined;
    }
    if (!feed || landed.current === ref) return undefined;
    landed.current = ref;
    if (!isFeedRef(ref)) {
      toast(FEED_COPY.refInvalid);
      navigate(feedRoute());
      return undefined;
    }
    let live = true;
    let answered = false;
    void feed.resolveRef(ref).then((outcome) => {
      answered = true;
      if (!live || !mounted.current) return;
      if (outcome.status === 'ok') {
        if (viewedOrg !== null && outcome.value.org !== viewedOrg) {
          toast(FEED_COPY.orgMismatch);
          navigate(feedRoute());
          return;
        }
        navigate(feedRoute(undefined, outcome.value.postId));
        return;
      }
      if (outcome.status === 'method-refused') refused('动态', outcome);
      else toast(refFailureCopy(outcome.code));
      navigate(feedRoute());
    });
    return () => {
      live = false;
      if (!answered && landed.current === ref) landed.current = null;
    };
  }, [feed, navigate, refused, route.shareLink, toast, viewedOrg]);

  useEffect(() => {
    if (copiedPostId === null) return undefined;
    const timer = setTimeout(() => { if (mounted.current) setCopiedPostId(null); }, FEED_COPIED_MS);
    return () => clearTimeout(timer);
  }, [copiedPostId]);

  const reply = useFeedReply({
    feed,
    post: input.reply,
    draftScope: input.draftOwner ? JSON.stringify([input.draftOwner, viewedOrg]) : undefined,
    toast,
    notifyUnavailable,
    onSent: (postId) => { void reread(postId); },
  });

  const avatarKeys = useMemo(
    () => feedAvatarKeys(state.posts, reply.allReplies, state.related),
    [state.posts, state.related, reply.allReplies],
  );
  const avatars = useAvatars(input.avatar, avatarKeys);

  const postOf = (postId: string) => stateRef.current.posts.find((post) => post.postId === postId);

  const share = useCallback((postId: string) => {
    const post = stateRef.current.posts.find((item) => item.postId === postId);
    if (!post) return;
    const open = () => setShareDialog({ postId, link: post.ref });
    if (!clipboard) {
      open();
      return;
    }
    clipboard.writeText(post.ref).then(
      () => { if (mounted.current) setCopiedPostId(postId); },
      () => { if (mounted.current) open(); },
    );
  }, [clipboard]);

  const copyShareLink = useCallback(() => {
    const dialog = shareDialog;
    if (!dialog || !clipboard) return;
    clipboard.writeText(dialog.link).then(() => {
      if (!mounted.current) return;
      setShareDialog(null);
      setCopiedPostId(dialog.postId);
    }, () => {});
  }, [clipboard, shareDialog]);

  const openSource = useCallback((postId: string) => {
    const post = stateRef.current.posts.find((item) => item.postId === postId);
    if (!post || !post.source.openable) return;
    navigate({ page: 'chat', conversationId: post.source.conversationId, focusMessageId: post.source.recapMessageId });
  }, [navigate]);

  const nowMs = now();
  const sourceName = route.filter?.kind === 'conversation' && state.posts[0]
    ? { kind: state.posts[0].source.kind, title: state.posts[0].source.title }
    : null;
  const model: FeedViewModel = {
    status: feed ? state.status : 'unavailable',
    header: feedHeader(route.filter, state.total, sourceName),
    cards: list === 'related' ? [] : state.posts.map((post) => toCardViewModel(post, {
      list,
      nowMs,
      avatars,
      pending: pending.get(post.postId) ?? NO_PENDING,
      targeted: targetedPostId === post.postId,
      replies: reply.repliesFor(post, (reply.threads.get(post.postId)?.replies ?? []).map((item) => toReplyItem(item, avatars))),
    })),
    related: list === 'related' ? state.related.map((event) => toRelatedItem(event, nowMs, avatars)) : [],
    focusPostId: route.postId ?? null,
    hasMore: state.nextCursor !== null,
    loadingMore: state.loadingMore,
    shareDialog,
    copiedPostId,
    errorText: state.errorText,
  };

  const actions: FeedActions = feed ? {
    onSelectList: (next) => navigate(routeForList(next)),
    onOpenRelated: (eventId) => {
      const event = stateRef.current.related.find((item) => item.eventId === eventId);
      if (!event) return;
      reply.open(event.post.postId, { messageId: event.messageId, author: event.from.displayName });
      navigate(feedRoute(undefined, event.post.postId));
    },
    onRelatedVisible: (eventId, visible) => {
      const event = stateRef.current.related.find((item) => item.eventId === eventId);
      if (event?.unread) relatedDwell.current?.visible(eventId, visible);
    },
    onTag: (tag) => navigate(feedRoute({ kind: 'tag', tag })),
    onClearFilter: () => navigate(feedRoute()),
    onOpenSource: openSource,
    onOpenPost: (postId) => navigate(feedRoute(undefined, postId)),
    onOpenParent: (parentPostId) => navigate(feedRoute(undefined, parentPostId)),
    onToggleLike: (postId) => toggle(postId, 'like'),
    onToggleSave: (postId) => toggle(postId, 'save'),
    onShare: share,
    onCopyShareLink: clipboard ? copyShareLink : undefined,
    onCloseShare: () => setShareDialog(null),
    onToggleReplies: reply.toggle,
    onRetryReplies: reply.retry,
    onReplyTo: reply.replyTo,
    onDraftChange: input.reply ? reply.setDraft : undefined,
    onSubmitReply: input.reply ? (postId) => {
      const post = postOf(postId);
      if (post) reply.submit(post);
    } : undefined,
    onCardVisible: (postId, visible) => {
      if (postOf(postId)?.unread) postDwell.current?.visible(postId, visible);
    },
    onLoadMore: loadMore,
    onRetry: () => setReload((value) => value + 1),
  } : {};

  return { model, actions };
}
