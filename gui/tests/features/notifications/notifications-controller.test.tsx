/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.1, §1.2, §6): the popover and page controller over the
 * Contract Mock: the popover marks what it loaded as seen, the page does not; rows and 「全部」 navigate and close.
 * - A port is built once and may be rendered several times, as the shell does when the popover opens again; the
 *   store is per port, so a later render sees what an earlier one loaded.
 * - Where no example answers what a test needs (a list held back, a failing next page), the port's `list` is
 *   wrapped and the test says so.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { createNotificationsPortFromClient, type NoticeItem, type NotificationsPort } from '../../../src/features/notifications/impl/notifications-api';
import { contractExamples } from '../../../src/dev/contract-mock';
import { NOTIFICATIONS_COPY } from '../../../src/features/notifications/impl/notifications-view-model';
import { notificationsStoreFor, presentPendingNotification } from '../../../src/features/notifications/impl/notifications-store';
import {
  useNotificationsController,
  type NotificationsControllerInput,
} from '../../../src/features/notifications/impl/use-notifications-controller';
import { connectFeedMock } from '../../support/feed/feed-contract-mock';

const CASES = { 'notifications.list': 'three-kinds', 'notifications.seen': 'see-all' };

async function connectNotifications(options: { without?: readonly string[]; cases?: Record<string, string>; wrap?: (port: NotificationsPort) => NotificationsPort } = {}) {
  const without = options.without ?? [];
  const cases = Object.fromEntries(Object.entries(options.cases ?? CASES).filter(([method]) => !without.includes(method)));
  const { connection, calls } = await connectFeedMock({ scenario: 'success', cases }, without);
  const base = createNotificationsPortFromClient(connection.client, { access: connection.methodAccess });
  return { port: options.wrap ? options.wrap(base) : base, calls };
}

function renderWith(port: NotificationsPort, mode: 'popover' | 'page') {
  const effects = { navigate: vi.fn(), closePopover: vi.fn(), notifyUnavailable: vi.fn(), toast: vi.fn() };
  const input: NotificationsControllerInput = { port, mode, ...effects };
  const hook = renderHook(() => useNotificationsController(input));
  return { hook, effects, current: () => hook.result.current };
}

async function renderController(mode: 'popover' | 'page', without: readonly string[] = []) {
  const { port, calls } = await connectNotifications({ without });
  return { ...renderWith(port, mode), calls };
}

const pause = () => act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });

describe('the notifications controller', () => {
  it('in the popover loads without marking until the target presents', async () => {
    const view = await renderController('popover');
    await waitFor(() => expect(view.current().model.status).toBe('ready'));
    expect(view.calls.some((call) => call.method === 'notifications.seen')).toBe(false);
    const first = view.current().model.items[0];
    act(() => view.current().actions.onOpenItem?.(first.id));
    expect(view.calls.some((call) => call.method === 'notifications.seen')).toBe(false);
  });

  it('on the page loads without marking anything seen and offers no 全部', async () => {
    const view = await renderController('page');
    await waitFor(() => expect(view.current().model.status).toBe('ready'));
    expect(view.calls.some((call) => call.method === 'notifications.seen')).toBe(false);
    expect(view.current().actions.onShowAll).toBeUndefined();
  });

  it('offers a single all-read action on the page', async () => {
    const view = await renderController('page');
    await waitFor(() => expect(view.current().model.status).toBe('ready'));
    expect(view.current().model.hasUnseen).toBe(true);
    act(() => view.current().actions.onMarkAllSeen?.());
    await waitFor(() => expect(view.calls.filter((call) => call.method === 'notifications.seen')).toHaveLength(1));
    expect(view.calls.find((call) => call.method === 'notifications.seen')?.params).toEqual({ throughSeq: 3 });
  });

  it('opens a row’s target and closes the popover', async () => {
    const view = await renderController('popover');
    await waitFor(() => expect(view.current().model.status).toBe('ready'));
    const first = view.current().model.items[0];
    act(() => view.current().actions.onOpenItem?.(first.id));
    expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'device', deviceId: 'host-studio-0001', section: 'platforms' });
    expect(view.effects.closePopover).toHaveBeenCalledTimes(1);
  });

  it('keeps the clicked row bound when a same-filter reload returns only the first page', async () => {
    const source = contractExamples('notifications.list').find((item) => item.name === 'three-kinds')?.result as {
      readonly items: readonly NoticeItem[];
    };
    const first = source.items[0];
    const later: NoticeItem = { ...first, id: 'notification-later', seq: first.seq - 10 };
    const seen = vi.fn(async () => ({ status: 'ok' as const, value: { unseenCount: 0 } }));
    const port: NotificationsPort = {
      list: async (params) => params.cursor !== undefined
        ? { status: 'ok' as const, value: { items: [later], nextCursor: null } }
        : { status: 'ok' as const, value: { items: [first], nextCursor: 'page-2' } },
      seen,
      status: async () => ({ status: 'ok' as const, value: { unseenCount: 2 } }),
    };
    const effects = { navigate: vi.fn(), closePopover: vi.fn(), notifyUnavailable: vi.fn(), toast: vi.fn() };
    const hook = renderHook(() => useNotificationsController({
      port,
      mode: 'page',
      sessionIdentity: 'controller-race-session',
      ...effects,
    }));
    await waitFor(() => expect(hook.result.current.model.status).toBe('ready'));
    act(() => hook.result.current.actions.onLoadMore?.());
    await waitFor(() => expect(hook.result.current.model.items.some((item) => item.id === later.id)).toBe(true));
    act(() => hook.result.current.actions.onOpenItem?.(later.id));
    const store = notificationsStoreFor(port);
    await store.load(false);
    const target = first.target as { readonly deviceId: string; readonly section?: string };
    presentPendingNotification(
      'controller-race-session',
      1,
      JSON.stringify({ page: 'device', deviceId: target.deviceId, ...(target.section ? { section: target.section } : {}) }),
    );
    await waitFor(() => expect(seen).toHaveBeenCalledWith({ eventId: later.id }));
  });

  it('opens the page from 全部 and closes the popover', async () => {
    const view = await renderController('popover');
    await waitFor(() => expect(view.current().model.status).toBe('ready'));
    act(() => view.current().actions.onShowAll?.());
    expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'notifications' });
    expect(view.effects.closePopover).toHaveBeenCalledTimes(1);
  });

  it('reports a refused list once and shows the unavailable state', async () => {
    const view = await renderController('page', ['notifications.list']);
    await waitFor(() => expect(view.current().model.status).toBe('unavailable'));
    expect(view.effects.notifyUnavailable).toHaveBeenCalledTimes(1);
    expect(view.effects.notifyUnavailable).toHaveBeenCalledWith('通知', expect.objectContaining({ code: 'METHOD_NOT_FOUND' }));
  });
});

