/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.1, §1.2, §6): the popover and page controller over the
 * Contract Mock: the popover marks what it loaded as seen, the page does not; rows and 「全部」 navigate and close.
 */
import { act, renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { createNotificationsPortFromClient } from '../../../src/features/notifications/impl/notifications-api';
import {
  useNotificationsController,
  type NotificationsControllerInput,
} from '../../../src/features/notifications/impl/use-notifications-controller';
import { connectFeedMock } from '../../support/feed-contract-mock';

const SELECTION = { scenario: 'success', cases: { 'notifications.list': 'three-kinds', 'notifications.seen': 'see-all' } } as const;

async function renderController(mode: 'popover' | 'page', without: readonly string[] = []) {
  const cases = Object.fromEntries(Object.entries(SELECTION.cases).filter(([method]) => !without.includes(method)));
  const { connection, calls } = await connectFeedMock({ scenario: SELECTION.scenario, cases }, without);
  const port = createNotificationsPortFromClient(connection.client, { access: connection.methodAccess });
  const effects = { navigate: vi.fn(), closePopover: vi.fn(), notifyUnavailable: vi.fn() };
  const input: NotificationsControllerInput = { port, mode, ...effects };
  const hook = renderHook(() => useNotificationsController(input));
  return { hook, calls, effects, current: () => hook.result.current };
}

describe('the notifications controller', () => {
  it('in the popover loads, then marks everything loaded as seen', async () => {
    const view = await renderController('popover');
    await waitFor(() => expect(view.calls.some((call) => call.method === 'notifications.seen')).toBe(true));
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
    act(() => view.current().actions.onOpenItem?.(first.id));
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
