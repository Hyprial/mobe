/*
 * Decision record (GUI rework P4 layer D, 2026-12-09): the one 退出本机登录 confirmation. Its outcome is read from
 * the session after the call settles: logged out closes it, unknown closes it with a warning and blocks another
 * logout until the account is read again, failed stays open with the code, a refusal closes it with the
 * unavailable notice. `close` is a spy, so the dialog stays mounted and the later state can be observed.
 */
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import {
  LOGOUT_COPY,
  LogoutConfirmView,
  useLogoutConfirm,
  type AccountActions,
  type AccountLogoutResult,
} from '../../../../src/features/account';
import { expectUnavailableToast, renderWithNotifications } from '../../../support/notify-harness';

function Confirm({ actions, close }: { readonly actions: AccountActions; readonly close: () => void }) {
  const { available, model, actions: confirm } = useLogoutConfirm(actions, close);
  return available ? <LogoutConfirmView model={model} actions={confirm} /> : null;
}

function accountWith(result: AccountLogoutResult) {
  const logoutAccount = vi.fn(async () => result);
  const actions: AccountActions = {
    getAccountState: async () => ({
      account: { status: 'authenticated', owner: 'owner@example.invalid' },
      device: { status: 'ready' },
    }),
    logoutAccount,
  };
  return { actions, logoutAccount };
}

async function confirm() {
  await userEvent.setup().click(await screen.findByRole('button', { name: '退出登录' }));
}

describe('退出本机登录 confirmation', () => {
  it('renders nothing without the logout port', () => {
    renderWithNotifications(<Confirm actions={{ getAccountState: vi.fn() }} close={vi.fn()} />);
    expect(screen.queryByRole('button', { name: '退出登录' })).toBeNull();
  });

  it('closes after a confirmed logout', async () => {
    const { actions, logoutAccount } = accountWith({ status: 'logged-out' });
    const close = vi.fn();
    renderWithNotifications(<Confirm actions={actions} close={close} />);
    await confirm();
    await waitFor(() => expect(close).toHaveBeenCalledTimes(1));
    expect(logoutAccount).toHaveBeenCalledTimes(1);
  });

  it('closes an unknown outcome with a warning and blocks another logout until the account is read', async () => {
    const { actions, logoutAccount } = accountWith({ status: 'unknown', nextAction: 'inspect' });
    const close = vi.fn();
    renderWithNotifications(<Confirm actions={actions} close={close} />);
    await confirm();
    await waitFor(() => expect(close).toHaveBeenCalledTimes(1));
    expect(await screen.findByText(LOGOUT_COPY.unknown)).toBeInTheDocument();
    expect(await screen.findByText(LOGOUT_COPY.inspect)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '退出登录' })).toBeDisabled();
    await confirm();
    expect(logoutAccount).toHaveBeenCalledTimes(1);
  });

  it('does not take a confirmation while the account is being read, and does not close silently', async () => {
    const logoutAccount = vi.fn(async (): Promise<AccountLogoutResult> => ({ status: 'logged-out' }));
    const actions: AccountActions = {
      getAccountState: () => new Promise(() => undefined),
      logoutAccount,
    };
    const close = vi.fn();
    renderWithNotifications(<Confirm actions={actions} close={close} />);
    await confirm();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(close).not.toHaveBeenCalled();
    expect(logoutAccount).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '退出登录' })).toBeDisabled();
  });

  it('stays open with the code when the logout failed', async () => {
    const { actions } = accountWith({ status: 'failed', code: 'AUTH_LOGOUT_FAILED', message: 'failed' });
    const close = vi.fn();
    renderWithNotifications(<Confirm actions={actions} close={close} />);
    await confirm();
    expect(await screen.findByRole('alert')).toHaveTextContent(LOGOUT_COPY.failed('AUTH_LOGOUT_FAILED'));
    expect(close).not.toHaveBeenCalled();
  });

  it('closes a refusal with the unavailable notice', async () => {
    const { actions } = accountWith({ status: 'failed', refusal: { code: 'METHOD_NOT_FOUND', source: 'auth.logout' } });
    const close = vi.fn();
    renderWithNotifications(<Confirm actions={actions} close={close} />);
    await confirm();
    await waitFor(() => expect(close).toHaveBeenCalledTimes(1));
    expectUnavailableToast('退出本机登录暂不可用。');
  });
});
