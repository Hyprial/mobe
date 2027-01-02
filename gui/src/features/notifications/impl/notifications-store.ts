/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.1, §1.10, §2 store):
 * - One store per port object (WeakMap), read through `useSyncExternalStore`, so the bell badge, the popover and
 *   the page show the same list and the same count.
 * - The badge is `notifications.status.unseenCount`. It polls every 15 s while the document is visible and a badge
 *   is subscribed, and reads at once when the document becomes visible again; hidden, it stops.
 * - Opening the popover loads the first page. A row is marked seen only after its target has been presented through
 *   a validated one-shot binding. The answer's `unseenCount` becomes the badge. After a failed or unknown `seen`
 *   the status is read again; nothing is resent.
 * - A refused method or a failure leaves the badge at 0; the list shows its error with 「重试」.
 * - `load` answers whether it produced the current list, so the popover marks seen only what a successful load
 *   showed; `markSeen` also needs a ready list, never stale rows behind an error.
 * - A target acknowledgement is a one-shot session binding keyed by the confirmed account and monotonic
 *   navigation instance. A late response, account switch, or different navigation cannot consume it.
 * - Status reads carry a generation and a `seen` answer starts a new one: a poll sent before it and answered after
 *   it would put the old count back on the badge.
 * - `loadMore` answers the outcome of the next page so the controller can say a failure or report a refusal.
 */
import { useCallback, useSyncExternalStore } from 'react';
import type { NoticeItem, NotificationsOutcome, NotificationsPort } from './notifications-api';
import type { NotificationsStatus } from './notifications-view-model';

export const NOTIFICATIONS_POLL_MS = 15_000;
export const NOTIFICATIONS_PAGE_SIZE = 20;

export interface NotificationsState {
  readonly status: NotificationsStatus;
  readonly items: readonly NoticeItem[];
  readonly nextCursor: string | null;
  readonly loadingMore: boolean;
  readonly unseenCount: number;
  readonly refusal: { readonly code: string; readonly source: string } | null;
  readonly markingAllSeen: boolean;
  readonly unseenOnly: boolean;
}

export interface NotificationsStore {
  readonly get: () => NotificationsState;
  readonly subscribe: (listener: () => void) => () => void;
  readonly load: (unseenOnly?: boolean) => Promise<boolean>;
  readonly loadMore: () => Promise<NotificationsOutcome<unknown> | null>;
  readonly markSeen: (eventId: string) => Promise<void>;
  readonly markSeenWhenReady: (eventId: string, isLive?: () => boolean) => void;
  readonly presentationToken: (eventId: string) => number | null;
  readonly isPresentationTokenCurrent: (token: number, eventId: string) => boolean;
  readonly markAllSeen: () => Promise<void>;
  readonly refreshStatus: () => Promise<void>;
  readonly watchBadge: () => () => void;
}

const INITIAL: NotificationsState = {
  status: 'loading',
  items: [],
  nextCursor: null,
  loadingMore: false,
  unseenCount: 0,
  refusal: null,
  markingAllSeen: false,
  unseenOnly: false,
};

const stores = new WeakMap<NotificationsPort, NotificationsStore>();
interface PendingNotification {
  readonly sessionIdentity: string;
  readonly sessionGeneration: string;
  readonly navigationInstance: number;
  readonly route: string;
  readonly orgId?: string;
  readonly spaceId?: string;
  readonly id: string;
  readonly present: (id: string, isLive?: () => boolean) => void;
}

const pendingBySession = new Map<string, PendingNotification>();

function pendingSessionKey(sessionIdentity: string, sessionGeneration?: string | null): string {
  return `${sessionIdentity}\u0000${sessionGeneration ?? ''}`;
}

