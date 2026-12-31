/**
 * Decision record (GUI rework P4 layer D, 2026-12-09; P4-plan §1.2, §1.3):
 * - The account comes from the shared account session (useAccountSettings); this page reads it, it does not own
 *   it. The theme is passed in by the route, because the theme is shell state and a feature does not import app/.
 * - 显示名称 is a target-value write sent once. On a revision conflict the field takes the daemon's current value
 *   and says so. On an unknown outcome the profile is read again and compared with the target; nothing is resent.
 *   A catalog refusal goes through useNotifyUnavailable and keeps the control (§4.7).
 * - The draft follows the daemon value until the user edits it, so a late read never overwrites typing.
 * - A save holds the generation it started in and drops its answer, and the re-read after an unknown outcome,
 *   once the ports change or the page unmounts. A port change starts the form afresh (critic-509 M4,
 *   2026-12-09).
 * - 退出本机登录 is one confirmation used by the account menu and the 账号与登录 page alike. Its outcome is read
 *   from the session after the call settles: logged out closes it, unknown closes it with a toast and is not
 *   retried, failed stays open with the reason, a refusal closes it (the session already reported it).
 *   The confirm button is off while the session is busy (an account read included) or blocked by an
 *   unconfirmed earlier logout, so a confirmation is never taken that the session would drop and then close
 *   the dialog silently (critic-509 m2, 2026-12-09).
 * - useDisplayName is the sidebar's read of the same profile; it reads once per port set and does not follow
 *   a save made on the settings page until the next mount.
 * - Login expiry & silent page-open refresh (#2671, 2026-12-24): when `account.status === 'authenticated'` and
 *   `account.loginExpired === true`, `signInOf` returns the existing sign-in block with the two-line expiry copy
 *   instead of `null`, and `onSignIn` dispatches `session.run('login')` (which drives `auth.relogin`) because
 *   `session.retry()` is a no-op for authenticated accounts. Opening 用户设置 also triggers `session.refresh()`
 *   once on mount (skipped while a login is running, with no loading flash).
 * - Unfinished renewal (#2671, 2026-12-25): an expired account with `snapshot.pendingLogin` and no running
 *   operation shows the unfinished-renewal copy, hides 「登录 mobe」 and offers 「取消授权」 (`session.cancel()`);
 *   after a confirmed cancellation the ordinary expired block returns.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { ClientError, methodRefusal } from '../../../../client';
import type { MobeLook } from '../../../../components/avatar';
import { useNotify, useNotifyUnavailable } from '../../../../components/notifications';
import { LOGIN_EXPIRED_COPY, LOGIN_PENDING_COPY } from '../LoginExpiredNotice';
import type { AccountActions } from '../account-types';
import { useAccountSettings } from '../useAccountSettings';
import { ProfileConflict, type UserProfile, type UserProfileApis } from './profile-apis';
import {
  type SignInModel,
  toUserSettingsViewModel,
  validateDisplayName,
  type AccountState,
  type NameForm,
  type ProfileState,
  type ThemeChoice,
  type UserSettingsActions,
  type UserSettingsSection,
  type UserSettingsViewModel,
} from './user-settings-view-model';

export const PROFILE_COPY = {
  subject: '保存显示名称',
  saved: (name: string) => `显示名称已改为 ${name}`,
  conflict: '名字已在别处修改，已更新为最新值',
  unknownSettled: '已显示刚读到的名字，与刚才提交的不同。没有再次保存。',
  unknownUnread: '暂时无法确认是否保存成功，请稍后重新核对。不会重复提交。',
  failed: (code: string) => {
    if (code === 'DAEMON_UNAVAILABLE') return '暂时无法保存显示名称，输入已保留。请稍后再次点「保存」。';
    if (code === 'CALLER_NOT_AUTHORIZED' || code === 'LOCAL_OPERATOR_REQUIRED') return '无法确认当前账号，请先在本机检查登录状态。';
    if (code === 'INVALID_ARGUMENT') return '请检查显示名称，修改后再次保存。';
    return `保存没有完成（${code}）。`;
  },
} as const;

export const LOGOUT_COPY = {
  unknown: '退出结果未知，请刷新账号状态核对',
  failed: (code: string) => `退出没有完成（${code}）。`,
  inspect: '上次退出的结果还需要核对，请先刷新账号状态。',
} as const;

type AccountSession = ReturnType<typeof useAccountSettings>;

export function accountStateOf(session: AccountSession, connected: boolean): AccountState {
  const account = session.snapshot.account;
  if (!session.statusLoaded && session.busy === 'read') return { kind: 'loading' };
  if (account.status === 'authenticated') return { kind: 'signed-in', name: account.username ?? account.owner ?? '本机账号' };
  if (account.status === 'unauthenticated' || !connected) return { kind: 'signed-out' };
  return { kind: 'unconfirmed', message: account.message ?? null };
}

export function signInOf(session: AccountSession, canRead: boolean): SignInModel | null {
  const account = session.snapshot.account;
  const expired = account.status === 'authenticated' && account.loginExpired === true;
  if ((account.status === 'authenticated' && !expired) || (!session.hasLogin && !canRead)) return null;
  const loading = !session.statusLoaded && session.busy === 'read';
  const pendingExpired = expired && session.snapshot.pendingLogin !== undefined && session.busy === null;
  const restored = account.status === 'unknown' && session.snapshot.pendingLogin && session.busy === null
    ? account.pendingAuthorization : undefined;
  const status: SignInModel['status'] = loading ? null
    : expired
      ? pendingExpired
        ? { tone: 'status', text: LOGIN_PENDING_COPY.title, detail: LOGIN_PENDING_COPY.detail }
        : { tone: 'status', text: LOGIN_EXPIRED_COPY.title, detail: LOGIN_EXPIRED_COPY.detail }
      : account.status === 'unauthenticated' ? { tone: 'status', text: '未登录' }
        : account.status === 'failed' ? { tone: 'error', text: account.message }
          : account.status === 'unavailable' ? (account.message ? { tone: 'error', text: account.message } : null)
            : { tone: 'status', text: account.message ?? '暂时无法读取账号信息，请刷新重试。' };
  return {
    loading,
    confirmedSignedOut: !loading && account.status === 'unauthenticated',
    status,
    canLogin: session.hasLogin && restored === undefined && !pendingExpired,
    signingIn: session.busy === 'login',
    busy: session.busy !== null,
    loginBlocked: session.busy !== null || !session.canLogout,
    cancellable: session.busy === 'device' || restored !== undefined || pendingExpired,
    progress: restored ?? (session.busy === 'login' ? session.progress : null),
    active: session.busy === 'login' || session.busy === 'read' || !!restored,
  };
}

function outcomeUnknown(error: unknown): boolean {
  return error instanceof ClientError && (error.dispatch === 'unknown' || error.code === 'SUBMIT_OUTCOME_UNKNOWN');
}

function codeOf(error: unknown): string {
  return error instanceof ClientError ? error.code : 'UNKNOWN';
}

const EMPTY_FORM: NameForm = { draft: '', saving: false, error: null, notice: null };

function useProfile(apis: UserProfileApis | undefined) {
  const notify = useNotify();
  const notifyUnavailable = useNotifyUnavailable();
  const [profile, setProfile] = useState<ProfileState | null>(apis?.get ? { kind: 'loading' } : null);
  const [form, setForm] = useState<NameForm>(EMPTY_FORM);
  const edited = useRef(false);
  const generation = useRef(0);

  const adopt = useCallback((value: UserProfile, notice: string | null) => {
    edited.current = false;
    setProfile({ kind: 'ready', displayName: value.displayName, revision: value.revision });
    setForm({ draft: value.displayName ?? '', saving: false, error: null, notice });
  }, []);

  const read = useCallback(async () => {
    const get = apis?.get;
    if (!get) return;
    const current = ++generation.current;
    setProfile({ kind: 'loading' });
    try {
      const value = await get();
      if (current !== generation.current) return;
      setProfile({ kind: 'ready', displayName: value.displayName, revision: value.revision });
      if (!edited.current) setForm((prev) => ({ ...prev, draft: value.displayName ?? '' }));
    } catch {
      if (current === generation.current) setProfile({ kind: 'failed' });
    }
  }, [apis]);

  useEffect(() => {
    edited.current = false;
    setForm(EMPTY_FORM);
    void read();
    return () => { ++generation.current; };
  }, [read]);

  const verify = useCallback(async (mine: number, target: string) => {
    const get = apis?.get;
    if (!get) return;
    try {
      const current = await get();
      if (mine !== generation.current) return;
      if (current.displayName === target) {
        adopt(current, null);
        notify({ tone: 'success', text: PROFILE_COPY.saved(target) });
      } else {
        adopt(current, PROFILE_COPY.unknownSettled);
      }
    } catch {
      if (mine === generation.current) {
        setForm(prev => ({ ...prev, saving: false, needsCheck: true, error: PROFILE_COPY.unknownUnread }));
      }
    }
  }, [apis, adopt, notify]);

  const retry = useCallback(() => {
    if (form.saving) return;
    if (!form.needsCheck) return read();
    setForm(prev => ({ ...prev, saving: true, error: null }));
    return verify(++generation.current, form.draft.trim());
  }, [form, read, verify]);

  const save = useCallback(async () => {
    const set = apis?.set;
    if (form.saving || form.needsCheck) return;
    const refusal = apis?.refusals?.set ?? apis?.refusals?.get;
    if (refusal) {
      notifyUnavailable(PROFILE_COPY.subject, refusal);
      return;
    }
    if (!set || profile?.kind !== 'ready') return;
    const invalid = validateDisplayName(form.draft);
    if (invalid) {
      setForm((prev) => ({ ...prev, error: invalid, notice: null }));
      return;
    }
    const target = form.draft.trim();
    const mine = ++generation.current;
    setForm((prev) => ({ ...prev, saving: true, error: null, notice: null }));
    try {
      const saved = await set(target, profile.revision);
      if (mine !== generation.current) return;
      adopt(saved, null);
      notify({ tone: 'success', text: PROFILE_COPY.saved(saved.displayName ?? target) });
    } catch (error) {
      if (mine !== generation.current) return;
      if (error instanceof ProfileConflict) {
        adopt(error.current, PROFILE_COPY.conflict);
        return;
      }
      const refusal = methodRefusal(error);
      if (refusal) {
        setForm((prev) => ({ ...prev, saving: false }));
        notifyUnavailable(PROFILE_COPY.subject, refusal);
        return;
      }
      if (!outcomeUnknown(error)) {
        setForm((prev) => ({ ...prev, saving: false, error: PROFILE_COPY.failed(codeOf(error)) }));
        return;
      }
      await verify(mine, target);
    }
  }, [apis, profile, form, adopt, notify, notifyUnavailable, verify]);

  const change = useCallback((value: string) => {
    edited.current = true;
    setForm((prev) => ({ ...prev, draft: value, error: null, notice: null }));
  }, []);

  return { profile, form, retry, save, change };
}

export interface UserSettingsControllerInput {
  readonly section: UserSettingsSection | 'language' | undefined;
  readonly accountActions: AccountActions;
  readonly connected: boolean;
  readonly profile: UserProfileApis | undefined;
  readonly theme: ThemeChoice;
  readonly onChooseTheme: (theme: ThemeChoice) => void;
  readonly deviceName: string | null;
  readonly localDeviceId?: string | null;
  readonly onOpenSection: (section: UserSettingsSection) => void;
  readonly onOpenAvatar?: () => void;
  readonly avatar?: { readonly look: MobeLook | null; readonly image: string | null } | null;
  readonly onAskLogout?: () => void;
}

export function useUserSettingsController(
  input: UserSettingsControllerInput,
): { readonly model: UserSettingsViewModel; readonly actions: UserSettingsActions } {
  const session = useAccountSettings(input.accountActions);
  const refreshAccount = session.refresh;
  useEffect(() => {
    void refreshAccount();
  }, [refreshAccount]);
  const profile = useProfile(input.profile);
  const canEditName = Boolean((input.profile?.get || input.profile?.refusals?.get)
    && (input.profile?.set || input.profile?.refusals?.set));
  const canLogout = Boolean(input.onAskLogout) && session.hasLogout;
  const account = session.snapshot.account;
  const loginExpired = account.status === 'authenticated' && account.loginExpired === true;
  const model = toUserSettingsViewModel({
    section: input.section,
    account: accountStateOf(session, input.connected),
    canChangeAvatar: Boolean(input.onOpenAvatar),
    avatar: input.avatar ?? null,
    profile: input.profile?.refusals?.get ? { kind: 'declined' } : profile.profile,
    canEditName,
    form: profile.form,
    theme: input.theme,
    deviceName: input.deviceName,
    localDeviceId: input.localDeviceId ?? null,
    canLogout,
    logoutBusy: session.busy === 'logout',
    accountBusy: session.busy !== null,
    signIn: signInOf(session, typeof input.accountActions.getAccountState === 'function'),
  });
  const actions: UserSettingsActions = {
    onOpenSection: input.onOpenSection,
    ...(input.onOpenAvatar ? { onOpenAvatar: input.onOpenAvatar } : {}),
    onChangeName: profile.change,
    onSaveName: () => void profile.save(),
    onRetryProfile: () => void profile.retry(),
    onChooseTheme: input.onChooseTheme,
    onRefreshAccount: () => void session.run('read', '刷新账号状态'),
    ...(canLogout && input.onAskLogout ? { onAskLogout: input.onAskLogout } : {}),
    onSignIn: () => {
      if (!loginExpired) {
        void session.retry();
        return;
      }
      if (session.busy === 'login') {
        void session.cancel().then((confirmed) => {
          if (confirmed) void session.run('login');
        });
        return;
      }
      void session.run('login');
    },
    onCancelSignIn: () => void session.cancel(),
    ...(input.accountActions.openAuthorization ? { onOpenAuthorization: input.accountActions.openAuthorization } : {}),
  };
  return { model, actions };
}

export interface LogoutConfirmModel {
  readonly busy: boolean;
  readonly error: string | null;
  readonly blocked: string | null;
  readonly canConfirm: boolean;
}

export interface LogoutConfirmActions {
  readonly onConfirm: () => void;
  readonly onCancel: () => void;
}

export function useLogoutConfirm(
  accountActions: AccountActions,
  close: () => void,
): { readonly available: boolean; readonly model: LogoutConfirmModel; readonly actions: LogoutConfirmActions } {
  const session = useAccountSettings(accountActions);
  const notify = useNotify();
  const [error, setError] = useState<string | null>(null);
  const [settled, setSettled] = useState(0);
  const handled = useRef(0);
  const busy = session.busy === 'logout';
  const canConfirm = session.busy === null && session.canLogout;
  const outcome = session.logoutState;

  useEffect(() => {
    if (settled === handled.current) return;
    handled.current = settled;
    if (outcome?.status === 'failed') {
      setError(outcome.code ? LOGOUT_COPY.failed(outcome.code) : outcome.message ?? LOGOUT_COPY.failed('UNKNOWN'));
      return;
    }
    if (outcome?.status === 'unknown') notify({ tone: 'warning', text: LOGOUT_COPY.unknown });
    close();
  }, [settled, outcome, close, notify]);

  return {
    available: session.hasLogout,
    model: { busy, error, blocked: session.canLogout ? null : LOGOUT_COPY.inspect, canConfirm },
    actions: {
      onConfirm: () => {
        if (!canConfirm) return;
        setError(null);
        void session.logout().finally(() => setSettled((count) => count + 1));
      },
      onCancel: () => {
        if (!busy) close();
      },
    },
  };
}

export function useDisplayName(apis: UserProfileApis | undefined): string | null {
  const [name, setName] = useState<string | null>(null);
  useEffect(() => {
    const get = apis?.get;
    if (!get) {
      setName(null);
      return undefined;
    }
    let live = true;
    const controller = new AbortController();
    get(controller.signal).then(
      (value) => { if (live) setName(value.displayName); },
      () => { if (live) setName(null); },
    );
    return () => {
      live = false;
      controller.abort();
    };
  }, [apis]);
  return name;
}