describe('marking seen only what the popover showed', () => {
  it('marks nothing seen when the popover closes before the list answers (list held back until then)', async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => { release = resolve; });
    const { port, calls } = await connectNotifications({ wrap: (base) => ({ ...base, list: async (params) => { await gate; return base.list(params); } }) });
    const view = renderWith(port, 'popover');
    view.hook.unmount();
    release();
    await pause();
    expect(calls.some((call) => call.method === 'notifications.list')).toBe(true);
    expect(calls.some((call) => call.method === 'notifications.seen')).toBe(false);
  });

  it('marks nothing seen when the popover’s list fails, though the page loaded unseen rows before (list wrapped to fail the second time)', async () => {
    let failing = false;
    const { port, calls } = await connectNotifications({
      wrap: (base) => ({ ...base, list: async (params) => (failing ? { status: 'error', code: 'DAEMON_UNAVAILABLE' } : base.list(params)) }),
    });
    const page = renderWith(port, 'page');
    await waitFor(() => expect(page.current().model.status).toBe('ready'));
    expect(page.current().model.items.some((item) => item.unseen)).toBe(true);
    page.hook.unmount();
    failing = true;
    const popover = renderWith(port, 'popover');
    await waitFor(() => expect(popover.current().model.status).toBe('error'));
    await pause();
    expect(calls.some((call) => call.method === 'notifications.seen')).toBe(false);
  });
});

describe('加载更多 (the first-page example has a cursor; the next page is wrapped)', () => {
  const nextPage = (answer: Awaited<ReturnType<NotificationsPort['list']>>) => (base: NotificationsPort): NotificationsPort => ({
    ...base,
    list: async (params) => (params.cursor !== undefined ? answer : base.list(params)),
  });

  it('says loading failed when the next page fails', async () => {
    const { port } = await connectNotifications({ cases: { 'notifications.list': 'first-page' }, wrap: nextPage({ status: 'error', code: 'DAEMON_UNAVAILABLE' }) });
    const view = renderWith(port, 'page');
    await waitFor(() => expect(view.current().model.hasMore).toBe(true));
    act(() => view.current().actions.onLoadMore?.());
    await waitFor(() => expect(view.effects.toast).toHaveBeenCalledWith(NOTIFICATIONS_COPY.failed));
    expect(view.current().model).toMatchObject({ status: 'ready', loadingMore: false, hasMore: true });
  });

  it('reports a refused next page through the unavailable notice', async () => {
    const { port } = await connectNotifications({
      cases: { 'notifications.list': 'first-page' },
      wrap: nextPage({ status: 'method-refused', code: 'METHOD_NOT_FOUND', source: 'notifications.list' }),
    });
    const view = renderWith(port, 'page');
    await waitFor(() => expect(view.current().model.hasMore).toBe(true));
    act(() => view.current().actions.onLoadMore?.());
    await waitFor(() => expect(view.effects.notifyUnavailable).toHaveBeenCalledWith('通知', { source: 'notifications.list', code: 'METHOD_NOT_FOUND' }));
    expect(view.current().model).toMatchObject({ status: 'ready', loadingMore: false });
    expect(view.effects.toast).not.toHaveBeenCalled();
  });
});