export function registerPendingNotification(
  sessionIdentity: string | null | undefined,
  navigationInstance: number,
  route: string,
  id: string,
  present: (id: string, isLive?: () => boolean) => void,
  target?: { readonly orgId: string; readonly spaceId: string | null },
  sessionGeneration?: string | null,
): void {
  if (!sessionIdentity) return;
  const key = pendingSessionKey(sessionIdentity, sessionGeneration);
  for (const existingKey of pendingBySession.keys()) {
    if (existingKey !== key) pendingBySession.delete(existingKey);
  }
  pendingBySession.set(key, {
      sessionIdentity,
      sessionGeneration: sessionGeneration ?? '',
      navigationInstance,
      route,
      orgId: target?.orgId,
      spaceId: target?.spaceId ?? undefined,
      id,
      present,
  });
}

export function hasPendingNotification(
  sessionIdentity: string | null | undefined,
  navigationInstance: number,
  route: string,
  sessionGeneration?: string | null,
): boolean {
  if (!sessionIdentity) return false;
  const pending = pendingBySession.get(pendingSessionKey(sessionIdentity, sessionGeneration));
  return pending?.sessionIdentity === sessionIdentity
    && pending.sessionGeneration === (sessionGeneration ?? '')
    && pending.navigationInstance === navigationInstance
    && pending.route === route;
}

export function pendingNotificationTarget(
  sessionIdentity: string | null | undefined,
  navigationInstance: number,
  route: string,
  sessionGeneration?: string | null,
): { readonly orgId: string; readonly spaceId: string | null } | null {
  if (!sessionIdentity) return null;
  const pending = pendingBySession.get(pendingSessionKey(sessionIdentity, sessionGeneration));
  if (
    !pending
    || pending.sessionIdentity !== sessionIdentity
    || pending.sessionGeneration !== (sessionGeneration ?? '')
    || pending.navigationInstance !== navigationInstance
    || pending.route !== route
    || pending.orgId === undefined
  ) return null;
  return { orgId: pending.orgId, spaceId: pending.spaceId ?? null };
}

export interface MemberPresentationProof {
  readonly orgId: string;
  readonly spaceId: string;
  readonly readable: boolean;
}

export function presentPendingNotification(
  sessionIdentity: string | null | undefined,
  navigationInstance: number,
  route: string,
  proof?: MemberPresentationProof,
  sessionGeneration?: string | null,
  isLive?: () => boolean,
): void {
  const key = sessionIdentity ? pendingSessionKey(sessionIdentity, sessionGeneration) : null;
  const pending = key ? pendingBySession.get(key) : undefined;
  if (
    !pending
    || !sessionIdentity
    || pending.sessionIdentity !== sessionIdentity
    || pending.sessionGeneration !== (sessionGeneration ?? '')
    || pending.navigationInstance !== navigationInstance
    || pending.route !== route
    || (pending.orgId !== undefined
      && (!proof
        || pending.orgId !== proof.orgId
        || pending.spaceId === undefined
        || pending.spaceId !== proof.spaceId
        || !proof.readable))
  ) return;
  const current = pending;
  pendingBySession.delete(key!);
  current.present(current.id, isLive);
}

function hidden(): boolean {
  return typeof document !== 'undefined' && document.visibilityState === 'hidden';
}

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => { setTimeout(resolve, ms); });
}

function retryableStatusFailure<T>(outcome: NotificationsOutcome<T>): boolean {
  return outcome.status === 'error'
    && outcome.code === 'HTTP_BUSY'
    && outcome.dispatch === 'not-dispatched';
}

