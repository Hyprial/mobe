import { afterEach, describe, expect, it, vi } from 'vitest';
import { contractExamples } from '../../../src/dev/contract-mock';
import {
  createNotificationsPortFromClient,
  type NoticeItem,
  type NotificationsPort,
} from '../../../src/features/notifications/impl/notifications-api';
import {
  NOTIFICATIONS_POLL_MS,
  notificationsStoreFor,
  presentPendingNotification,
  registerPendingNotification,
} from '../../../src/features/notifications/impl/notifications-store';
import { noticeRoute, toNotificationItem } from '../../../src/features/notifications/impl/notifications-view-model';
import { connectFeedMock } from '../../support/feed/feed-contract-mock';

const THREE = (contractExamples('notifications.list').find((example) => example.name === 'three-kinds')?.result as { items: NoticeItem[] }).items;

describe('notification targets', () => {
  it('maps the three first kinds to the device and organisation routes', () => {
    expect(new Set(THREE.map((item) => item.kind))).toEqual(new Set(['platform-reauth', 'device-offline', 'org-member-joined']));
    for (const item of THREE) {
      const route = noticeRoute(item.target);
      if (item.target.kind === 'org') {
        expect(route).toEqual({ page: 'org', orgId: item.target.org, tab: 'members' });
      } else if ('section' in item.target) {
        expect(route).toEqual({ page: 'device', deviceId: item.target.deviceId, section: 'platforms' });
      } else {
        expect(route).toEqual({ page: 'device', deviceId: item.target.deviceId });
      }
      expect(toNotificationItem(item, item.atMs)).toMatchObject({ id: item.id, text: item.text, unseen: item.unseen, openable: true });
    }
  });

  it('makes an unknown target not openable but keeps the daemon text', () => {
    expect(noticeRoute({ kind: 'conversation', conversationId: 'g.x' })).toBeNull();
    expect(noticeRoute({ kind: 'device', deviceId: 'd', section: 'later' })).toBeNull();
    expect(noticeRoute(null)).toBeNull();
    const item = { ...THREE[0], kind: 'future-kind', target: { kind: 'later' } } as unknown as NoticeItem;
    expect(toNotificationItem(item, item.atMs)).toMatchObject({ text: THREE[0].text, openable: false });
  });
});

