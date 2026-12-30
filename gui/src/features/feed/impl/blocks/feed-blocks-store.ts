/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.10, §2 store, D02):
 * - The sidebar entry, the page and any other reader share one `feed.blocks.status` per (port, viewed org): a WeakMap
 *   keyed by the port object, then a map keyed by the org, read through `useSyncExternalStore`.
 * - It polls every 15 s while the document is visible and someone subscribes, and reads at once when the page
 *   becomes visible again. `refresh` lets the page ask for a read after it cleared unread posts.
 * - The entry value: the related-unread count when above zero, `true` when unread posts exist, otherwise `false`.
 *   `ORG_SPACE_NOT_JOINED`, a refused method and any failure show nothing and report nothing (the page says why).
 * - One read is out at a time per (port, org). A refresh asked for while one is out is not dropped: one more read
 *   follows when it answers, so a page that just cleared unread posts, or a subscriber that arrived after everyone
 *   had left (whose older read is discarded by the generation), sees the daemon's current value at once.
 */
import { useCallback, useSyncExternalStore } from 'react';
import type { FeedBlocksApi } from './feed-blocks-api';

export const FEED_POLL_MS = 15_000;

interface StatusStore {
  value: number | boolean;
  listeners: Set<() => void>;
  timer: ReturnType<typeof setInterval> | null;
  inFlight: boolean;
  again: boolean;
  generation: number;
}

const stores = new WeakMap<FeedBlocksApi, Map<string, StatusStore>>();
const NO_ORG = '\u0000';

function storeFor(port: FeedBlocksApi, org: string | null): StatusStore {
  let byOrg = stores.get(port);
  if (!byOrg) {
    byOrg = new Map();
    stores.set(port, byOrg);
  }
  const key = org ?? NO_ORG;
  let store = byOrg.get(key);
  if (!store) {
    store = { value: false, listeners: new Set(), timer: null, inFlight: false, again: false, generation: 0 };
    byOrg.set(key, store);
  }
  return store;
}

function publish(store: StatusStore, value: number | boolean): void {
  if (store.value === value) return;
  store.value = value;
  for (const listener of store.listeners) listener();
}

function hidden(): boolean {
  return typeof document !== 'undefined' && document.visibilityState === 'hidden';
}

/** Reads `feed.blocks.status` once for this port and org and updates every subscriber. */
export async function refreshFeedStatus(port: FeedBlocksApi, org: string | null): Promise<void> {
  const store = storeFor(port, org);
  if (store.inFlight) {
    store.again = true;
    return;
  }
  store.inFlight = true;
  try {
    do {
      store.again = false;
      const generation = store.generation;
      const outcome = await port.status(org);
      if (generation !== store.generation) continue;
      if (outcome.status !== 'ok') {
        publish(store, false);
        continue;
      }
      const { relatedUnread, hasUnreadPosts } = outcome.value;
      publish(store, relatedUnread > 0 ? relatedUnread : hasUnreadPosts);
    } while (store.again);
  } finally {
    store.inFlight = false;
  }
}

function startPolling(port: FeedBlocksApi, org: string | null, store: StatusStore): void {
  if (store.timer !== null || hidden()) return;
  store.timer = setInterval(() => { void refreshFeedStatus(port, org); }, FEED_POLL_MS);
}

function stopPolling(store: StatusStore): void {
  if (store.timer !== null) clearInterval(store.timer);
  store.timer = null;
}

/** The value for the sidebar's feed entry: a count, `true` for a dot, `false` for nothing. */
export function useFeedEntryBadge(port: FeedBlocksApi | undefined, org: string | null | undefined): number | boolean {
  const subscribe = useCallback((listener: () => void) => {
    if (!port || org === undefined) return () => {};
    const store = storeFor(port, org);
    store.listeners.add(listener);
    if (store.listeners.size === 1) {
      void refreshFeedStatus(port, org);
      startPolling(port, org, store);
    }
    const onVisibility = () => {
      if (hidden()) {
        stopPolling(store);
      } else if (store.listeners.size > 0) {
        void refreshFeedStatus(port, org);
        startPolling(port, org, store);
      }
    };
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      document.removeEventListener('visibilitychange', onVisibility);
      store.listeners.delete(listener);
      if (store.listeners.size === 0) {
        stopPolling(store);
        store.generation += 1;
      }
    };
  }, [port, org]);
  const snapshot = useCallback(() => (port && org !== undefined ? storeFor(port, org).value : false), [port, org]);
  return useSyncExternalStore(subscribe, snapshot, snapshot);
}
