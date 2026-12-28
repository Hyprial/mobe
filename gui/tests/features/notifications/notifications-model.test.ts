import { afterEach, describe, expect, it, vi } from 'vitest';
import { contractExamples } from '../../../src/dev/contract-mock';
import {
  createNotificationsPortFromClient,
  type NoticeItem,
  type NotificationsPort,
} from '../../../src/features/notifications/impl/notifications-api';
import { NOTIFICATIONS_POLL_MS, notificationsStoreFor } from '../../../src/features/notifications/impl/notifications-store';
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

  it('loads, marks seen through the highest seq and takes the answered count', async () => {
    const { connection, calls } = await connectFeedMock({ scenario: 'success', cases: { 'notifications.list': 'three-kinds', 'notifications.seen': 'see-all' } });
    const port = createNotificationsPortFromClient(connection.client, { access: connection.methodAccess });
    const store = notificationsStoreFor(port);
    await store.load();
    expect(store.get().status).toBe('ready');
    expect(store.get().items).toHaveLength(THREE.length);
    await store.markSeen();
    const highest = Math.max(...THREE.map((item) => item.seq));
    expect(calls.find((call) => call.method === 'notifications.seen')?.params).toEqual({ throughSeq: highest });
    expect(store.get().unseenCount).toBe(0);
    expect(store.get().items.every((item) => !item.unseen)).toBe(true);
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
    await store.markSeen();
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

describe('reading a single notice', () => {
  it('sends only the opened event and ignores a repeat without acknowledging an older row', async () => {
    const { connection, calls } = await connectFeedMock({
      scenario: 'success',
      cases: { 'notifications.list': 'three-kinds', 'notifications.seen': 'see-one' },
    });
    const port = createNotificationsPortFromClient(connection.client, { access: connection.methodAccess });
    const store = notificationsStoreFor(port);
    await store.load();
    const [newest, older] = store.get().items;
    await store.markSeen(newest.id);
    await store.markSeen(newest.id);
    expect(calls.filter(call => call.method === 'notifications.seen').map(call => call.params)).toEqual([{ eventId: newest.id }]);
    expect(store.get().items.filter(item => item.unseen)).toEqual([older]);
    expect(store.get().unseenCount).toBe(1);
  });

  it('does not lose the badge when a bulk write and the confirming reads fail offline', async () => {
    let offline = false;
    const unavailable = { status: 'error', code: null } as const;
    const seen = vi.fn(async () => unavailable);
    const port: NotificationsPort = {
      list: async () => offline ? unavailable : { status: 'ok', value: { items: THREE, nextCursor: null } },
      seen,
      status: async () => offline ? unavailable : { status: 'ok', value: { unseenCount: 2 } },
    };
    const store = notificationsStoreFor(port);
    await store.refreshStatus();
    await store.load();
    offline = true;
    expect(await store.markSeen()).toBe(false);
    expect(seen).toHaveBeenCalledTimes(1);
    expect(store.get().unseenCount).toBe(2);
    expect(store.get().items.filter(item => item.unseen)).toHaveLength(2);
  });

  it('asks for unread rows before paging and goes back to all without writes', async () => {
    const { connection, calls } = await connectFeedMock({ scenario: 'success', cases: { 'notifications.list': 'first-page' } });
    const store = notificationsStoreFor(createNotificationsPortFromClient(connection.client, { access: connection.methodAccess }));
    await store.load(true);
    await store.loadMore();
    await store.load(false);
    expect(calls.filter(call => call.method === 'notifications.list').map(call => call.params)).toEqual([
      { limit: 20, unseenOnly: true },
      { limit: 20, unseenOnly: true, cursor: 'notifications-after-2' },
      { limit: 20 },
    ]);
    expect(calls.some(call => call.method === 'notifications.seen')).toBe(false);
  });
});

describe('recovering an unanswered notification write', () => {
  it('reads the event and the count back without sending another write', async () => {
    const seen = vi.fn(async () => ({ status: 'error', code: null } as const));
    const list = vi.fn(async () => ({
      status: 'ok' as const,
      value: { items: THREE.map(item => item === THREE[0] && seen.mock.calls.length ? { ...item, unseen: false } : item), nextCursor: null },
    }));
    const store = notificationsStoreFor({ list, seen, status: async () => ({ status: 'ok', value: { unseenCount: 1 } }) });
    await store.load();
    await store.markSeen(THREE[0].id);
    expect(list).toHaveBeenCalledTimes(2);
    expect(store.get().unseenCount).toBe(1);
    expect(store.get().items.filter(item => item.unseen)).toEqual([THREE[1]]);
    expect(seen).toHaveBeenCalledOnce();
  });

  it('keeps a later event even if the page refreshed before a bulk receipt arrived', async () => {
    let finish!: () => void;
    let arrived = false;
    const later = { ...THREE[0], id: 'new', seq: 4 };
    const seen = vi.fn(async () => {
      await new Promise<void>(done => { finish = done; });
      return { status: 'ok' as const, value: { unseenCount: 1 } };
    });
    const store = notificationsStoreFor({
      list: async () => ({ status: 'ok', value: { items: arrived ? [later, ...THREE] : THREE, nextCursor: null } }),
      seen,
      status: async () => ({ status: 'ok', value: { unseenCount: 1 } }),
    });
    await store.load();
    const pending = store.markSeen();
    expect(await store.markSeen()).toBe(false);
    arrived = true;
    await store.load();
    finish();
    await pending;
    expect(store.get().items.filter(item => item.unseen)).toEqual([later]);
    expect(seen).toHaveBeenCalledExactlyOnceWith({ throughSeq: 3 });
  });
});
