/** F02.06. The browser refused the first request. The desktop still needs a fresh welcome entry. */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, expect, it, vi } from 'vitest';
import { App } from '../../../src/App';
import type { GeneratedClient } from '../../../src/client/generated';
import { createConnectedAccountPort } from '../../../src/features/account';
import { renderWithNotifications } from '../../support/notify-harness';

afterEach(() => { vi.restoreAllMocks(); });

it.each(['denied', 'expired'] as const)('returns to 立即加入 after %s and starts another login only on request', async state => {
  const user = userEvent.setup();
  vi.spyOn(window, 'open').mockReturnValue(null);
  const operations: { kind: 'login'; operationId: string; state: typeof state; receiptId: null }[] = [];
  const status = vi.fn(async () => ({
    ok: true, phase: 'bootstrap', authenticated: false, owner: null, deviceReady: false,
    initialized: false, nextActions: [], operations: [...operations],
  }));
  const begin = vi.fn(async ({ operationKey }: { operationKey: string }) => ({
    ok: true, operationId: 'login-' + operationKey, intent: 'login', state: 'pending', owner: null, verification: null,
  }));
  const get = vi.fn(async ({ operationId }: { operationId: string }) => {
    const receipt = { kind: 'login', operationId, state, receiptId: null } as const;
    operations.push(receipt);
    return { ok: true, operation: { ...receipt, verification: null, owner: null } };
  });
  const client = { onboarding: { status }, auth: { login: { begin }, operation: { get } } };
  const { actions } = createConnectedAccountPort(client as unknown as Pick<GeneratedClient, 'auth' | 'onboarding'>,
    () => ({ available: true }));
  renderWithNotifications(<App capabilities={{ account: actions }} />);
  const click = async (name: string) => user.click(await screen.findByRole('button', { name }));
  await click('立即加入');
  await click('去登录');
  await click('登录 mobe');
  await waitFor(() => expect(get).toHaveBeenCalledTimes(1));
  expect(await screen.findByText(state === 'denied' ? /授权未获允许/ : /授权已过期/)).toBeInTheDocument();
  expect(await screen.findByRole('button', { name: '登录 mobe' })).toBeEnabled();
  const settings = screen.getByRole('region', { name: '用户设置' });
  await user.click(within(settings).getByRole('button', { name: '返回对话' }));
  expect(begin).toHaveBeenCalledTimes(1);
  expect(document.querySelector('.chat-view, [data-mobe-card="true"][aria-current="true"]')).toBeNull();
  await waitFor(() => expect(screen.queryByText('账号状态未确认')).not.toBeInTheDocument());
  await click('立即加入');
  await click('去登录');
  expect(begin).toHaveBeenCalledTimes(1);
  await click('登录 mobe');
  await waitFor(() => expect(get).toHaveBeenCalledTimes(2));
  expect(begin).toHaveBeenCalledTimes(2);
  expect(operations[1].operationId).not.toBe(operations[0].operationId);
});
