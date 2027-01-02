/**
 * Decision record (GUI rework P5, 2026-12-09; conversation recap blocks #746, 2026-12-13):
 * - The route is the only filter state. Every block is keyed by `(conversationId, blockId)` (`feedBlockKey`);
 *   no `postId` or separate feed post store exists.
 * - Like, save and unpublish show the daemon's accepted answer, never a guess. Unpublish calls
 *   `feed.blocks.publish({ conversationId, blockId, published: false })` and removes the card from the feed immediately
 *   while leaving the original recap block in its conversation.
 * - Leaving chat reopens the group subscription. Start the first list read on its initial signal, or after
 *   150 ms for connections without group frames. Later permission changes always invalidate the active view.
 * - Unread clears only after the dwell rule (1200 ms fully visible, window focused, no popover open) through
 *   unified `feed.blocks.read({ items: [{ conversationId, blockId }] })` (for related events `blockId = event.messageId`).
 * - `route.shareLink` resolves `mobe://feed/<conversationId>/<blockId>` via `feed.blocks.ref.resolve` and lands on
 *   `{ page: 'feed', block: { conversationId, blockId } }`.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useAvatars, type AvatarPorts } from '../../../avatar';
import type { FeedBlockRef, FeedFilter, GuiRoute } from '../../../../state/routes';
import type { FeedBlocksApi, FeedGetAnswer, RecoveryState } from './feed-blocks-api';
import { FEED_COPY, NOT_JOINED, isBlockGone, type FeedReadOutcome, type FeedWriteOutcome } from './feed-blocks-outcomes';
import { FEED_PAGE_SIZE, feedBlockKey, feedHeader, feedListOf, feedListParams, feedRoute, routeForList, type FeedList } from './feed-blocks-filter';
import { isFeedRef } from './feed-blocks-ref';
import { refreshFeedStatus } from './feed-blocks-store';
import {
  feedAvatarKeys,
  isGroupProjection,
  toCardViewModel,
  toRelatedItem,
  toReplyItem,
  type FeedActions,
  type FeedItem,
  type FeedRelatedEvent,
  type FeedStatus,
  type FeedViewModel,
} from './feed-blocks-view-model';
import { createDwellTracker, type DwellTracker } from '../model/read-dwell';
import { useFeedReply, type FeedReplyPort } from './use-feed-blocks-reply';

export const FEED_TARGET_MS = 1500;
export const FEED_COPIED_MS = 2000;

export interface FeedClipboard {
  writeText(text: string): Promise<void>;
}

export interface FeedControllerInput {
  readonly draftOwner?: string | null;
  readonly watchGroupList?: (notify: () => void) => () => void;
  readonly restrictedGroups?: readonly string[];
  readonly feed: FeedBlocksApi | undefined;
  readonly avatar?: AvatarPorts;
  readonly reply?: FeedReplyPort;
  readonly route: { readonly filter?: FeedFilter; readonly block?: FeedBlockRef; readonly shareLink?: string };
  readonly viewedOrg: string | null;
  readonly popoverOpen: boolean;
  readonly navigate: (route: GuiRoute) => void;
  readonly toast: (message: string) => void;
  readonly notifyUnavailable: (subject: string, detail: { readonly source?: string; readonly code?: string }) => void;
  readonly clipboard?: FeedClipboard | null;
  readonly now?: () => number;
}

interface ListState {
  readonly recovery?: RecoveryState;
  readonly ticket?: string;
  readonly status: FeedStatus;
  readonly errorText: string | null;
  readonly items: readonly FeedItem[];
  readonly related: readonly FeedRelatedEvent[];
  readonly total: number | null;
  readonly nextCursor: string | null;
  readonly loadingMore: boolean;
}

const LOADING: ListState = { status: 'loading', errorText: null, items: [], related: [], total: null, nextCursor: null, loadingMore: false };
const NO_PENDING = { like: false, save: false, unpublish: false };

function isPairedOnly(item: FeedItem): boolean {
  return item.remoteOnly === true && !isGroupProjection(item);
}

function visibleList(state: ListState, restricted?: readonly string[], keepPaired = false): ListState {
  if (!restricted?.length) return state;
  const hidden = new Set(restricted);
  const items = state.items.filter(item => !hidden.has(item.conversationId) || (keepPaired && isPairedOnly(item)));
  const related = state.related.filter(event => !hidden.has(event.conversationId));
  if (items.length === state.items.length && related.length === state.related.length) return state;
  const empty = !items.length && !related.length && !state.nextCursor && state.status === 'ready';
  return { ...state, items, related, status: empty ? 'empty' : state.status, total: null };
}

function withoutItem(state: ListState, blockKey: string): ListState {
  if (!state.items.some((item) => feedBlockKey(item) === blockKey)) return state;
  const items = state.items.filter((item) => feedBlockKey(item) !== blockKey);
  const total = state.total === null ? null : Math.max(0, state.total - 1);
  const status = items.length === 0 && state.nextCursor === null && state.status === 'ready' ? 'empty' : state.status;
  return { ...state, items, total, status };
}

/** Refresh the items already shown. Order, membership and paging stay as they are. */
function refreshRelated(
  current: readonly FeedRelatedEvent[],
  fresh: readonly FeedRelatedEvent[],
): readonly FeedRelatedEvent[] {
  const byId = new Map(fresh.map((item) => [item.eventId, item]));
  return current.map((item) => byId.get(item.eventId) ?? item);
}

