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
 * - Unfinished renewal (#2671, 2026-12-25): an expired account with a pending
 *   login receipt shows the unfinished-renewal texts and one 「查看登录」 action
 *   that only opens 用户设置; it starts no sign-in and opens no window.
 * - Copy scope (#2671, 2026-12-28): keep the detail line strictly within
 *   verified account and organization-credential scope instead of promising
 *   end-to-end messaging continuity that was not tested under expired credentials.
 */
import { useEffect } from 'react';
import { Notice } from '../../../components/primitives';
import type { AccountActions } from './account-types';
import { useAccountSettings } from './useAccountSettings';

export const LOGIN_EXPIRED_COPY = {
  title: '登录已失效，请重新登录',
  detail: '账号仍保持登录状态，重新登录以恢复组织加入与登记等操作',
  action: '登录',
} as const;

export const LOGIN_PENDING_COPY = {
  title: '上一次登录还没有完成',
  detail: '请在浏览器完成授权，或取消后重新登录。',
  action: '查看登录',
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

  if (session.snapshot.pendingLogin !== undefined) {
    return (
      <Notice
        tone="warning"
        title={LOGIN_PENDING_COPY.title}
        action={{ label: LOGIN_PENDING_COPY.action, onClick: onOpenSettings }}
      >
        {LOGIN_PENDING_COPY.detail}
      </Notice>
    );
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