describe('notifications adapter and store', () => {
  afterEach(() => {
    vi.useRealTimers();
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
  });

  it('marks only the selected notification and takes the answered count', async () => {
    const { connection, calls } = await connectFeedMock({ scenario: 'success', cases: { 'notifications.list': 'three-kinds', 'notifications.seen': 'see-all' } });
    const port = createNotificationsPortFromClient(connection.client, { access: connection.methodAccess });
    const store = notificationsStoreFor(port);
    await store.load();
    expect(store.get().status).toBe('ready');
    expect(store.get().items).toHaveLength(THREE.length);
    await store.markSeen(THREE[0].id);
    expect(calls.find((call) => call.method === 'notifications.seen')?.params).toEqual({ eventId: THREE[0].id });
    expect(store.get().unseenCount).toBe(0);
    expect(store.get().items[0].unseen).toBe(false);
    expect(store.get().items.slice(1).some((item) => item.unseen)).toBe(true);
  });

  it('marks the loaded snapshot through its highest sequence and leaves later items unseen', async () => {
    const { connection, calls } = await connectFeedMock({ scenario: 'success', cases: { 'notifications.list': 'three-kinds', 'notifications.seen': 'see-some' } });
    const port = createNotificationsPortFromClient(connection.client, { access: connection.methodAccess });
    const store = notificationsStoreFor(port);
    await store.load();
    await store.markAllSeen();
    expect(calls.find((call) => call.method === 'notifications.seen')?.params).toEqual({ throughSeq: Math.max(...THREE.map((item) => item.seq)) });
    expect(store.get().items.every((item) => !item.unseen)).toBe(true);
  });

  it('passes the unread filter before requesting each page', async () => {
    const requests: Array<{ readonly limit?: number; readonly cursor?: string; readonly unseenOnly?: boolean }> = [];
    const port: NotificationsPort = {
      list: async params => {
        requests.push(params);
        return { status: 'ok', value: { items: THREE.filter(item => !params.unseenOnly || item.unseen), nextCursor: null } };
      },
      seen: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
      status: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    expect(requests).toEqual([{ limit: 20, unseenOnly: true }]);
    expect(store.get().unseenOnly).toBe(true);
    await store.load(false);
    expect(requests.at(-1)).toEqual({ limit: 20 });
    expect(store.get().unseenOnly).toBe(false);
  });

  it('keeps a deferred seen and its presentation token across a same-scope reload', async () => {
    let listCalls = 0;
    let releaseFirstReload!: () => void;
    const firstReloadGate = new Promise<void>(resolve => { releaseFirstReload = resolve; });
    let releaseSecondReload!: () => void;
    const secondReloadGate = new Promise<void>(resolve => { releaseSecondReload = resolve; });
    let resolveSeen!: () => void;
    const seenDone = new Promise<void>(resolve => { resolveSeen = resolve; });
    const seen = vi.fn(async () => {
      resolveSeen();
      return { status: 'ok' as const, value: { unseenCount: 0 } };
    });
    const port: NotificationsPort = {
      list: async () => {
        listCalls += 1;
        if (listCalls === 2) await firstReloadGate;
        if (listCalls === 3) await secondReloadGate;
        return { status: 'ok', value: { items: THREE, nextCursor: null } };
      },
      seen,
      status: async () => ({ status: 'ok', value: { unseenCount: THREE.length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const token = store.presentationToken(THREE[0].id);
    expect(token).not.toBeNull();
    const reload = store.load();
    releaseFirstReload();
    await reload;
    expect(store.isPresentationTokenCurrent(token!, THREE[0].id)).toBe(true);

    const deferredReload = store.load();
    store.markSeenWhenReady(THREE[0].id);
    releaseSecondReload();
    await deferredReload;
    await seenDone;
    expect(store.isPresentationTokenCurrent(token!, THREE[0].id)).toBe(false);
    expect(seen).toHaveBeenCalledWith({ eventId: THREE[0].id });
  });

  it('cancels a pending presentation after a same-scope list failure before retry', async () => {
    let listCalls = 0;
    const seen = vi.fn(async () => ({ status: 'ok' as const, value: { unseenCount: 0 } }));
    const port: NotificationsPort = {
      list: async () => {
        listCalls += 1;
        if (listCalls === 2) return { status: 'error' as const, code: 'DAEMON_UNAVAILABLE' };
        return { status: 'ok' as const, value: { items: THREE, nextCursor: null } };
      },
      seen,
      status: async () => ({ status: 'ok', value: { unseenCount: THREE.length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const token = store.presentationToken(THREE[0].id);
    registerPendingNotification(
      'account-list-failure', 1, 'org-target', THREE[0].id,
      (eventId, isLive) => store.markSeenWhenReady(eventId, () => (isLive?.() ?? true)
        && token !== null && store.isPresentationTokenCurrent(token, eventId)),
    );
    await store.load();
    expect(store.get().status).toBe('error');
    await store.load();
    presentPendingNotification('account-list-failure', 1, 'org-target');
    expect(seen).not.toHaveBeenCalled();
  });

  it('removes acknowledged rows from the unread filter', async () => {
    const port: NotificationsPort = {
      list: async params => ({
        status: 'ok',
        value: { items: THREE.filter(item => !params.unseenOnly || item.unseen), nextCursor: null },
      }),
      seen: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
      status: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    await store.markAllSeen();
    expect(store.get().status).toBe('empty');
    expect(store.get().items).toEqual([]);
  });

  it('filters acknowledged rows when the backend includes them in an unread page', async () => {
    const seen = vi.fn(async () => ({ status: 'ok' as const, value: { unseenCount: 1 } }));
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: THREE, nextCursor: null } }),
      seen,
      status: async () => ({ status: 'ok', value: { unseenCount: 2 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    expect(store.get().items.every((item) => item.unseen)).toBe(true);
    await store.markSeen(THREE[0].id);
    expect(store.get().items.some((item) => item.id === THREE[0].id)).toBe(false);
    expect(store.get().items.every((item) => item.unseen)).toBe(true);
    expect(seen).toHaveBeenCalledWith({ eventId: THREE[0].id });
  });

  it('shows the unread empty state after the last filtered row is acknowledged', async () => {
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: [THREE[0]], nextCursor: null } }),
      seen: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
      status: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    await store.markSeen(THREE[0].id);
    expect(store.get().status).toBe('empty');
    expect(store.get().items).toEqual([]);
  });

  it('keeps a filtered page loadable when confirmed rows hide the first page', async () => {
    let firstPage = true;
    const port: NotificationsPort = {
      list: async (params) => {
        if (params.cursor !== undefined) return { status: 'ok', value: { items: [THREE[1]], nextCursor: null } };
        if (firstPage) {
          firstPage = false;
          return { status: 'ok', value: { items: [THREE[0]], nextCursor: 'next' } };
        }
        return { status: 'ok', value: { items: [THREE[0]], nextCursor: 'next' } };
      },
      seen: async () => ({ status: 'ok', value: { unseenCount: 1 } }),
      status: async () => ({ status: 'ok', value: { unseenCount: 1 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    await store.markSeen(THREE[0].id);
    await store.load(true);
    expect(store.get().status).toBe('ready');
    expect(store.get().items).toEqual([]);
    expect(store.get().nextCursor).toBe('next');
    await store.loadMore();
    expect(store.get().items.map((item) => item.id)).toEqual([THREE[1].id]);
  });

  it('keeps the unread filter ready while a hidden first page still has a cursor', async () => {
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: [THREE[0]], nextCursor: 'next' } }),
      seen: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
      status: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    await store.markSeen(THREE[0].id);
    expect(store.get().status).toBe('ready');
    expect(store.get().nextCursor).toBe('next');
  });

  it('keeps the unread filter loadable after mark all seen when a cursor remains', async () => {
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: [THREE[0]], nextCursor: 'next' } }),
      seen: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
      status: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    await store.markAllSeen();
    expect(store.get().status).toBe('ready');
    expect(store.get().items).toEqual([]);
    expect(store.get().nextCursor).toBe('next');
  });

  it('enters the unread empty state when loading the final filtered page', async () => {
    let page = 0;
    const port: NotificationsPort = {
      list: async () => ({
        status: 'ok' as const,
        value: { items: page++ === 0 ? [THREE[0]] : [THREE[0]], nextCursor: page === 1 ? 'next' : null },
      }),
      seen: async () => ({ status: 'ok' as const, value: { unseenCount: 0 } }),
      status: async () => ({ status: 'ok' as const, value: { unseenCount: 0 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    await store.markSeen(THREE[0].id);
    await store.loadMore();
    expect(store.get().status).toBe('empty');
    expect(store.get().items).toEqual([]);
  });

  it('waits for the notification list before marking a presented target, but drops an unmounted queue', async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const seen = vi.fn(async () => ({ status: 'ok' as const, value: { unseenCount: 1 } }));
    const port: NotificationsPort = {
      list: async () => {
        await gate;
        return { status: 'ok', value: { items: THREE, nextCursor: null } };
      },
      seen,
      status: async () => ({ status: 'ok', value: { unseenCount: 2 } }),
    };
    const store = notificationsStoreFor(port);
    let live = true;
    store.markSeenWhenReady(THREE[0].id, () => live);
    const loading = store.load();
    release();
    await loading;
    await Promise.resolve();
    expect(seen).toHaveBeenCalledWith({ eventId: THREE[0].id });

    let releaseUnmounted: () => void = () => {};
    const unmountedGate = new Promise<void>((resolve) => { releaseUnmounted = resolve; });
    const unmountedSeen = vi.fn(async () => ({ status: 'ok' as const, value: { unseenCount: 1 } }));
    const unmountedPort: NotificationsPort = {
      list: async () => {
        await unmountedGate;
        return { status: 'ok', value: { items: THREE, nextCursor: null } };
      },
      seen: unmountedSeen,
      status: async () => ({ status: 'ok', value: { unseenCount: 2 } }),
    };
    const unmountedStore = notificationsStoreFor(unmountedPort);
    let stillLive = true;
    unmountedStore.markSeenWhenReady(THREE[0].id, () => stillLive);
    stillLive = false;
    const unmountedLoad = unmountedStore.load();
    releaseUnmounted();
    await unmountedLoad;
    await Promise.resolve();
    expect(unmountedSeen).not.toHaveBeenCalled();
  });

  it('invalidates a presented target when its notification list generation is replaced', async () => {
    let fail = false;
    const seen = vi.fn(async () => ({ status: 'ok' as const, value: { unseenCount: 0 } }));
    const port: NotificationsPort = {
      list: async () => fail
        ? { status: 'error' as const, code: 'DAEMON_UNAVAILABLE' }
        : { status: 'ok' as const, value: { items: THREE, nextCursor: null } },
      seen,
      status: async () => ({ status: 'ok' as const, value: { unseenCount: THREE.length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const token = store.presentationToken(THREE[0].id);
    expect(token).not.toBeNull();
    fail = true;
    const loading = store.load(true);
    store.markSeenWhenReady(THREE[0].id, () => (
      token !== null && store.isPresentationTokenCurrent(token, THREE[0].id)
    ));
    await loading;
    expect(store.get().status).toBe('error');
    expect(seen).not.toHaveBeenCalled();
  });

  it('keeps the original presentation binding across a successful list refresh', async () => {
    const seen = vi.fn(async () => ({ status: 'ok' as const, value: { unseenCount: 0 } }));
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: THREE, nextCursor: null } }),
      seen,
      status: async () => ({ status: 'ok', value: { unseenCount: THREE.length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    const token = store.presentationToken(THREE[0].id);
    expect(token).not.toBeNull();
    await store.load(true);
    store.markSeenWhenReady(THREE[0].id, () => (
      token !== null && store.isPresentationTokenCurrent(token, THREE[0].id)
    ));
    await Promise.resolve();
    expect(seen).toHaveBeenCalledWith({ eventId: THREE[0].id });
  });

  it('drains a presented binding after a same-filter refresh completes', async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const seen = vi.fn(async () => ({ status: 'ok' as const, value: { unseenCount: 0 } }));
    let reload = false;
    const port: NotificationsPort = {
      list: async () => {
        if (reload) await gate;
        return { status: 'ok' as const, value: { items: THREE, nextCursor: null } };
      },
      seen,
      status: async () => ({ status: 'ok' as const, value: { unseenCount: THREE.length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    const token = store.presentationToken(THREE[0].id);
    expect(token).not.toBeNull();
    reload = true;
    const refreshing = store.load(true);
    store.markSeenWhenReady(THREE[0].id, () => token !== null && store.isPresentationTokenCurrent(token, THREE[0].id));
    release();
    await refreshing;
    await vi.waitFor(() => expect(seen).toHaveBeenCalledTimes(1));
    expect(seen).toHaveBeenCalledTimes(1);
    expect(seen).toHaveBeenCalledWith({ eventId: THREE[0].id });
  });

  it('keeps a presented later-page notification bound when a first-page reload omits it', async () => {
    const seen = vi.fn(async () => ({ status: 'ok' as const, value: { unseenCount: 0 } }));
    let first = true;
    const port: NotificationsPort = {
      list: async () => ({
        status: 'ok' as const,
        value: { items: first ? THREE : THREE.slice(1), nextCursor: null },
      }),
      seen,
      status: async () => ({ status: 'ok' as const, value: { unseenCount: THREE.length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    const token = store.presentationToken(THREE[0].id);
    expect(token).not.toBeNull();
    first = false;
    await store.load(true);
    store.markSeenWhenReady(THREE[0].id, () => (
      token !== null && store.isPresentationTokenCurrent(token, THREE[0].id)
    ));
    await Promise.resolve();
    expect(seen).toHaveBeenCalledWith({ eventId: THREE[0].id });
  });

  it('cancels a presentation binding when the unread filter changes', async () => {
    const seen = vi.fn(async () => ({ status: 'ok' as const, value: { unseenCount: 0 } }));
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: THREE, nextCursor: null } }),
      seen,
      status: async () => ({ status: 'ok', value: { unseenCount: THREE.length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    const token = store.presentationToken(THREE[0].id);
    expect(token).not.toBeNull();
    await store.load(false);
    store.markSeenWhenReady(THREE[0].id, () => (
      token !== null && store.isPresentationTokenCurrent(token, THREE[0].id)
    ));
    await Promise.resolve();
    expect(seen).not.toHaveBeenCalled();
  });

  it('does not send a single seen request after a batch already covers the row', async () => {
    let releaseBatch: () => void = () => {};
    const batchGate = new Promise<void>((resolve) => { releaseBatch = resolve; });
    const seen = vi.fn(async (params: { readonly eventId?: string; readonly throughSeq?: number }) => {
      if (params.throughSeq !== undefined) await batchGate;
      return { status: 'ok' as const, value: { unseenCount: 0 } };
    });
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: THREE, nextCursor: null } }),
      seen,
      status: async () => ({ status: 'ok', value: { unseenCount: THREE.length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    const batch = store.markAllSeen();
    await Promise.resolve();
    await store.markSeen(THREE[0].id);
    expect(seen).toHaveBeenCalledTimes(1);
    releaseBatch();
    await batch;
  });

  it('does not resend or clear when marking the loaded snapshot fails', async () => {
    const seen = vi.fn(async () => ({ status: 'error' as const, code: 'DAEMON_UNAVAILABLE' }));
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: THREE, nextCursor: null } }),
      seen,
      status: async () => ({ status: 'ok', value: { unseenCount: THREE.filter((item) => item.unseen).length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    await store.markAllSeen();
    await store.markAllSeen();
    expect(seen).toHaveBeenCalledTimes(2);
    expect(store.get().items.some((item) => item.unseen)).toBe(true);
  });

  it('allows an explicit single retry after a failed batch acknowledgement', async () => {
    let failBatch = true;
    const seen = vi.fn(async (params: { readonly eventId?: string; readonly throughSeq?: number }) => (
      params.throughSeq !== undefined && failBatch
        ? { status: 'error' as const, code: 'DAEMON_UNAVAILABLE' }
        : { status: 'ok' as const, value: { unseenCount: THREE.length - 1 } }
    ));
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok' as const, value: { items: THREE, nextCursor: null } }),
      seen,
      status: async () => ({ status: 'ok' as const, value: { unseenCount: THREE.length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    await store.markAllSeen();
    expect(store.get().markingAllSeen).toBe(false);
    failBatch = false;
    await store.markSeen(THREE[0].id);
    expect(seen.mock.calls.map(([params]) => params)).toEqual([
      { throughSeq: 3 },
      { eventId: THREE[0].id },
    ]);
  });

  it('keeps the existing badge count when both seen and status fail', async () => {
    const status = vi.fn()
      .mockResolvedValueOnce({ status: 'ok' as const, value: { unseenCount: 3 } })
      .mockResolvedValue({ status: 'error' as const, code: 'DAEMON_UNAVAILABLE' });
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: THREE, nextCursor: null } }),
      seen: async () => ({ status: 'error', code: 'DAEMON_UNAVAILABLE' }),
      status,
    };
    const store = notificationsStoreFor(port);
    await store.refreshStatus();
    await store.load();
    await store.markAllSeen();
    expect(store.get().unseenCount).toBe(3);
    expect(store.get().items.some((item) => item.unseen)).toBe(true);
  });

  it('clears the batch busy state after a late success while a list is in error', async () => {
    let releaseSeen: () => void = () => {};
    const seenGate = new Promise<void>((resolve) => { releaseSeen = resolve; });
    let failList = false;
    const port: NotificationsPort = {
      list: async () => failList
        ? { status: 'error' as const, code: 'DAEMON_UNAVAILABLE' }
        : { status: 'ok' as const, value: { items: THREE, nextCursor: null } },
      seen: async () => {
        await seenGate;
        return { status: 'ok' as const, value: { unseenCount: 0 } };
      },
      status: async () => ({ status: 'ok' as const, value: { unseenCount: 0 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    const marking = store.markAllSeen();
    failList = true;
    await store.load(true);
    expect(store.get().status).toBe('error');
    releaseSeen();
    await marking;
    expect(store.get().status).toBe('error');
    expect(store.get().markingAllSeen).toBe(false);
  });

  it('preserves an error, cursor and count when a batch success follows a failed reload', async () => {
    let failList = false;
    let releaseSeen: () => void = () => {};
    const seenGate = new Promise<void>((resolve) => { releaseSeen = resolve; });
    const port: NotificationsPort = {
      list: async () => failList
        ? { status: 'error' as const, code: 'DAEMON_UNAVAILABLE' }
        : { status: 'ok' as const, value: { items: THREE, nextCursor: 'next' } },
      seen: async () => {
        await seenGate;
        return { status: 'ok' as const, value: { unseenCount: 0 } };
      },
      status: async () => ({ status: 'ok' as const, value: { unseenCount: THREE.length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const marking = store.markAllSeen();
    failList = true;
    await store.load();
    const initialUnseenCount = THREE.filter((item) => item.unseen).length;
    expect(store.get()).toMatchObject({ status: 'error', nextCursor: 'next', unseenCount: initialUnseenCount });
    releaseSeen();
    await marking;
    expect(store.get()).toMatchObject({ status: 'error', nextCursor: 'next', unseenCount: initialUnseenCount, markingAllSeen: false });
  });

  it('counts unread rows added from a later page', async () => {
    const later = { ...THREE[1], id: 'later-unread', seq: THREE[1].seq - 1, unseen: true };
    const port: NotificationsPort = {
      list: async params => params.cursor === undefined
        ? { status: 'ok' as const, value: { items: [THREE[0]], nextCursor: 'next' } }
        : { status: 'ok' as const, value: { items: [later], nextCursor: null } },
      seen: async () => ({ status: 'ok' as const, value: { unseenCount: 2 } }),
      status: async () => ({ status: 'ok' as const, value: { unseenCount: 2 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    expect(store.get().unseenCount).toBe(1);
    await store.loadMore();
    expect(store.get().items).toHaveLength(2);
    expect(store.get().unseenCount).toBe(2);
  });

  it('drops a stale badge count when a final reload returns no rows', async () => {
    let empty = false;
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok' as const, value: { items: empty ? [] : THREE, nextCursor: null } }),
      seen: async () => ({ status: 'ok' as const, value: { unseenCount: 0 } }),
      status: async () => ({ status: 'ok' as const, value: { unseenCount: THREE.length } }),
    };
    const store = notificationsStoreFor(port);
    await store.load(true);
    expect(store.get().unseenCount).toBe(THREE.filter((item) => item.unseen).length);
    empty = true;
    await store.load(true);
    expect(store.get().status).toBe('empty');
    expect(store.get().unseenCount).toBe(0);
  });

  it('fences an in-flight older page after a successful all-read boundary', async () => {
    let releaseMore: () => void = () => {};
    const moreGate = new Promise<void>((resolve) => { releaseMore = resolve; });
    const olderPage = { ...THREE[0], id: 'older-page', seq: THREE[0].seq - 1, unseen: true };
    const port: NotificationsPort = {
      list: async (params) => {
        if (params.cursor !== undefined) {
          await moreGate;
          return { status: 'ok', value: { items: [olderPage], nextCursor: null } };
        }
        return { status: 'ok', value: { items: THREE, nextCursor: 'next' } };
      },
      seen: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
      status: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const loadingMore = store.loadMore();
    await store.markAllSeen();
    releaseMore();
    await loadingMore;
    expect(store.get().items.every((item) => !item.unseen)).toBe(true);
  });

  it('keeps a notification arriving after the boundary unseen', async () => {
    const later = { ...THREE[0], id: 'later', seq: Math.max(...THREE.map((item) => item.seq)) + 1, unseen: true };
    let first = true;
    const port: NotificationsPort = {
      list: async () => {
        if (first) {
          first = false;
          return { status: 'ok', value: { items: THREE, nextCursor: null } };
        }
        return { status: 'ok', value: { items: [...THREE, later], nextCursor: null } };
      },
      seen: async () => ({ status: 'ok', value: { unseenCount: 1 } }),
      status: async () => ({ status: 'ok', value: { unseenCount: 1 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    await store.markAllSeen();
    await store.load();
    expect(store.get().items.find((item) => item.id === later.id)?.unseen).toBe(true);
    expect(store.get().items.filter((item) => item.unseen)).toHaveLength(1);
  });

  it('fences delayed target presentation by session and navigation instance', () => {
    const consumed: string[] = [];
    registerPendingNotification('account-a', 2, 'org-target', 'event-a', (id) => consumed.push(id));
    registerPendingNotification('account-a', 3, 'org-target', 'event-b', (id) => consumed.push(id));
    presentPendingNotification('account-a', 2, 'org-target');
    presentPendingNotification('account-b', 3, 'org-target');
    expect(consumed).toEqual([]);
    presentPendingNotification('account-a', 3, 'org-target');
    expect(consumed).toEqual(['event-b']);
    presentPendingNotification('account-a', 3, 'org-target');
    expect(consumed).toEqual(['event-b']);
  });

  it('requires the original organisation space and a readable member identity', () => {
    const consumed: string[] = [];
    const route = JSON.stringify({ page: 'org', orgId: 'org-a', tab: 'members' });
    registerPendingNotification('account-a', 4, route, 'event-a', (id) => consumed.push(id), { orgId: 'org-a', spaceId: 'space-a' });
    presentPendingNotification('account-a', 4, route, { orgId: 'org-a', spaceId: 'space-b', readable: true });
    presentPendingNotification('account-a', 4, route, { orgId: 'org-a', spaceId: 'space-a', readable: false });
    expect(consumed).toEqual([]);
    presentPendingNotification('account-a', 4, route, { orgId: 'org-a', spaceId: 'space-a', readable: true });
    expect(consumed).toEqual(['event-a']);
  });

  it('refuses presentation when the original organisation space was unknown', () => {
    const consumed: string[] = [];
    const route = JSON.stringify({ page: 'org', orgId: 'org-a', tab: 'members' });
    registerPendingNotification('account-a', 4, route, 'event-a', (id) => consumed.push(id), { orgId: 'org-a', spaceId: null });
    presentPendingNotification('account-a', 4, route, { orgId: 'org-a', spaceId: 'space-a', readable: true });
    expect(consumed).toEqual([]);
  });

  it('does not let a remounted session consume an older navigation binding', () => {
    const consumed: string[] = [];
    const route = JSON.stringify({ page: 'org', orgId: 'org-a', tab: 'members' });
    registerPendingNotification('account-a', 1, route, 'event-a', (id) => consumed.push(id), undefined, 'session-old');
    presentPendingNotification('account-a', 1, route, undefined, 'session-new');
    expect(consumed).toEqual([]);
    presentPendingNotification('account-a', 1, route, undefined, 'session-old');
    expect(consumed).toEqual(['event-a']);
  });

  it('isolates a same-account replacement session from an older callback', () => {
    const consumed: string[] = [];
    const route = JSON.stringify({ page: 'org', orgId: 'org-a', tab: 'members' });
    registerPendingNotification('account-a', 1, route, 'event-old', (id) => consumed.push(id), undefined, 'session-old');
    registerPendingNotification('account-a', 1, route, 'event-new', (id) => consumed.push(id), undefined, 'session-new');
    presentPendingNotification('account-a', 1, route, undefined, 'session-old');
    expect(consumed).toEqual([]);
    presentPendingNotification('account-a', 1, route, undefined, 'session-new');
    expect(consumed).toEqual(['event-new']);
  });

  it('passes the presented member page lifecycle to the deferred seen callback', () => {
    let live = true;
    let received: (() => boolean) | undefined;
    registerPendingNotification('account-a', 6, 'org-target', 'event-a', (_id, isLive) => { received = isLive; });
    presentPendingNotification('account-a', 6, 'org-target', undefined, undefined, () => live);
    expect(received?.()).toBe(true);
    live = false;
    expect(received?.()).toBe(false);
  });

  it('refuses a method missing from the catalog without dispatch', async () => {
    const { connection, calls } = await connectFeedMock({ scenario: 'success' }, ['notifications.list']);
    const port = createNotificationsPortFromClient(connection.client, { access: connection.methodAccess });
    expect(await port.list({ limit: 20 })).toEqual({ status: 'method-refused', code: 'METHOD_NOT_FOUND', source: 'notifications.list' });
    expect(calls.some((call) => call.method === 'notifications.list')).toBe(false);
  });

  it('shows the empty state and the error state', async () => {
    const empty = await connectFeedMock({ scenario: 'success', cases: { 'notifications.list': 'no-notifications' } });
    const emptyStore = notificationsStoreFor(createNotificationsPortFromClient(empty.connection.client, { access: empty.connection.methodAccess }));
    await emptyStore.load();
    expect(emptyStore.get().status).toBe('empty');
    const failing: NotificationsPort = {
      list: async () => ({ status: 'error', code: 'DAEMON_UNAVAILABLE' }),
      seen: async () => ({ status: 'error', code: null }),
      status: async () => ({ status: 'error', code: null }),
    };
    const failingStore = notificationsStoreFor(failing);
    await failingStore.load();
    expect(failingStore.get().status).toBe('error');
  });

  it('retries a not-dispatched HTTP_BUSY status read without retrying an unknown dispatch', async () => {
    vi.useFakeTimers();
    const status = vi.fn()
      .mockResolvedValueOnce({ status: 'error' as const, code: 'HTTP_BUSY', dispatch: 'not-dispatched' as const })
      .mockResolvedValueOnce({ status: 'ok' as const, value: { unseenCount: 2 } });
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: [], nextCursor: null } }),
      seen: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
      status,
    };
    const store = notificationsStoreFor(port);
    const retry = store.refreshStatus();
    await vi.advanceTimersByTimeAsync(250);
    await retry;
    expect(status).toHaveBeenCalledTimes(2);
    expect(store.get().unseenCount).toBe(2);

    const unknown = vi.fn(async () => ({ status: 'error' as const, code: 'HTTP_BUSY', dispatch: 'unknown' as const }));
    const unknownPort: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: [], nextCursor: null } }),
      seen: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
      status: unknown,
    };
    await notificationsStoreFor(unknownPort).refreshStatus();
    expect(unknown).toHaveBeenCalledTimes(1);
  });

  it('keeps the count a seen answer gave over a status read sent before it and answered after it', async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: THREE, nextCursor: null } }),
      seen: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
      status: async () => { await gate; return { status: 'ok', value: { unseenCount: THREE.length } }; },
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const poll = store.refreshStatus();
    await store.markSeen(THREE[0].id);
    expect(store.get().unseenCount).toBe(0);
    release();
    await poll;
    expect(store.get().unseenCount).toBe(0);
  });

  it('does not let a list started before single-seen confirmation restore the old row', async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const port: NotificationsPort = {
      list: async (params) => {
        if (params.cursor !== undefined) await gate;
        return { status: 'ok', value: { items: THREE, nextCursor: params.cursor === undefined ? 'next' : null } };
      },
      seen: async () => ({ status: 'ok', value: { unseenCount: THREE.length - 1 } }),
      status: async () => ({ status: 'ok', value: { unseenCount: THREE.length - 1 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const staleLoad = store.loadMore();
    await store.markSeen(THREE[0].id);
    release();
    await staleLoad;
    expect(store.get().items.find((item) => item.id === THREE[0].id)?.unseen).toBe(false);
  });

  it('deduplicates an in-flight single-seen request for the same event', async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const seen = vi.fn(async () => {
      await gate;
      return { status: 'ok' as const, value: { unseenCount: THREE.length - 1 } };
    });
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: THREE, nextCursor: null } }),
      seen,
      status: async () => ({ status: 'ok', value: { unseenCount: THREE.length - 1 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const first = store.markSeen(THREE[0].id);
    const second = store.markSeen(THREE[0].id);
    expect(seen).toHaveBeenCalledTimes(1);
    release();
    await Promise.all([first, second]);
    expect(store.get().items[0].unseen).toBe(false);
  });

  it('does not resend a single seen after a concurrent list refresh', async () => {
    let releaseSeen: () => void = () => {};
    const seenGate = new Promise<void>((resolve) => { releaseSeen = resolve; });
    const seen = vi.fn(async () => {
      await seenGate;
      return { status: 'ok' as const, value: { unseenCount: THREE.length - 1 } };
    });
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok' as const, value: { items: THREE, nextCursor: null } }),
      seen,
      status: async () => ({ status: 'ok' as const, value: { unseenCount: THREE.length - 1 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const marking = store.markSeen(THREE[0].id);
    const refreshing = store.load();
    releaseSeen();
    await Promise.all([marking, refreshing]);
    await store.markSeen(THREE[0].id);
    expect(seen).toHaveBeenCalledTimes(1);
  });

  it('keeps a later unseen item counted when an older batch acknowledgement returns zero', async () => {
    let releaseSeen: () => void = () => {};
    const seenGate = new Promise<void>((resolve) => { releaseSeen = resolve; });
    const later = { ...THREE[0], id: 'later-after-batch', seq: Math.max(...THREE.map((item) => item.seq)) + 1, unseen: true };
    let loads = 0;
    const port: NotificationsPort = {
      list: async () => {
        loads += 1;
        return { status: 'ok', value: { items: loads === 1 ? THREE : [...THREE, later], nextCursor: null } };
      },
      seen: async () => {
        await seenGate;
        return { status: 'ok', value: { unseenCount: 0 } };
      },
      status: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const marking = store.markAllSeen();
    await store.load();
    expect(store.get().items.find((item) => item.id === later.id)?.unseen).toBe(true);
    releaseSeen();
    await marking;
    expect(store.get().unseenCount).toBe(1);
    expect(store.get().items.find((item) => item.id === later.id)?.unseen).toBe(true);
  });

  it('keeps a newly listed notification on the badge when a stale status reports zero', async () => {
    const later = { ...THREE[0], id: 'later-after-reopen', seq: Math.max(...THREE.map((item) => item.seq)) + 1, unseen: true };
    let loads = 0;
    let releaseStatus: () => void = () => {};
    const statusGate = new Promise<void>((resolve) => { releaseStatus = resolve; });
    const port: NotificationsPort = {
      list: async () => {
        loads += 1;
        return { status: 'ok', value: { items: loads === 1 ? THREE : [...THREE, later], nextCursor: null } };
      },
      seen: async () => ({ status: 'ok', value: { unseenCount: 0 } }),
      status: async () => {
        await statusGate;
        return { status: 'ok', value: { unseenCount: 0 } };
      },
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const stale = store.refreshStatus();
    await store.load();
    releaseStatus();
    await stale;
    expect(store.get().items.find((item) => item.id === later.id)?.unseen).toBe(true);
    expect(store.get().unseenCount).toBeGreaterThanOrEqual(1);
  });

  it('does not let an older batch acknowledgement erase a newer status count', async () => {
    let releaseSeen: () => void = () => {};
    const seenGate = new Promise<void>((resolve) => { releaseSeen = resolve; });
    let statusCalls = 0;
    const port: NotificationsPort = {
      list: async () => ({ status: 'ok', value: { items: THREE, nextCursor: null } }),
      seen: async () => {
        await seenGate;
        return { status: 'ok', value: { unseenCount: 0 } };
      },
      status: async () => {
        statusCalls += 1;
        return { status: 'ok', value: { unseenCount: statusCalls === 1 ? 1 : 1 } };
      },
    };
    const store = notificationsStoreFor(port);
    await store.load();
    const marking = store.markAllSeen();
    await store.refreshStatus();
    expect(store.get().unseenCount).toBe(1);
    releaseSeen();
    await marking;
    expect(store.get().unseenCount).toBeGreaterThanOrEqual(1);
  });

  it('polls the badge every 15 s while visible and stops while hidden', async () => {
    vi.useFakeTimers();
    const status = vi.fn(async () => ({ status: 'ok' as const, value: { unseenCount: 2 } }));
    const port: NotificationsPort = { list: vi.fn(), seen: vi.fn(), status };
    const store = notificationsStoreFor(port);
    const unwatch = store.watchBadge();
    await vi.advanceTimersByTimeAsync(0);
    expect(status).toHaveBeenCalledTimes(1);
    expect(store.get().unseenCount).toBe(2);
    await vi.advanceTimersByTimeAsync(NOTIFICATIONS_POLL_MS);
    expect(status).toHaveBeenCalledTimes(2);
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    document.dispatchEvent(new Event('visibilitychange'));
    await vi.advanceTimersByTimeAsync(NOTIFICATIONS_POLL_MS * 3);
    expect(status).toHaveBeenCalledTimes(2);
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    document.dispatchEvent(new Event('visibilitychange'));
    await vi.advanceTimersByTimeAsync(0);
    expect(status).toHaveBeenCalledTimes(3);
    unwatch();
    await vi.advanceTimersByTimeAsync(NOTIFICATIONS_POLL_MS * 3);
    expect(status).toHaveBeenCalledTimes(3);
  });
});
