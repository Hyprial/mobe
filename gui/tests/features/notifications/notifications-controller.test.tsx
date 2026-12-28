/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.1, §1.2, §6): the popover and page controller over the
 * #3224 and #3227 apply the same read rules to both entry points.
 * - A port is built once and may be rendered several times, as the shell does when the popover opens again; the
 *   store is per port, so a later render sees what an earlier one loaded.
 * - Where no example answers what a test needs (a list held back, a failing next page), the port's `list` is
 *   wrapped and the test says so.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { createNotificationsPortFromClient, type NotificationsPort } from '../../../src/features/notifications/impl/notifications-api';
import { NOTIFICATIONS_COPY } from '../../../src/features/notifications/impl/notifications-view-model';
import {
  confirmNotificationVisit,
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
  it('keeps preview read-only until the user explicitly acknowledges the displayed batch', async () => {
    const view = await renderController('popover');
    await waitFor(() => expect(view.current().model.status).toBe('ready'));
    expect(view.calls.filter((call) => call.method === 'notifications.seen')).toEqual([]);
    expect(view.current().model.items.filter((item) => item.unseen)).toHaveLength(2);
    await act(async () => view.current().actions.onReadAll?.());
    expect(view.calls.find((call) => call.method === 'notifications.seen')?.params).toEqual({ throughSeq: 3 });
    await waitFor(() => expect(view.current().model.items.every((item) => !item.unseen)).toBe(true));
    expect(view.current().model.status).toBe('ready');
  });

  it('on the page loads without marking anything seen and offers no 全部', async () => {
    const view = await renderController('page');
    await waitFor(() => expect(view.current().model.status).toBe('ready'));
    expect(view.calls.some((call) => call.method === 'notifications.seen')).toBe(false);
    expect(view.current().actions.onShowAll).toBeUndefined();
  });

  it('opens a row’s target and closes the popover', async () => {
    const view = await renderController('popover');
    await waitFor(() => expect(view.current().model.status).toBe('ready'));
    const first = view.current().model.items[0];
    await act(async () => view.current().actions.onOpenItem?.(first.id));
    expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'device', deviceId: 'host-studio-0001', section: 'platforms' });
    expect(view.effects.closePopover).toHaveBeenCalledTimes(1);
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

describe('member notice handoff', () => {
  async function openable(readMembers: (id: string) => Promise<boolean>) {
    const { port, calls } = await connectNotifications({
      cases: { ...CASES, 'notifications.seen': 'see-one' },
      wrap: base => ({
        ...base,
        list: async params => {
          const outcome = await base.list(params);
          if (outcome.status !== 'ok') return outcome;
          const items = outcome.value.items.map(item => ({ ...item, unseen: true }));
          return { status: 'ok', value: { ...outcome.value, items } };
        },
      }),
    });
    const navigate = vi.fn();
    const toast = vi.fn();
    const hook = renderHook(() => useNotificationsController({
      port, mode: 'popover', session: 'reader', readMembers, navigate, closePopover: vi.fn(), notifyUnavailable: vi.fn(), toast,
    }));
    await waitFor(() => expect(hook.result.current.model.status).toBe('ready'));
    const id = hook.result.current.model.items[2].id;
    const click = () => hook.result.current.actions.onOpenItem?.(id);
    const writes = () => calls.filter(call => call.method === 'notifications.seen').map(call => call.params);
    return { hook, click, id, navigate, writes, toast };
  }

  it('waits for the matching roster to render and consumes its visit only once', async () => {
    const read = vi.fn(async () => true);
    const { click, id, navigate, writes } = await openable(read);
    await act(async () => click());
    const [route] = navigate.mock.calls[0];
    expect(read).toHaveBeenCalledWith(route.orgId);
    expect(writes()).toEqual([]);
    await act(async () => {
      confirmNotificationVisit(route, 'reader', true);
      confirmNotificationVisit(route, 'reader', true);
    });
    expect(writes()).toEqual([{ eventId: id }]);
  });

  it.each(['same-name', 'unavailable', 'switched', 'wrong-tab'])('does not acknowledge a %s destination', async mismatch => {
    const { click, navigate, writes } = await openable(async () => true);
    await act(async () => click());
    const [route] = navigate.mock.calls[0];
    confirmNotificationVisit({
      ...route,
      orgId: mismatch === 'same-name' ? 'different' : route.orgId,
      tab: mismatch === 'wrong-tab' ? 'overview' : route.tab,
    }, mismatch === 'switched' ? 'other' : 'reader', mismatch !== 'unavailable');
    confirmNotificationVisit(route, 'reader', true);
    expect(writes()).toEqual([]);
  });

  it.each([false, true])('keeps a refused or failed roster read unread (throws %s)', async throws => {
    const { click, toast, navigate, writes } = await openable(async () => {
      if (throws) throw new Error('offline');
      return false;
    });
    await act(async () => click());
    expect(navigate).not.toHaveBeenCalled();
    expect(toast).toHaveBeenCalledOnce();
    expect(writes()).toEqual([]);
  });

  it('discards a fresh roster result after the user has closed the popover', async () => {
    let finish!: (ok: boolean) => void;
    const { click, hook, navigate, writes } = await openable(() => new Promise(resolve => { finish = resolve; }));
    const result = click();
    hook.unmount();
    finish(true);
    await result;
    expect(navigate).not.toHaveBeenCalled();
    expect(writes()).toEqual([]);
  });
});
