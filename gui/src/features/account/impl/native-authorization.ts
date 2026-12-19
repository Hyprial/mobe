/**
 * Decision record (#1301 native authorization opener, 2026-12-19)
 *
 * - The desktop shell denies WebView popups, so `window.open('about:blank')`
 *   can never become the authorization page there. When the shell injects its
 *   opener, this adapter adds `openAuthorization` to the account actions; the
 *   shared hook then skips the blank popup and the panel shows its native
 *   「打开授权页」 button. Plain browsers get no adapter and keep the link and
 *   blank-popup fallback unchanged (single GUI: only the capability differs).
 * - The adapter remembers the latest safe verification URL from progress and
 *   opens it automatically once per authorization (URL + user code); repeated
 *   polls of the same authorization never open another tab. A restarted
 *   authorization with a new code or URL opens once more.
 * - Every listener sees the open outcome on the device progress
 *   (`openAvailable`, `openOpened` or `openError`), so the panel's retry text
 *   follows the real acknowledgement; later polls of the same authorization
 *   keep carrying it.
 * - `openAuthorization()` reopens the latest URL; without one it fails closed
 *   with a non-retryable answer and opens nothing.
 * - A login restored from its receipt after a relaunch (a pending
 *   `readLoginOperation` or status result with `pendingAuthorization`) also
 *   sets the latest URL, so the restored 「打开授权页」 button opens it. A restore
 *   never opens the browser by itself: only a login started here auto-opens.
 */
import type { AuthOpenResult, AuthorizationOpener } from '../../../platform/auth';
import type { AccountActionResult, AccountActions, AccountProgress } from './account-types';
import { safeAuthorizationUrl } from './authorization-url';

type OpenFields = Pick<AccountProgress, 'openAvailable' | 'openOpened' | 'openError'>;

function openFields(result: AuthOpenResult): OpenFields {
  return result.ok && result.opened
    ? { openAvailable: true, openOpened: true }
    : { openAvailable: true, openError: result.code ?? 'AUTHORIZATION_OPEN_FAILED' };
}

export function withNativeAuthorization(actions: AccountActions, open: AuthorizationOpener): AccountActions {
  const subscribe = actions.subscribeAccountProgress;
  const listeners = new Set<(progress: AccountProgress) => void>();
  let detach: (() => void) | null = null;
  let latest: string | null = null;
  let opened: { key: string; fields: OpenFields | null } | null = null;

  const remember = (account: AccountActionResult): void => {
    const pending = account.status === 'unknown' ? account.pendingAuthorization : undefined;
    const url = pending?.event === 'device' ? safeAuthorizationUrl(pending.verificationUri) : undefined;
    if (url) latest = url;
  };
  const read = actions.readLoginOperation;
  const status = actions.getAccountState;
  const deliver = (listener: (progress: AccountProgress) => void, progress: AccountProgress): void => {
    try { listener(progress); } catch { return; }
  };
  const emit = (progress: AccountProgress): void => {
    for (const listener of [...listeners]) deliver(listener, progress);
  };
  const receive = (progress: AccountProgress): void => {
    const url = progress.event === 'device' ? safeAuthorizationUrl(progress.verificationUri) : undefined;
    if (!url) { emit(progress); return; }
    latest = url;
    const key = `${url}\n${progress.userCode ?? ''}`;
    if (opened?.key === key) { emit({ ...progress, openAvailable: true, ...opened.fields }); return; }
    const attempt: { key: string; fields: OpenFields | null } = { key, fields: null };
    opened = attempt;
    emit({ ...progress, openAvailable: true });
    void open(url).then(result => {
      if (opened !== attempt) return;
      attempt.fields = openFields(result);
      emit({ ...progress, ...attempt.fields });
    });
  };

  return Object.freeze({
    ...actions,
    ...(read ? {
      async readLoginOperation(operationId: string): Promise<AccountActionResult> {
        const account = await read.call(actions, operationId);
        remember(account);
        return account;
      },
    } : {}),
    ...(status ? {
      async getAccountState() {
        const snapshot = await status.call(actions);
        remember(snapshot.account);
        return snapshot;
      },
    } : {}),
    ...(subscribe ? {
      subscribeAccountProgress(listener: (progress: AccountProgress) => void): () => void {
        listeners.add(listener);
        detach ??= subscribe.call(actions, receive);
        return () => {
          listeners.delete(listener);
          if (listeners.size === 0 && detach) { const stop = detach; detach = null; stop(); }
        };
      },
    } : {}),
    async openAuthorization(): Promise<AuthOpenResult> {
      if (!latest) return { ok: false, opened: false, retryable: false };
      const result = await open(latest);
      if (opened) opened.fields = openFields(result);
      return result;
    },
  });
}
