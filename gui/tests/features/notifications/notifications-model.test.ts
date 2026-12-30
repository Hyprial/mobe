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

  it('does not let a remounted session consume an older navigation binding', () => {
    const consumed: string[] = [];
    const route = JSON.stringify({ page: 'org', orgId: 'org-a', tab: 'members' });
    registerPendingNotification('account-a', 1, route, 'event-a', (id) => consumed.push(id), undefined, 'session-old');
    presentPendingNotification('account-a', 1, route, undefined, 'session-new');
    expect(consumed).toEqual([]);
    presentPendingNotification('account-a', 1, route, undefined, 'session-old');
    expect(consumed).toEqual(['event-a']);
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