function refFailureCopy(code: string | null): string {
  if (isBlockGone(code)) return FEED_COPY.postUnavailable;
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

async function readWindow<Page extends { items: readonly unknown[]; nextCursor: string | null; ticket?: string; state?: RecoveryState }>(
  size: number,
  read: (limit: number, cursor?: string, ticket?: string) => Promise<FeedReadOutcome<Page>>,
  live: () => boolean,
): Promise<FeedReadOutcome<Page>> {
  const limit = Math.min(size, 100);
  let first = await read(limit);
  if (first.status !== 'ok' || size <= 100 || first.value.state === 'syncing') return first;
  const items = [...first.value.items];
  const visited = new Set<string>();
  let restarted = false;
  let nextCursor = first.value.nextCursor;
  while (live() && nextCursor && items.length < size) {
    if (visited.has(nextCursor)) return { status: 'error', code: 'INVALID_ARGUMENT' };
    visited.add(nextCursor);
    const page = await read(Math.min(size - items.length, 100), nextCursor, first.value.ticket);
    if (!restarted && page.status === 'error' && page.code === 'INVALID_ARGUMENT' && live()) {
      restarted = true;
      first = await read(limit, undefined, first.value.ticket);
      if (first.status !== 'ok' || first.value.state === 'syncing') return first;
      items.splice(0, items.length, ...first.value.items);
      nextCursor = first.value.nextCursor;
      visited.clear();
      continue;
    }
    if (page.status !== 'ok') return page;
    if (page.value.ticket !== first.value.ticket || (!page.value.items.length && page.value.nextCursor)) {
      return { status: 'error', code: 'INVALID_ARGUMENT' };
    }
    items.push(...page.value.items);
    nextCursor = page.value.nextCursor;
  }
  return { status: 'ok', value: { ...first.value, items, nextCursor } };
}

async function recoverTarget(
  recover: NonNullable<FeedBlocksApi['recover']>, block: FeedBlockRef, org: string | null,
  ticket: string, live: () => boolean,
): Promise<FeedReadOutcome<FeedItem>> {
  const deadline = Date.now() + 25000;
  let active = ticket;
  while (live() && Date.now() < deadline) {
    const page = await recover({ ...block, ticket: active, org: org ?? undefined });
    if (page.status !== 'ok') return page;
    const { items, state, ticket: next } = page.value;
    if (!next || !live()) break;
    if (state !== 'syncing') {
      const item = items.find(row => feedBlockKey(row) === feedBlockKey(block) && (org === null || row.org === org));
      if (item) return { status: 'ok', value: item };
      return { status: 'error', code: state === 'complete' ? 'BLOCK_NOT_FOUND' : null };
    }
    active = next;
    await new Promise(resolve => setTimeout(resolve, 450));
  }
  return { status: 'error', code: null };
}

async function readTarget(
  feed: FeedBlocksApi, block: FeedBlockRef, org: string | null, live: () => boolean, ticket?: string, recovery?: RecoveryState,
): Promise<FeedReadOutcome<FeedGetAnswer>> {
  if (!feed.recover || !ticket || recovery === 'unpaired') return feed.get(block, org);
  const result = await recoverTarget(feed.recover, block, org, ticket, live);
  return result.status === 'ok' ? { status: 'ok', value: { item: result.value } } : result;
}

export function useFeedBlocksController(input: FeedControllerInput): { readonly model: FeedViewModel; readonly actions: FeedActions } {
  const { feed, route, viewedOrg, navigate, toast, notifyUnavailable } = input;
  const now = input.now ?? Date.now;
  const clipboard = input.clipboard === undefined ? defaultClipboard() : input.clipboard;
  const list: FeedList = feedListOf(route.filter);
  const key = filterKey(route.filter);
  const focusBlockKey = route.block ? feedBlockKey(route.block) : null;

  const recover = input.draftOwner ? feed?.recover : undefined;
  const [revision, setRevision] = useState(0);
  const accessScope = JSON.stringify([input.draftOwner, viewedOrg, input.restrictedGroups ?? [], revision]);
  const listKey = JSON.stringify([accessScope, key]);
  const [loaded, setState] = useState<ListState>(LOADING);
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const state = loadedKey === listKey ? visibleList(loaded, input.restrictedGroups) : LOADING;
  const [reload, setReload] = useState(0);
  const [pending, setPending] = useState<ReadonlyMap<string, { like: boolean; save: boolean; unpublish: boolean }>>(new Map());
  const [dialog, setShareDialog] = useState<{ blockKey: string; link: string } | null>(null);
  const shareDialog = dialog && state.items.some(item => feedBlockKey(item) === dialog.blockKey) ? dialog : null;
  const shareRequest = useRef<FeedItem | null>(null);
  const [copiedBlockKey, setCopiedBlockKey] = useState<string | null>(null);
  const [targetedBlockKey, setTargetedBlockKey] = useState<string | null>(null);
  const [focused, setFocused] = useState(windowFocused);
  const stateRef = useRef(state);
  stateRef.current = state;
  const routedBlock = useRef(route.block);
  routedBlock.current = route.block;
  const windowKey = JSON.stringify([input.draftOwner, viewedOrg, key]);
  const range = useRef({ key: windowKey, size: FEED_PAGE_SIZE });
  const generation = useRef(0);
  /* The list also refreshes itself, so only this tells whether the user left the view. */
  const activeAccess = useRef(accessScope);
  activeAccess.current = accessScope;
  const viewKey = useRef(listKey);
  viewKey.current = listKey;
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);

  const refreshAccess = useCallback(() => {
    generation.current += 1;
    setRevision(value => value + 1);
  }, []);

  const openingGroups = useRef(false);
  useEffect(() => {
    if (!feed || !input.watchGroupList) return undefined;
    openingGroups.current = true;
    let phase: 'subscribing' | 'active' | 'closed' = 'subscribing';
    const stop = input.watchGroupList(() => {
      if (phase === 'closed') return;
      openingGroups.current = false;
      if (phase === 'active') refreshAccess();
    });
    phase = 'active';
    return () => {
      phase = 'closed';
      openingGroups.current = false;
      stop();
    };
  }, [feed, input.watchGroupList, refreshAccess]);

  const setItems = useCallback((change: (items: readonly FeedItem[]) => readonly FeedItem[]) => {
    setState((current) => ({ ...current, items: change(current.items) }));
  }, []);

  const readRelated = useCallback(async () => {
    if (!feed) return null;
    return feed.related({ limit: 20, ...(viewedOrg === null ? {} : { org: viewedOrg }) });
  }, [feed, viewedOrg]);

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
    shareRequest.current = null;
    setShareDialog(null);
    setCopiedBlockKey(null);
    setTargetedBlockKey(null);
    if (range.current.key !== windowKey) range.current = { key: windowKey, size: FEED_PAGE_SIZE };
    const params = feedListParams(route.filter, viewedOrg);
    let timer: ReturnType<typeof setTimeout> | undefined;
    let failures = 0;
    let pairedUntil = 0;
    const readList = async (ticket?: string): Promise<FeedReadOutcome<ListState>> => {
      const size = range.current.size;
      const current = () => live && viewKey.current === listKey;
      if (!params) {
        const outcome = await readWindow(size, (limit, cursor) => feed.related({ limit,
          ...(viewedOrg === null ? {} : { org: viewedOrg }), ...(cursor ? { cursor } : {}) }), current);
        if (outcome.status !== 'ok') return outcome;
        const { items, nextCursor } = outcome.value;
        return { status: 'ok', value: { ...LOADING, status: items.length ? 'ready' : 'empty', related: items, nextCursor } };
      }
      const query = { org: params.org, tag: params.tag, conversationId: params.conversationId };
      const localWindow = () => readWindow(size, (limit, cursor) =>
        feed.list({ ...params, limit, ...(cursor ? { cursor } : {}) }), current);
      const outcome = params.list === 'all' && recover
        ? await readWindow(size, (limit, cursor, active = ticket) => recover({ ...query, limit,
          ...(cursor ? { cursor } : {}), ...(active ? { ticket: active } : {}) }), current)
        : await localWindow();
      if (outcome.status !== 'ok') return outcome;
      const page = outcome.value;
      const recovery = 'state' in page ? page.state : page.partial ? 'partial' : undefined;
      const active = 'ticket' in page ? page.ticket : undefined;
      const syncing = recovery === 'syncing';
      let items = page.items;
      if (syncing && page.nextCursor && size > 100 && current()) {
        const local = await localWindow();
        if (local.status !== 'ok') return local;
        items = local.value.items;
      }
      if (syncing && Date.now() < pairedUntil) {
        const present = new Set(items.map(feedBlockKey));
        const paired = stateRef.current.items.filter(item => isPairedOnly(item)
          && !present.has(feedBlockKey(item)));
        if (paired.length) items = [...items, ...paired].sort((a, b) => b.publishedAtMs - a.publishedAtMs);
      }
      const block = routedBlock.current;
      if (current() && block && stateRef.current.status !== 'loading' && !items.some(item => feedBlockKey(item) === feedBlockKey(block))) {
        const focused = () => current() && routedBlock.current !== undefined && feedBlockKey(block) === feedBlockKey(routedBlock.current);
        const target = syncing ? await feed.get(block, viewedOrg) : await readTarget(feed, block, viewedOrg, focused, active, recovery);
        if (target.status === 'ok' && focused()) {
          items = [target.value.item, ...items];
        }
        if (target.status === 'error' && target.code === NOT_JOINED) return target;
        if (target.status === 'error' && target.code === 'CONVERSATION_NOT_MEMBER') {
          items = items.filter(item => item.conversationId !== block.conversationId);
        }
      }
      return { status: 'ok', value: { ...LOADING, status: items.length ? 'ready' : 'empty', items, recovery,
        ticket: active, nextCursor: syncing ? null : page.nextCursor, total: recovery === 'partial' ? null : page.total } };
    };
    const update = async (ticket?: string): Promise<void> => {
      const start = generation.current;
      const retry = () => { timer = setTimeout(() => void update(ticket), 450); };
      if (stateRef.current.loadingMore) return retry();
      const outcome = await readList(ticket);
      if (!live || viewKey.current !== listKey) return;
      if (generation.current !== start || stateRef.current.loadingMore) return retry();
      if (outcome.status !== 'ok') {
        setState({ ...LOADING, ...failedRead(outcome) });
        return;
      }
      const page = outcome.value;
      generation.current += 1;
      setState(page);
      if (!page.ticket && input.watchGroupList && page.recovery !== 'partial' && !page.items.some(isGroupProjection)) return;
      const syncing = page.recovery === 'syncing';
      if (!syncing) pairedUntil = Date.now() + 25000;
      failures = page.recovery === 'partial' ? failures + 1 : 0;
      const delay = syncing ? 450 : failures ? Math.min(30000, 2500 * 2 ** failures) : 15000;
      timer = setTimeout(() => void update(syncing ? page.ticket : undefined), delay);
    };
    if (openingGroups.current) {
      timer = setTimeout(() => {
        if (!openingGroups.current) return;
        openingGroups.current = false;
        void update();
      }, 150);
    } else if (input.watchGroupList) {
      queueMicrotask(() => { if (live) void update(); });
    } else void update();
    return () => { live = false; clearTimeout(timer); };
  }, [feed, key, viewedOrg, listKey, windowKey, reload, failedRead, recover, input.watchGroupList]);

  const loadMore = useCallback(() => {
    const current = stateRef.current;
    if (!feed || current.nextCursor === null || current.loadingMore) return;
    const cursor = current.nextCursor;
    generation.current += 1;
    const started = generation.current;
    setState((s) => ({ ...s, loadingMore: true }));
    const params = feedListParams(route.filter, viewedOrg, cursor);
    const done = (outcome: FeedReadOutcome<unknown>, change: (s: ListState) => Partial<ListState>) => {
      if (!mounted.current || generation.current !== started) return;
      if (outcome.status === 'ok') range.current.size += FEED_PAGE_SIZE;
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
    const more = current.ticket && recover
      ? recover({ cursor, ticket: current.ticket, org: params.org, tag: params.tag,
        conversationId: params.conversationId, limit: params.limit })
      : feed.list(params);
    void more.then((outcome) => {
      if (outcome.status === 'error' && outcome.code === 'INVALID_ARGUMENT') {
        if (mounted.current && generation.current === started) setReload(value => value + 1);
        return;
      }
      done(outcome, (s) => {
        if (outcome.status !== 'ok') return {};
        const known = new Set(s.items.map((item) => feedBlockKey(item)));
        return {
          items: [...s.items, ...outcome.value.items.filter((item) => !known.has(feedBlockKey(item)))],
          nextCursor: outcome.value.nextCursor,
          total: outcome.value.total,
        };
      });
    });
  }, [feed, refused, route.filter, toast, viewedOrg, recover]);

  const reread = useCallback(async (
    block: FeedBlockRef, announceGone = true, view = viewKey.current,
  ): Promise<boolean | null> => {
    if (!feed || viewKey.current !== view) return null;
    const blockKey = feedBlockKey(block);
    const outcome = await feed.get(block, viewedOrg);
    if (!mounted.current || viewKey.current !== view) return null;
    if (outcome.status === 'ok') {
      const fresh = outcome.value.item;
      setState((s) => {
        const removed = (list === 'liked' && fresh.liked === false)
          || (list === 'saved' && fresh.saved === false);
        return removed
          ? withoutItem(s, blockKey)
          : { ...s, items: s.items.map((item) => (feedBlockKey(item) === blockKey ? fresh : item)) };
      });
      return true;
    }
    if (outcome.status === 'error' && outcome.code === 'DAEMON_UNAVAILABLE'
      && stateRef.current.items.some(item => feedBlockKey(item) === blockKey && isGroupProjection(item))) {
      setRevision(value => value + 1);
      return false;
    }
    if (outcome.status === 'error' && isBlockGone(outcome.code)) {
      setState((s) => withoutItem(s, blockKey));
      if (announceGone) toast(FEED_COPY.postUnavailable);
      return true;
    }
    return false;
  }, [feed, list, toast, viewedOrg]);

  const reportUnknownWrite = useCallback(async (block: FeedBlockRef, view: string) => {
    const rereadSucceeded = await reread(block, false, view);
    if (!mounted.current) return;
    toast(rereadSucceeded ? FEED_COPY.unknownWriteRead : FEED_COPY.unknownWriteReadFailed);
  }, [reread, toast]);

  const itemOf = (blockKey: string) => stateRef.current.items.find((item) => feedBlockKey(item) === blockKey);

  const markPending = useCallback((blockKey: string, field: 'like' | 'save' | 'unpublish', value: boolean) => {
    setPending((current) => {
      const next = new Map(current);
      next.set(blockKey, { ...(current.get(blockKey) ?? NO_PENDING), [field]: value });
      return next;
    });
  }, []);

  const toggle = useCallback((blockKey: string, field: 'like' | 'save') => {
    const item = stateRef.current.items.find((entry) => feedBlockKey(entry) === blockKey);
    if (!feed || !item || pending.get(blockKey)?.[field]) return;
    if (item.remoteOnly && (field === 'like' || !isGroupProjection(item))) return;
    const block: FeedBlockRef = { conversationId: item.conversationId, blockId: item.blockId };
    const started = generation.current;
    const view = viewKey.current;
    markPending(blockKey, field, true);
    const request: Promise<FeedWriteOutcome<{ liked?: boolean; likeCount?: number; saved?: boolean }>> = field === 'like'
      ? feed.setLiked(block, !item.liked)
      : feed.setSaved(block, !item.saved);
    void request.then((outcome) => {
      if (!mounted.current) return;
      markPending(blockKey, field, false);
      if (item.remoteOnly && (viewKey.current !== view || generation.current !== started)) return;
      if (outcome.status === 'accepted') {
        const value = outcome.value;
        const removed = generation.current === started && (
          (field === 'like' && list === 'liked' && value.liked === false)
          || (field === 'save' && list === 'saved' && value.saved === false));
        if (removed) {
          setState((s) => withoutItem(s, blockKey));
          return;
        }
        setItems((items) => items.map((entry) => (feedBlockKey(entry) !== blockKey ? entry : field === 'like'
          ? { ...entry, liked: value.liked ?? entry.liked, likeCount: value.likeCount ?? entry.likeCount }
          : { ...entry, saved: value.saved ?? entry.saved })));
        return;
      }
      if (outcome.status === 'method-refused') {
        refused(field === 'like' ? '喜欢' : '收藏', outcome);
        return;
      }
      if (outcome.status === 'unknown') {
        void reportUnknownWrite(block, view);
        return;
      }
      toast(FEED_COPY.writeFailed);
      void reread(block, true, view);
    });
  }, [feed, list, markPending, pending, refused, reread, reportUnknownWrite, setItems, toast]);

  const unpublish = useCallback((blockKey: string) => {
    const item = stateRef.current.items.find((entry) => feedBlockKey(entry) === blockKey);
    if (!feed || !item || item.remoteOnly || !item.canUnpublish || pending.get(blockKey)?.unpublish) return;
    const block: FeedBlockRef = { conversationId: item.conversationId, blockId: item.blockId };
    const view = viewKey.current;
    markPending(blockKey, 'unpublish', true);
    void feed.setPublished({ conversationId: item.conversationId, blockId: item.blockId, published: false }).then((outcome) => {
      if (!mounted.current) return;
      markPending(blockKey, 'unpublish', false);
      if (outcome.status === 'accepted') {
        if (viewKey.current === view && outcome.value.published === false) {
          setState((s) => withoutItem(s, blockKey));
        }
        toast(FEED_COPY.unpublished);
        void refreshFeedStatus(feed, viewedOrg);
        return;
      }
      if (outcome.status === 'method-refused') {
        refused('下架', outcome);
        return;
      }
      if (outcome.status === 'unknown') {
        void reportUnknownWrite(block, view).then(() => {
          if (mounted.current) void refreshFeedStatus(feed, viewedOrg);
        });
        return;
      }
      toast(FEED_COPY.writeFailed);
      void reread(block, true, view);
    });
  }, [feed, markPending, pending, refused, reread, reportUnknownWrite, toast, viewedOrg]);

  const markBlockRead = useCallback((blockKey: string) => {
    const item = stateRef.current.items.find((entry) => feedBlockKey(entry) === blockKey);
    if (!feed || !item || (item.remoteOnly && !isGroupProjection(item))) return;
    const view = viewKey.current;
    const scope = activeAccess.current;
    void feed.markRead([{ conversationId: item.conversationId, blockId: item.blockId }]).then((outcome) => {
      if (!mounted.current || activeAccess.current !== scope) return;
      if (outcome.status === 'unknown') {
        const rereadResult = viewKey.current === view
          ? reread({ conversationId: item.conversationId, blockId: item.blockId }, false, view)
          : Promise.resolve(null);
        void rereadResult.then(() => {
          if (mounted.current) void refreshFeedStatus(feed, viewedOrg);
        });
        return;
      }
      if (outcome.status !== 'accepted') return;
      const cleared = new Set(outcome.value.cleared.map((entry) => feedBlockKey(entry)));
      setItems((items) => items.map((entry) => (cleared.has(feedBlockKey(entry)) ? { ...entry, unread: false } : entry)));
      void refreshFeedStatus(feed, viewedOrg);
    });
  }, [feed, reread, setItems, viewedOrg]);

  const markRelatedRead = useCallback((eventId: string) => {
    const event = stateRef.current.related.find((item) => item.eventId === eventId);
    if (!feed || !event) return;
    const view = viewKey.current;
    void feed.markRead([{ conversationId: event.conversationId, blockId: event.messageId }]).then((outcome) => {
      if (!mounted.current) return;
      if (outcome.status === 'unknown') {
        const relatedResult = viewKey.current === view ? readRelated() : Promise.resolve(null);
        void relatedResult.then((fresh) => {
          if (!mounted.current) return;
          if (fresh !== null && viewKey.current === view && fresh.status === 'ok') {
            setState((s) => ({ ...s, related: refreshRelated(s.related, fresh.value.items) }));
          }
          void refreshFeedStatus(feed, viewedOrg);
        });
        return;
      }
      if (outcome.status !== 'accepted') return;
      const cleared = new Set(outcome.value.cleared.map((entry) => feedBlockKey(entry)));
      setState((s) => ({
        ...s,
        related: s.related.map((item) => (
          cleared.has(feedBlockKey({ conversationId: item.conversationId, blockId: item.messageId }))
            ? { ...item, unread: false } : item
        )),
      }));
      void refreshFeedStatus(feed, viewedOrg);
    });
  }, [feed, readRelated, viewedOrg]);

  const markBlockReadRef = useRef(markBlockRead);
  markBlockReadRef.current = markBlockRead;
  const markRelatedReadRef = useRef(markRelatedRead);
  markRelatedReadRef.current = markRelatedRead;
  const blockDwell = useRef<DwellTracker | null>(null);
  const relatedDwell = useRef<DwellTracker | null>(null);
  const gateOpen = focused && !input.popoverOpen;
  useEffect(() => {
    blockDwell.current = createDwellTracker({ onDwell: (id) => markBlockReadRef.current(id), gate: gateOpen });
    relatedDwell.current = createDwellTracker({ onDwell: (id) => markRelatedReadRef.current(id), gate: gateOpen });
    return () => {
      blockDwell.current?.dispose();
      relatedDwell.current?.dispose();
      blockDwell.current = null;
      relatedDwell.current = null;
    };
  }, [listKey]);
  useEffect(() => {
    blockDwell.current?.setGate(gateOpen);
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
    const block = route.block;
    if (!feed || block === undefined || state.status === 'loading' || state.status === 'unavailable' || state.recovery === 'syncing') return;
    if (targeted.current?.route === route && targeted.current.listKey === listKey) return;
    targeted.current = { route, listKey };
    const blockKey = feedBlockKey(block);
    if (stateRef.current.items.some((item) => feedBlockKey(item) === blockKey)) {
      setTargetedBlockKey(blockKey);
      return;
    }
    const started = generation.current;
    const live = () => mounted.current && generation.current === started && routedBlock.current !== undefined
      && feedBlockKey(routedBlock.current) === blockKey;
    void readTarget(feed, block, viewedOrg, live, state.ticket, state.recovery).then((outcome) => {
      if (!live()) return;
      if (outcome.status === 'ok') {
        const item = outcome.value.item;
        setState((s) => ({
          ...s,
          status: 'ready',
          items: s.items.some((entry) => feedBlockKey(entry) === blockKey) ? s.items : [item, ...s.items],
        }));
        setTargetedBlockKey(blockKey);
      } else if (outcome.status === 'method-refused') {
        refused('动态', outcome);
      } else if (outcome.code === NOT_JOINED) {
        setState({ ...LOADING, status: 'unavailable', errorText: FEED_COPY.notJoined });
      } else {
        toast(isBlockGone(outcome.code) ? FEED_COPY.postUnavailable : FEED_COPY.loadFailed);
      }
    });
  }, [feed, listKey, refused, route, state.status, state.recovery, state.ticket, recover, toast, viewedOrg]);

  useEffect(() => {
    if (targetedBlockKey === null) return undefined;
    const timer = setTimeout(() => { if (mounted.current) setTargetedBlockKey(null); }, FEED_TARGET_MS);
    return () => clearTimeout(timer);
  }, [targetedBlockKey]);

  const landed = useRef<string | null>(null);
  const waitingForList = recover && (state.status === 'loading' || state.recovery === 'syncing' || state.loadingMore);
  useEffect(() => {
    const ref = route.shareLink;
    if (ref === undefined) {
      landed.current = null;
      return undefined;
    }
    if (!feed || landed.current === ref) return undefined;
    if (waitingForList) return undefined;
    landed.current = ref;
    if (!isFeedRef(ref)) {
      toast(FEED_COPY.refInvalid);
      navigate(feedRoute());
      return undefined;
    }
    let live = true;
    let answered = false;
    let localMiss = false;
    const started = generation.current;
    const current = () => live && mounted.current && viewKey.current === listKey;
    const resolve = async () => {
      if (!recover || !state.ticket || state.recovery === 'unpaired') return feed.resolveRef(ref);
      const [, conversationId, blockId] = ref.slice('mobe://'.length).split('/');
      const group = conversationId.startsWith('g.');
      if (group) {
        const local = await feed.resolveRef(ref);
        if (local.status !== 'error' || !['CONVERSATION_NOT_FOUND', 'BLOCK_NOT_FOUND'].includes(local.code ?? '')) return local;
        localMiss = true;
        if (current()) {
          const target = feedBlockKey({ conversationId, blockId });
          setState(previous => {
            if (local.code === 'CONVERSATION_NOT_FOUND') return visibleList(previous, [conversationId], true);
            if (previous.items.some(item => feedBlockKey(item) === target && isPairedOnly(item))) return previous;
            return withoutItem(previous, target);
          });
        }
      }
      const result = await recoverTarget(recover, { conversationId, blockId }, viewedOrg, state.ticket, current);
      if (result.status !== 'ok') return result;
      const item = result.value;
      if (item.ref !== ref || (group && !isPairedOnly(item))) {
        return { status: 'error' as const, code: 'BLOCK_NOT_FOUND' };
      }
      return { ...result, recovered: item };
    };
    void resolve().then((outcome) => {
      answered = true;
      if (!current()) return;
      if (outcome.status === 'ok') {
        if (viewedOrg !== null && outcome.value.org !== null && outcome.value.org !== viewedOrg) {
          toast(FEED_COPY.orgMismatch);
          navigate(feedRoute());
          return;
        }
        if ('recovered' in outcome) {
          if (generation.current !== started) {
            landed.current = null;
            refreshAccess();
            return;
          }
          const item = outcome.recovered;
          const target = feedBlockKey(item);
          setState(previous => {
            const items = previous.items.slice();
            const index = items.findIndex(row => feedBlockKey(row) === target);
            if (index < 0) items.unshift(item);
            else items[index] = item;
            return { ...previous, status: 'ready', items };
          });
        }
        navigate(feedRoute(undefined, { conversationId: outcome.value.conversationId, blockId: outcome.value.blockId }));
        return;
      }
      if (localMiss || isBlockGone(outcome.code)) refreshAccess();
      if (outcome.status === 'method-refused') refused('动态', outcome);
      else toast(refFailureCopy(outcome.code));
      navigate(feedRoute());
    });
    return () => {
      live = false;
      if (!answered && landed.current === ref) landed.current = null;
    };
  }, [feed, navigate, refused, route.shareLink, toast, viewedOrg, recover, state.recovery, waitingForList, state.ticket, refreshAccess, listKey]);

  useEffect(() => {
    if (copiedBlockKey === null) return undefined;
    const timer = setTimeout(() => { if (mounted.current) setCopiedBlockKey(null); }, FEED_COPIED_MS);
    return () => clearTimeout(timer);
  }, [copiedBlockKey]);

  const reply = useFeedReply({
    feed,
    post: input.reply,
    accessScope,
    draftScope: input.draftOwner ? JSON.stringify([input.draftOwner, viewedOrg]) : undefined,
    toast,
    notifyUnavailable,
    onSent: (block) => { void reread(block); },
  });

  const groups = useRef(new Map<string, FeedItem>());
  useEffect(() => {
    const visible = new Map(state.items.filter(isGroupProjection).map(item => [feedBlockKey(item), item]));
    for (const [id, old] of groups.current) {
      const item = visible.get(id);
      if (item && item.publishedAtMs === old.publishedAtMs && item.publishedBy.id === old.publishedBy.id) continue;
      if (shareRequest.current && feedBlockKey(shareRequest.current) === id) shareRequest.current = null;
      setShareDialog(current => current?.blockKey === id ? null : current);
      setCopiedBlockKey(current => current === id ? null : current);
      reply.discard(id);
    }
    groups.current = visible;
  }, [state.items, reply.discard]);

  const avatarKeys = useMemo(
    () => feedAvatarKeys(state.items, reply.allReplies, state.related),
    [state.items, state.related, reply.allReplies],
  );
  const avatars = useAvatars(input.avatar, avatarKeys);

  const share = useCallback((blockKey: string) => {
    const item = stateRef.current.items.find((entry) => feedBlockKey(entry) === blockKey);
    if (!item || (item.remoteOnly && !isGroupProjection(item))) return;
    const view = viewKey.current;
    shareRequest.current = item;
    const current = () => mounted.current && shareRequest.current === item && viewKey.current === view
      && stateRef.current.items.some(entry => feedBlockKey(entry) === blockKey && entry.ref === item.ref);
    const open = () => setShareDialog({ blockKey, link: item.ref });
    if (!clipboard) {
      open();
      return;
    }
    clipboard.writeText(item.ref).then(
      () => { if (current()) setCopiedBlockKey(blockKey); },
      () => { if (current()) open(); },
    );
  }, [clipboard]);

  const copyShareLink = useCallback(() => {
    const dialog = shareDialog;
    if (!dialog || !clipboard) return;
    const request = shareRequest.current;
    clipboard.writeText(dialog.link).then(() => {
      if (!mounted.current || shareRequest.current !== request) return;
      setShareDialog(null);
      setCopiedBlockKey(dialog.blockKey);
    }, () => {});
  }, [clipboard, shareDialog]);

  const openSource = useCallback((blockKey: string) => {
    const item = stateRef.current.items.find((entry) => feedBlockKey(entry) === blockKey);
    if (!item || (item.remoteOnly && !isGroupProjection(item))) return;
    navigate({ page: 'chat', conversationId: item.conversationId, focusMessageId: item.blockId });
  }, [navigate]);

  const nowMs = now();
  const sourceName = route.filter?.kind === 'conversation' && state.items[0]
    ? { kind: state.items[0].conversationKind, title: state.items[0].conversationTitle }
    : null;
  const model: FeedViewModel = {
    status: feed ? state.status : 'unavailable',
    recovery: state.recovery,
    header: feedHeader(route.filter, state.total, sourceName),
    cards: list === 'related' ? [] : state.items.map((item) => {
      const blockKey = feedBlockKey(item);
      return toCardViewModel(item, {
        list,
        nowMs,
        avatars,
        pending: pending.get(blockKey) ?? NO_PENDING,
        targeted: targetedBlockKey === blockKey,
        replies: reply.repliesFor(item, (reply.threads.get(blockKey)?.replies ?? []).map((entry) => toReplyItem(entry, avatars))),
      });
    }),
    related: list === 'related' ? state.related.map((event) => toRelatedItem(event, nowMs, avatars)) : [],
    focusBlockKey,
    hasMore: state.nextCursor !== null,
    loadingMore: state.loadingMore,
    shareDialog,
    copiedBlockKey,
    errorText: state.errorText,
  };

  const actions: FeedActions = feed ? {
    onSelectList: (next) => navigate(routeForList(next)),
    onOpenRelated: (eventId) => {
      const event = stateRef.current.related.find((item) => item.eventId === eventId);
      if (!event) return;
      const block: FeedBlockRef = { conversationId: event.conversationId, blockId: event.blockId };
      reply.open(block, { messageId: event.messageId, author: event.from.displayName });
      navigate(feedRoute(undefined, block));
    },
    onRelatedVisible: (eventId, visible) => {
      const event = stateRef.current.related.find((item) => item.eventId === eventId);
      if (event?.unread) relatedDwell.current?.visible(eventId, visible);
    },
    onTag: (tag) => navigate(feedRoute({ kind: 'tag', tag })),
    onClearFilter: () => navigate(feedRoute()),
    onOpenSource: openSource,
    onOpenComment: (blockKey, messageId) => {
      const item = itemOf(blockKey);
      if (!item || (item.remoteOnly && !isGroupProjection(item))) return;
      if (!reply.threads.get(blockKey)?.replies.some(row => row.messageId === messageId)) return;
      navigate({ page: 'chat', conversationId: item.conversationId, focusMessageId: messageId });
    },
    onOpenBlock: (blockKey) => {
      const item = itemOf(blockKey);
      if (item) navigate(feedRoute(undefined, { conversationId: item.conversationId, blockId: item.blockId }));
    },
    onToggleLike: (blockKey) => toggle(blockKey, 'like'),
    onToggleSave: (blockKey) => toggle(blockKey, 'save'),
    onUnpublish: unpublish,
    onShare: share,
    onCopyShareLink: clipboard ? copyShareLink : undefined,
    onCloseShare: () => setShareDialog(null),
    onToggleReplies: (blockKey) => {
      const item = itemOf(blockKey);
      if (item && (!item.remoteOnly || isGroupProjection(item))) reply.toggle({ conversationId: item.conversationId, blockId: item.blockId });
    },
    onRetryReplies: reply.retry,
    onReplyTo: reply.replyTo,
    onDraftChange: input.reply ? reply.setDraft : undefined,
    onSubmitReply: input.reply ? (blockKey) => {
      const item = itemOf(blockKey);
      if (item && !item.remoteOnly) reply.submit(item);
    } : undefined,
    onCardVisible: (blockKey, visible) => {
      if (itemOf(blockKey)?.unread) blockDwell.current?.visible(blockKey, visible);
    },
    onLoadMore: loadMore,
    onRetry: () => setReload((value) => value + 1),
  } : {};

  return { model, actions };
}
