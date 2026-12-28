/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.1, §1.10, §2 store):
 * - One store per port object (WeakMap), read through `useSyncExternalStore`, so the bell badge, the popover and
 *   the page show the same list and the same count.
 * - The badge is `notifications.status.unseenCount`. It polls every 15 s while the document is visible and a badge
 *   is subscribed, and reads at once when the document becomes visible again; hidden, it stops.
 * - #3224, #3227. A successful visit acknowledges its event. Only a user-initiated batch carries throughSeq.
 *   Recovery reads list and count without resending. An offline read preserves the last known count.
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
  readonly unseenOnly: boolean;
  readonly markingAll: boolean;
  readonly unseenCount: number;
  readonly refusal: { readonly code: string; readonly source: string } | null;
}

export interface NotificationsStore {
  readonly get: () => NotificationsState;
  readonly subscribe: (listener: () => void) => () => void;
  readonly load: (unseenOnly?: boolean) => Promise<boolean>;
  readonly loadMore: () => Promise<NotificationsOutcome<unknown> | null>;
  readonly markSeen: (eventId?: string) => Promise<boolean>;
  readonly refreshStatus: () => Promise<void>;
  readonly watchBadge: () => () => void;
}

const INITIAL: NotificationsState = {
  status: 'loading',
  items: [],
  nextCursor: null,
  loadingMore: false,
  unseenOnly: false,
  markingAll: false,
  unseenCount: 0,
  refusal: null,
};

const stores = new WeakMap<NotificationsPort, NotificationsStore>();

function hidden(): boolean {
  return typeof document !== 'undefined' && document.visibilityState === 'hidden';
}

function highestSeq(items: readonly NoticeItem[]): number {
  return items.reduce((max, item) => Math.max(max, item.seq), 0);
}

function createStore(port: NotificationsPort): NotificationsStore {
  let state = INITIAL;
  let listGeneration = 0;
  let statusGeneration = 0;
  let badgeWatchers = 0;
  let timer: ReturnType<typeof setInterval> | null = null;
  const listeners = new Set<() => void>();
  const opening = new Set<string>();

  const set = (next: Partial<NotificationsState>) => {
    state = { ...state, ...next };
    for (const listener of listeners) listener();
  };

  const refreshStatus = async () => {
    const generation = ++statusGeneration;
    const outcome = await port.status();
    if (generation !== statusGeneration) return;
    if (outcome.status === 'ok') set({ unseenCount: outcome.value.unseenCount });
    else if (outcome.status === 'method-refused') set({ unseenCount: 0 });
  };

  const page = (cursor?: string) => port.list({
    limit: NOTIFICATIONS_PAGE_SIZE,
    ...(cursor ? { cursor } : {}),
    ...(state.unseenOnly ? { unseenOnly: true } : {}),
  });

  const load = async (unseenOnly = false) => {
    const generation = ++listGeneration;
    set({ status: 'loading', loadingMore: false, unseenOnly, refusal: null });
    const outcome = await page();
    if (generation !== listGeneration) return false;
    if (outcome.status === 'method-refused') {
      set({ status: 'unavailable', items: [], nextCursor: null, refusal: { code: outcome.code, source: outcome.source } });
      return false;
    }
    if (outcome.status === 'error') {
      set({ status: 'error' });
      return false;
    }
    const { items, nextCursor } = outcome.value;
    set({ status: items.length === 0 ? 'empty' : 'ready', items, nextCursor });
    return true;
  };

  const loadMore = async (): Promise<NotificationsOutcome<unknown> | null> => {
    if (state.nextCursor === null || state.loadingMore) return null;
    const generation = listGeneration;
    set({ loadingMore: true });
    const outcome = await page(state.nextCursor);
    if (generation !== listGeneration) return null;
    if (outcome.status !== 'ok') {
      set({ loadingMore: false });
      return outcome;
    }
    const known = new Set(state.items.map((item) => item.id));
    const added = outcome.value.items.filter((item) => !known.has(item.id));
    set({ loadingMore: false, items: [...state.items, ...added], nextCursor: outcome.value.nextCursor });
    return outcome;
  };

  const markSeen = async (eventId?: string) => {
    const throughSeq = highestSeq(state.items);
    if (eventId === undefined) {
      if (state.status !== 'ready' || state.markingAll || throughSeq < 1) return false;
      if (!state.unseenCount && !state.items.some(item => item.unseen)) return false;
      set({ markingAll: true });
    } else {
      if (opening.has(eventId) || state.items.some(item => item.id === eventId && !item.unseen)) return false;
      opening.add(eventId);
    }
    const concurrent = opening.size + Number(state.markingAll) > 1;
    try {
      const outcome = await port.seen(eventId === undefined ? { throughSeq } : { eventId });
      if (outcome.status !== 'ok') {
        await Promise.all([refreshStatus(), load(state.unseenOnly)]);
        return false;
      }
      const reload = state.status === 'loading' || state.loadingMore;
      const selected = (item: NoticeItem) => eventId === undefined ? item.seq <= throughSeq : item.id === eventId;
      const items = state.items.map(item => item.unseen && selected(item) ? { ...item, unseen: false } : item)
        .filter(item => !state.unseenOnly || item.unseen);
      statusGeneration += 1;
      set({
        items,
        unseenCount: outcome.value.unseenCount,
        ...(state.status === 'ready' && !items.length ? { status: 'empty' as const } : {}),
      });
      if (reload || (!items.length && state.nextCursor)) void load(state.unseenOnly);
      if (concurrent || opening.size + Number(state.markingAll) > 1) await refreshStatus();
      return true;
    } finally {
      if (eventId === undefined) set({ markingAll: false });
      else opening.delete(eventId);
    }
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
