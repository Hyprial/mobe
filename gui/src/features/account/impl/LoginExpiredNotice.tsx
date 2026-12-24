/**
 * Decision record (#2671 login-expired notice, 2026-12-24):
 * - Shared desktop and phone notice for routes (such as OrgOverviewRoute) that
 *   keep working while `onboarding.status` reports `authenticated: true` with
 *   `loginExpired: true`. Renders nothing when `loginExpired` is absent or not
 *   strictly `true`, keeping the page identical to its baseline.
 * - Mounting re-reads account status silently through the shared account
 *   session once startup has loaded and while no login operation is running,
 *   without flashing a loading state.
 * - Clicking 「登录」 starts `session.run('login')` synchronously inside the
 *   click gesture (opening the authorization popup before any await and
 *   dispatching `auth.relogin`) and then navigates to 用户设置 so the user can
 *   follow progress there. Uses the existing `Notice` and `Button` primitives
 *   with no custom styles.
 */
import { useEffect } from 'react';
import { Notice } from '../../../components/primitives';
import type { AccountActions } from './account-types';
import { useAccountSettings } from './useAccountSettings';

export const LOGIN_EXPIRED_COPY = {
  title: '登录已失效，请重新登录',
  detail: '收发消息不受影响',
  action: '登录',
} as const;

export interface LoginExpiredNoticeProps {
  readonly accountActions: AccountActions;
  readonly onOpenSettings: () => void;
}

export function LoginExpiredNotice({ accountActions, onOpenSettings }: LoginExpiredNoticeProps) {
  const session = useAccountSettings(accountActions);
  const refreshAccount = session.refresh;
  useEffect(() => {
    void refreshAccount();
  }, [refreshAccount]);

  const account = session.snapshot.account;
  if (account.status !== 'authenticated' || account.loginExpired !== true) {
    return null;
  }

  const loginBlocked = session.busy !== null || !session.canLogout;
  const handleSignIn = () => {
    if (accountActions.loginRefusal?.()) {
      void session.run('login');
      return;
    }
    void session.run('login');
    onOpenSettings();
  };

  return (
    <Notice
      tone="warning"
      title={LOGIN_EXPIRED_COPY.title}
      action={session.hasLogin ? {
        label: LOGIN_EXPIRED_COPY.action,
        disabled: loginBlocked,
        onClick: handleSignIn,
      } : undefined}
    >
      {LOGIN_EXPIRED_COPY.detail}
    </Notice>
  );
}