function createStore(port: NotificationsPort): NotificationsStore {
  let state = INITIAL;
  let listGeneration = 0;
  let statusGeneration = 0;
  let badgeWatchers = 0;
  let timer: ReturnType<typeof setInterval> | null = null;
  const listeners = new Set<() => void>();

  const set = (next: Partial<NotificationsState>) => {
    state = { ...state, ...next };
    for (const listener of listeners) listener();
  };

  let seenThroughSeq: number | null = null;
  const confirmedSeenIds = new Set<string>();
  let nextPresentationToken = 1;
  const presentationTokens = new Map<string, number>();
  let loadingMoreGeneration: number | null = null;
  let seenMutationGeneration = 0;
  let lastListedMutationGeneration = 0;
  let postMutationListObserved = false;
  let lastAppliedStatusMutation = -1;
  const inFlightSeen = new Map<string, Promise<void>>();
  const batchBlockedIds = new Set<string>();
  const activeBatchIds = new Set<string>();
  const pendingSeen = new Map<string, { readonly generation: number; readonly isLive: () => boolean }>();
  const knownSeqById = new Map<string, number>();

  const applySeenBoundary = (items: readonly NoticeItem[]): readonly NoticeItem[] => (
    seenThroughSeq === null
      ? items
      : items.map((item) => (item.seq <= seenThroughSeq! && item.unseen ? { ...item, unseen: false } : item))
  );

  const applyConfirmedSeen = (items: readonly NoticeItem[]): readonly NoticeItem[] => (
    applySeenBoundary(items).map((item) => confirmedSeenIds.has(item.id) && item.unseen ? { ...item, unseen: false } : item)
  );

  const visibleItems = (items: readonly NoticeItem[], unseenOnly = state.unseenOnly): readonly NoticeItem[] => {
    const confirmed = applyConfirmedSeen(items);
    return unseenOnly ? confirmed.filter((item) => item.unseen) : confirmed;
  };

  const localUnseenCount = (): number => state.items.filter((item) => item.unseen).length;

  const refreshStatus = async () => {
    const generation = ++statusGeneration;
    const mutationAtStart = seenMutationGeneration;
    let outcome = await port.status();
    for (let delay = 250; retryableStatusFailure(outcome) && delay <= NOTIFICATIONS_POLL_MS; delay *= 2) {
      await sleep(delay);
      if (generation !== statusGeneration) return;
      outcome = await port.status();
    }
    if (generation !== statusGeneration) return;
    if (outcome.status === 'ok') {
      lastAppliedStatusMutation = Math.max(lastAppliedStatusMutation, mutationAtStart);
      const localFloor = state.status === 'error' ? 0 : postMutationListObserved ? localUnseenCount() : 0;
      set({ unseenCount: Math.max(outcome.value.unseenCount, localFloor) });
    }
  };

  const load = async (unseenOnly = state.unseenOnly) => {
    const filterChanged = state.unseenOnly !== unseenOnly;
    const generation = ++listGeneration;
    const mutationAtStart = seenMutationGeneration;
    statusGeneration += 1;
    if (filterChanged) {
      pendingSeen.clear();
      presentationTokens.clear();
    }
    loadingMoreGeneration = null;
    set({ status: 'loading', refusal: null, unseenOnly, loadingMore: false });
    const outcome = await port.list({ limit: NOTIFICATIONS_PAGE_SIZE, ...(unseenOnly ? { unseenOnly: true } : {}) });
    if (generation !== listGeneration) return false;
    if (outcome.status === 'method-refused') {
      pendingSeen.clear();
      presentationTokens.clear();
      set({ status: 'unavailable', items: [], nextCursor: null, refusal: { code: outcome.code, source: outcome.source } });
      return false;
    }
    if (outcome.status === 'error') {
      pendingSeen.clear();
      presentationTokens.clear();
      set({ status: 'error' });
      return false;
    }
    const { items, nextCursor } = outcome.value;
    for (const item of items) knownSeqById.set(item.id, item.seq);
    const visible = visibleItems(items, unseenOnly);
    const unseenIds = new Set(visible.filter((item) => item.unseen).map((item) => item.id));
    const visibleById = new Map(visible.map((item) => [item.id, item] as const));
    for (const id of presentationTokens.keys()) {
      const item = visibleById.get(id);
      if (item && !item.unseen) presentationTokens.delete(id);
    }
    for (const id of unseenIds) {
      if (!presentationTokens.has(id)) presentationTokens.set(id, nextPresentationToken++);
    }
    if (activeBatchIds.size === 0) batchBlockedIds.clear();
    if (mutationAtStart > lastListedMutationGeneration) {
      lastListedMutationGeneration = mutationAtStart;
      postMutationListObserved = true;
    }
    const localCount = visible.filter((item) => item.unseen).length;
    set({
      status: visible.length === 0 && nextCursor === null ? 'empty' : 'ready',
      items: visible,
      nextCursor,
      unseenCount: visible.length === 0 && nextCursor === null ? 0 : Math.max(state.unseenCount, localCount),
    });
    drainPendingSeen();
    return true;
  };

  const loadMore = async (): Promise<NotificationsOutcome<unknown> | null> => {
    if (state.nextCursor === null || state.loadingMore) return null;
    const generation = listGeneration;
    const mutationAtStart = seenMutationGeneration;
    const cursor = state.nextCursor;
    statusGeneration += 1;
    loadingMoreGeneration = generation;
    set({ loadingMore: true });
    const outcome = await port.list({ limit: NOTIFICATIONS_PAGE_SIZE, cursor, ...(state.unseenOnly ? { unseenOnly: true } : {}) });
    if (generation !== listGeneration) {
      if (loadingMoreGeneration === generation) {
        loadingMoreGeneration = null;
        set({ loadingMore: false });
      }
      return null;
    }
    if (outcome.status !== 'ok') {
      loadingMoreGeneration = null;
      set({ loadingMore: false });
      return outcome;
    }
    const known = new Set(state.items.map((item) => item.id));
    for (const item of outcome.value.items) knownSeqById.set(item.id, item.seq);
    const added = visibleItems(outcome.value.items).filter((item) => !known.has(item.id));
    for (const item of added) {
      if (item.unseen && !presentationTokens.has(item.id)) presentationTokens.set(item.id, nextPresentationToken++);
    }
    if (mutationAtStart > lastListedMutationGeneration) {
      lastListedMutationGeneration = mutationAtStart;
      postMutationListObserved = true;
    }
    const items = [...state.items, ...added];
    const localCount = items.filter((item) => item.unseen).length;
    loadingMoreGeneration = null;
    set({
      loadingMore: false,
      status: items.length === 0 && state.unseenOnly && outcome.value.nextCursor === null ? 'empty' : state.status,
      items,
      nextCursor: outcome.value.nextCursor,
      unseenCount: Math.max(state.unseenCount, localCount),
    });
    return outcome;
  };

  const markSeen = async (eventId: string) => {
    pendingSeen.delete(eventId);
    if (batchBlockedIds.has(eventId)) return;
    const existing = inFlightSeen.get(eventId);
    if (existing) {
      await existing;
      return;
    }
    if (state.status !== 'ready') return;
    const item = state.items.find((candidate) => candidate.id === eventId);
    if (seenThroughSeq !== null && (knownSeqById.get(eventId) ?? Number.POSITIVE_INFINITY) <= seenThroughSeq) {
      presentationTokens.delete(eventId);
      return;
    }
    if (!item?.unseen && !presentationTokens.has(eventId)) return;
    const operation = (async () => {
      const mutation = ++seenMutationGeneration;
      const generation = ++listGeneration;
      statusGeneration += 1;
      const outcome = await port.seen({ eventId });
      if (outcome.status !== 'ok') {
        await refreshStatus();
        return;
      }
      confirmedSeenIds.add(eventId);
      if (mutation !== seenMutationGeneration || listGeneration !== generation) {
        const items = visibleItems(state.items);
        presentationTokens.delete(eventId);
        if (mutation !== seenMutationGeneration) {
          if (state.status === 'ready') {
            set({ items, status: items.length === 0 && state.unseenOnly && state.nextCursor === null ? 'empty' : state.status });
          }
        } else if (state.status === 'ready') {
          const localCount = items.filter((candidate) => candidate.unseen).length;
          const unseenCount = Math.max(outcome.value.unseenCount, localCount);
          const status = items.length === 0 && state.unseenOnly && state.nextCursor === null ? 'empty' as const : state.status;
          set({ items, unseenCount, status });
        }
        return;
      }
      presentationTokens.delete(eventId);
      statusGeneration += 1;
      const items = visibleItems(state.items);
      const localFloor = postMutationListObserved ? items.filter((item) => item.unseen).length : 0;
      const newerStatusObserved = lastAppliedStatusMutation >= mutation;
      const unseenCount = newerStatusObserved
        ? Math.max(outcome.value.unseenCount, state.unseenCount, localFloor)
        : Math.max(outcome.value.unseenCount, localFloor);
      set({
        status: items.length === 0 && state.unseenOnly && state.nextCursor === null ? 'empty' : state.status,
        items,
        unseenCount,
      });
    })();
    inFlightSeen.set(eventId, operation);
    try {
      await operation;
    } finally {
      if (inFlightSeen.get(eventId) === operation) inFlightSeen.delete(eventId);
    }
  };

  const markSeenWhenReady = (eventId: string, isLive: () => boolean = () => true): void => {
    if (state.status === 'ready') {
      if (!isLive()) return;
      void markSeen(eventId);
      return;
    }
    if (!isLive()) return;
    pendingSeen.set(eventId, { generation: listGeneration, isLive });
  };

  const presentationToken = (eventId: string): number | null => {
    if (!state.items.some((item) => item.id === eventId && item.unseen)) return null;
    return presentationTokens.get(eventId) ?? null;
  };

  const isPresentationTokenCurrent = (token: number, eventId: string): boolean => (
    token === presentationTokens.get(eventId)
  );

  function drainPendingSeen(): void {
    if (state.status !== 'ready' || pendingSeen.size === 0) return;
    const queued = [...pendingSeen.entries()];
    pendingSeen.clear();
    for (const [eventId, pending] of queued) {
      if (pending.isLive()) void markSeen(eventId);
    }
  }

  const markAllSeen = async () => {
    if (state.status !== 'ready' || state.markingAllSeen) return;
    const snapshot = state.items.filter((item) => item.unseen);
    if (snapshot.length === 0) return;
    const throughSeq = Math.max(...state.items.map((item) => item.seq));
    if (!Number.isSafeInteger(throughSeq)) return;
    const ids = new Set(snapshot.map((item) => item.id));
    for (const id of ids) {
      batchBlockedIds.add(id);
      activeBatchIds.add(id);
      pendingSeen.delete(id);
      presentationTokens.delete(id);
    }
    pendingSeen.clear();
    const mutation = ++seenMutationGeneration;
    const generation = ++listGeneration;
    statusGeneration += 1;
    set({ markingAllSeen: true });
    const outcome = await port.seen({ throughSeq });
    for (const id of ids) activeBatchIds.delete(id);
    if (outcome.status !== 'ok') {
      for (const id of ids) {
        batchBlockedIds.delete(id);
        const item = state.items.find((candidate) => candidate.id === id);
        if (item?.unseen && !presentationTokens.has(id)) presentationTokens.set(id, nextPresentationToken++);
      }
      await refreshStatus();
      set({ markingAllSeen: false });
      return;
    }
    seenThroughSeq = Math.max(seenThroughSeq ?? 0, throughSeq);
    for (const id of ids) confirmedSeenIds.add(id);
    for (const [id, seq] of knownSeqById) {
      if (seq <= seenThroughSeq) presentationTokens.delete(id);
    }
    if (mutation !== seenMutationGeneration || listGeneration !== generation) {
      const items = state.unseenOnly
        ? applyConfirmedSeen(state.items).filter((item) => item.unseen)
        : applyConfirmedSeen(state.items);
      if (mutation !== seenMutationGeneration) {
        const status = state.status === 'ready'
          ? items.length === 0 && state.unseenOnly && state.nextCursor === null ? 'empty' as const : state.status
          : state.status;
        const localCount = items.filter((candidate) => candidate.unseen).length;
        set({
          markingAllSeen: false,
          status,
          items,
          unseenCount: Math.max(outcome.value.unseenCount, state.unseenCount, localCount),
        });
      } else if (state.status === 'ready') {
        const localCount = items.filter((candidate) => candidate.unseen).length;
        const countFloor = postMutationListObserved ? localCount : Math.max(state.unseenCount, localCount);
        set({
          markingAllSeen: false,
          status: items.length === 0 && state.unseenOnly && state.nextCursor === null ? 'empty' : state.status,
          items,
          unseenCount: Math.max(outcome.value.unseenCount, countFloor),
        });
      } else {
        set({ markingAllSeen: false });
      }
      return;
    }
    for (const id of ids) presentationTokens.delete(id);
    statusGeneration += 1;
    const items = state.unseenOnly
      ? applyConfirmedSeen(state.items).filter((item) => item.unseen)
      : applyConfirmedSeen(state.items);
    const localFloor = postMutationListObserved ? items.filter((item) => item.unseen).length : 0;
    const newerStatusObserved = lastAppliedStatusMutation >= mutation;
    const unseenCount = newerStatusObserved
      ? Math.max(outcome.value.unseenCount, state.unseenCount, localFloor)
      : Math.max(outcome.value.unseenCount, localFloor);
    set({
      markingAllSeen: false,
      status: items.length === 0 && state.unseenOnly && state.nextCursor === null ? 'empty' : state.status,
      items,
      unseenCount,
    });
  };

  const startTimer = () => {
    if (timer !== null || hidden() || badgeWatchers === 0) return;
    timer = setInterval(() => { void refreshStatus(); }, NOTIFICATIONS_POLL_MS);
  };
  const stopTimer = () => {
    if (timer !== null) clearInterval(timer);
    timer = null;
  };
  const onVisibility = () => {
    if (hidden()) {
      stopTimer();
      return;
    }
    void refreshStatus();
    startTimer();
  };

  return {
    get: () => state,
    subscribe(listener) {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    load,
    loadMore,
    markSeen,
    markSeenWhenReady,
    presentationToken,
    isPresentationTokenCurrent,
    markAllSeen,
    refreshStatus,
    watchBadge() {
      badgeWatchers += 1;
      if (badgeWatchers === 1) {
        document.addEventListener('visibilitychange', onVisibility);
        void refreshStatus();
        startTimer();
      }
      return () => {
        badgeWatchers -= 1;
        if (badgeWatchers === 0) {
          document.removeEventListener('visibilitychange', onVisibility);
          stopTimer();
        }
      };
    },
  };
}

export function notificationsStoreFor(port: NotificationsPort): NotificationsStore {
  let store = stores.get(port);
  if (!store) {
    store = createStore(port);
    stores.set(port, store);
  }
  return store;
}

export function useNotificationsState(port: NotificationsPort | undefined): NotificationsState {
  const subscribe = useCallback(
    (listener: () => void) => (port ? notificationsStoreFor(port).subscribe(listener) : () => {}),
    [port],
  );
  const snapshot = useCallback(() => (port ? notificationsStoreFor(port).get() : INITIAL), [port]);
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}

/** The bell badge: the unseen count, polled while visible. */
export function useNotificationsBadge(port: NotificationsPort | undefined): number {
  const subscribe = useCallback((listener: () => void) => {
    if (!port) return () => {};
    const store = notificationsStoreFor(port);
    const unsubscribe = store.subscribe(listener);
    const unwatch = store.watchBadge();
    return () => {
      unwatch();
      unsubscribe();
    };
  }, [port]);
  const snapshot = useCallback(() => (port ? notificationsStoreFor(port).get().unseenCount : 0), [port]);
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}
