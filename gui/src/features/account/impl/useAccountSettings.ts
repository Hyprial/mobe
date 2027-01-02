/**
 * Decision record (settings account real chain, 2026-11-09)
 *
 * - A confirmed logout must move the displayed snapshot to the status receipt.
 *   When the action result carries no snapshot (the connected GeneratedClient
 *   port), the hook re-reads via getAccountState and adopts whatever the receipt
 *   projects — including unavailable/unknown; a rejected or missing read
 *   projects the shared unknown snapshot instead of keeping the stale owner.
 * - A failed logout also re-reads status. An inspect receipt keeps mutations
 *   disabled until the host is reopened; refresh never retries removal.
 * - run('read') is exempt from the operation gate: status reads dispatch no
 *   mutating request, so refresh stays usable while a cancellation is
 *   unconfirmed, and a successful read re-admits login by proving a terminal
 *   state. begin/logout keep the existing gates.
 * - A call refused before dispatch (catalog or composition) carries a
 *   `refusal` on its result. The user operation that met it is reported once
 *   through the notification port (`${subject}暂不可用。`, source `method · CODE`);
 *   the subject is the operated control's own label (a caller may pass it to
 *   `run`; 登录 names the operation of 登录 mobe and 重试登录)
 *   and leaves the snapshot, busy gate and logout state as they were; the
 *   section keeps its controls. The mount read is not an operation: a status
 *   refused before dispatch is adopted with its refusal, the status field and
 *   the initialisation block that depend on it render nothing (device cards with
 *   ports still render), and nothing is
 *   notified. A read that was dispatched and failed keeps its failed state.
 *   The raw session returns the refusal and the consumer hook reports it, so
 *   the shared session mounted above the notification provider never needs it;
 *   AppShell passes its own notifier.
 * - Refusals known before any side effect (loginRefusal, cancelRefusal on the
 *   action port, synchronous) are checked first: a refused login opens no
 *   window and sets no busy state, a refused cancellation neither closes the
 *   running login's window nor supersedes it. retry() checks the login
 *   refusal before it cancels or reads anything.
 * - An unreconciled login receipt (snapshot.pendingLogin, the 核对 state) takes
 *   precedence: the refusal pre-check is skipped so the port's own "verify the
 *   previous attempt" answer is the one the user gets.
 * - An unknown-state retry reads status first. With no read entry point the
 *   retry falls through to the login action itself (unavailable sources then
 *   surface their refusal); a failed read projects the explicit unavailable
 *   status instead of returning silently.
 * - The account actions port moved into this feature (GUI rework F-d1,
 *   2026-12-08) together with the result types it returns; the first-run wizard
 *   that used to host them is retired, so the port carries no setup, model-key
 *   or reply-confirmation actions.
 * - Silent page-open re-read (#2671, 2026-12-24): `AccountSessionProvider`
 *   reads `getAccountState` once at startup. `refresh()` lets User Settings and
 *   Organisation routes re-read status when opened after startup without
 *   setting `busy = 'read'` or `statusLoaded = false` (no loading flash), skips
 *   while the startup read is still settling or any account operation (such as
 *   an active login) is in flight, deduplicates concurrent silent reads, and
 *   discards late answers if an operation begins before the read settles.
 * - Unfinished renewal (#2671, 2026-12-25): when the snapshot a poll effect
 *   started with is authenticated, its poll answer never replaces the account.
 *   Unfinished answers keep rescheduling from the published interval. An
 *   authenticated answer reads getAccountState once and adopts it under the
 *   same liveness, generation and pendingLogin guards, keeping the previous
 *   pendingLogin object when it still names the operation. Any other ending
 *   makes no request and, in the same guarded update, drops pendingLogin while
 *   appending the ending to endedLogins like the not-authenticated path.
 * - Poller after operations (#2671, 2026-12-25): the poll effect starts only
 *   while `busy === null`, so an operation ending with the same pendingLogin
 *   object (unconfirmed cancellation, refused read, failed device setup)
 *   restarts it without starting twice. In the authenticated branch an ended
 *   operation releases the operation gate, for the authenticated answer only
 *   once the adopted status no longer names the operation, so the next 登录 is
 *   not blocked.
 * - Until the first read answers the session shows `actions.openingAccount` when the port has one (#2429,
 *   2026-12-24: a paired phone knows its account from the handshake), otherwise the unknown snapshot.
 */
import { createContext, createElement, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import type { MethodRefusal } from '../../../client';
import { unavailableNotice, useNotify, type Notify } from '../../../components/notifications';
import type { AccountActionResult, AccountActions, AccountLogoutResult, AccountProgress, AccountSnapshot, LoginAttemptOptions, LoginEnding } from './account-types';
import { safeAuthorizationUrl } from './authorization-url';

type LoginObserver = Pick<LoginAttemptOptions, 'onOperation'> & { onResult: (result: AccountActionResult) => void };

const unknown: AccountSnapshot = {
  account: { status: 'unknown', message: '暂时无法读取账号信息，请刷新重试。' },
  device: { status: 'unknown', message: '设备状态尚未确认。' },
};
function openingSnapshot({ openingAccount }: AccountActions): AccountSnapshot {
  return openingAccount ? { ...unknown, account: openingAccount } : unknown;
}
export interface LoginLanding {
  current: { owner?: string } | null;
}

interface AccountSession {
  readonly landing?: LoginLanding;
  snapshot: AccountSnapshot;
  busy: 'read' | 'login' | 'device' | 'logout' | null;
  statusLoaded: boolean;
  logoutState: AccountLogoutResult | null;
  progress: AccountProgress | null;
  run: (kind: 'login' | 'device' | 'read', label?: string, observer?: LoginObserver) => Promise<void>;
  refresh: () => Promise<void>;
  logout: () => Promise<void>;
  cancel: () => Promise<boolean>;
  retry: () => Promise<void>;
  canLogout: boolean;
  hasLogout: boolean;
  hasLogin: boolean;
  hasDeviceInit: boolean;
}
interface Refusal { readonly subject: string; readonly detail: MethodRefusal }
interface RawSession extends Omit<AccountSession, 'run' | 'logout' | 'cancel' | 'retry'> {
  run: (kind: 'login' | 'device' | 'read', observer?: LoginObserver) => Promise<Refusal | null>;
  logout: () => Promise<Refusal | null>;
  cancel: () => Promise<{ confirmed: boolean; refusal: Refusal | null }>;
  retry: () => Promise<Refusal | null>;
}
const AccountSessionContext = createContext<{ actions: AccountActions; session: RawSession } | null>(null);

function statusRefusal(snapshot: AccountSnapshot): MethodRefusal | null {
  return snapshot.account.status === 'unavailable' ? snapshot.account.refusal ?? null : null;
}
function resultRefusal(result: { readonly status: string; readonly refusal?: MethodRefusal }): MethodRefusal | null {
  return result.status === 'unavailable' ? result.refusal ?? null : null;
}

export function AccountSessionProvider({ actions, landing, children }: { readonly actions: AccountActions; readonly landing?: LoginLanding; readonly children: ReactNode }) {
  const session = useLocalAccountSettings(actions, null, landing);
  return createElement(AccountSessionContext.Provider, { value: { actions, session } }, children);
}

export function useAccountSettings(actions: AccountActions, notifier?: Notify): AccountSession {
  const shared = useContext(AccountSessionContext);
  const raw = useLocalAccountSettings(actions, shared?.actions === actions ? shared.session : null);
  const providerNotify = useNotify();
  const notify = notifier ?? providerNotify;
  const report = (refusal: Refusal | null) => {
    if (refusal) notify(unavailableNotice(refusal.subject, refusal.detail));
  };
  return {
    landing: raw.landing, snapshot: raw.snapshot, busy: raw.busy, statusLoaded: raw.statusLoaded, logoutState: raw.logoutState, progress: raw.progress,
    canLogout: raw.canLogout, hasLogout: raw.hasLogout, hasLogin: raw.hasLogin, hasDeviceInit: raw.hasDeviceInit,
    run: async (kind, label, observer) => {
      const refusal = await raw.run(kind, observer);
      if (refusal && observer) observer.onOperation?.(null);
      else report(refusal && label ? { ...refusal, subject: label } : refusal);
    },
    refresh: raw.refresh,
    logout: async () => report(await raw.logout()),
    cancel: async () => {
      const { confirmed, refusal } = await raw.cancel();
      report(refusal);
      return confirmed;
    },
    retry: async () => report(await raw.retry()),
  };
}

function useLocalAccountSettings(actions: AccountActions, shared: RawSession | null, landing?: LoginLanding): RawSession {
  const [snapshot, setSnapshot] = useState(() => openingSnapshot(actions));
  const source = useRef(actions);
  const [busy, setBusy] = useState<'read' | 'login' | 'device' | 'logout' | null>('read');
  const [statusLoaded, setStatusLoaded] = useState(false);
  const [logoutState, setLogoutState] = useState<AccountLogoutResult | null>(null);
  const [progress, setProgress] = useState<AccountProgress | null>(null);
  const generation = useRef(0);
  const operation = useRef(false);
  const loaded = useRef(false);
  const refreshing = useRef<Promise<void> | null>(null);
  const cancelledSnapshot = useRef<AccountSnapshot | null>(null);
  const popup = useRef<Window | null>(null);
  const closeBlank = () => {
    const window = popup.current; popup.current = null;
    try { if (window && !window.closed && window.location.href === 'about:blank') window.close(); } catch { /* User-owned auth page. */ }
  };
  useEffect(() => {
    if (shared !== null) return;
    let disposed = false;
    const id = ++generation.current;
    source.current = actions;
    loaded.current = false;
    refreshing.current = null;
    setSnapshot(openingSnapshot(actions));
    setStatusLoaded(false);
    setBusy('read'); setLogoutState(null);
    const unsubscribe = actions.subscribeAccountProgress?.(event => {
      if (disposed || !operation.current) return;
      setProgress(event);
      const url = safeAuthorizationUrl(event.verificationUri);
      const target = popup.current;
      if (url && target && !actions.openAuthorization) {
        popup.current = null;
        try { if (!target.closed) target.location.replace(url); } catch { /* Visible link remains. */ }
      }
    });
    void (actions.getAccountState?.() ?? Promise.resolve(unknown)).then(value => {
      if (!disposed && id === generation.current) setSnapshot(value);
    }).catch(() => {
      if (!disposed && id === generation.current) setSnapshot({
        account: { status: 'unavailable', message: '账号服务不可用，请检查本机服务后刷新状态。' },
        device: unknown.device,
      });
    }).finally(() => {
      if (!disposed && id === generation.current) { loaded.current = true; setBusy(null); setStatusLoaded(true); }
    });
    return () => {
      // Unmount stops polling and drops stale responses. It never cancels the
      // server-side operation implicitly: that is an explicit user action.
      disposed = true; generation.current += 1; unsubscribe?.(); closeBlank();
      operation.current = false; loaded.current = false; refreshing.current = null;
    };
  }, [actions, shared !== null]);

  const idle = busy === null;
  useEffect(() => {
    if (shared !== null || !idle || !snapshot.pendingLogin || !actions.readLoginOperation) return;
    let disposed = false;
    const id = generation.current;
    const pending = snapshot.pendingLogin;
    const read = actions.readLoginOperation;
    const authenticated = snapshot.account.status === 'authenticated';
    let timer: number | undefined;
    const refresh = async () => {
      if (disposed || id !== generation.current) return;
      const account = await read(pending.operationId).catch(() => null);
      if (!account) return;
      if (disposed || id !== generation.current) return;
      const ending: LoginEnding | undefined = account.status === 'failed' ? account.loginEnding ?? 'failed'
        : account.status === 'unauthenticated' ? 'cancelled' : undefined;
      const withEnding = (previous: AccountSnapshot): AccountSnapshot['endedLogins'] =>
        ending ? [...(previous.endedLogins ?? []), { operationId: pending.operationId, ending }] : previous.endedLogins;
      if (authenticated) {
        if (account.status === 'unknown' || account.status === 'unavailable') {
          const authorization = account.status === 'unknown' ? account.pendingAuthorization : undefined;
          if (authorization?.expiresAt && authorization.interval && authorization.interval > 0) {
            const delay = Math.min(authorization.interval * 1000, authorization.expiresAt - Date.now());
            if (delay > 0) timer = window.setTimeout(refresh, delay);
          }
          return;
        }
        if (account.status === 'authenticated') {
          let next: AccountSnapshot | null = null;
          try { next = (await actions.getAccountState?.()) ?? null; } catch { next = null; }
          if (next && !disposed && id === generation.current) {
            if (next.pendingLogin?.operationId !== pending.operationId) operation.current = false;
            const adopted = next.pendingLogin?.operationId === pending.operationId
              ? { ...next, pendingLogin: pending } : next;
            setSnapshot(previous => previous.pendingLogin === pending ? adopted : previous);
          }
          return;
        }
        operation.current = false;
        setSnapshot(previous => previous.pendingLogin !== pending ? previous : {
          account: previous.account, device: previous.device,
          endedLogins: withEnding(previous),
        });
        return;
      }
      setSnapshot(previous => previous.pendingLogin !== pending ? previous : {
        account, device: previous.device,
        ...(['unknown', 'unavailable'].includes(account.status) ? { pendingLogin: pending } : {}),
        endedLogins: withEnding(previous),
      });
      const authorization = account.status === 'unknown' ? account.pendingAuthorization : undefined;
      if (authorization?.expiresAt && authorization.interval && authorization.interval > 0) {
        const delay = Math.min(authorization.interval * 1000, authorization.expiresAt - Date.now());
        if (delay > 0) timer = window.setTimeout(refresh, delay);
      }
    };
    void refresh();
    return () => { disposed = true; window.clearTimeout(timer); };
  }, [actions, shared !== null, idle, snapshot.pendingLogin]);

  const refresh = useCallback((): Promise<void> => {
    if (source.current !== actions || !loaded.current || operation.current || !actions.getAccountState) {
      return Promise.resolve();
    }
    if (refreshing.current) return refreshing.current;
    const id = generation.current;
    const task = actions.getAccountState().then(value => {
      if (id !== generation.current || operation.current) return;
      setSnapshot(value);
      if (!statusRefusal(value)) {
        setLogoutState(previous => previous?.nextAction === 'inspect' ? previous : null);
      }
    }).catch(() => {
      if (id !== generation.current || operation.current) return;
      setSnapshot(value => ({
        ...value,
        account: { status: 'unavailable', message: '账号服务不可用，请检查本机服务后刷新状态。' },
      }));
    }).finally(() => {
      if (refreshing.current === task) refreshing.current = null;
    });
    refreshing.current = task;
    return task;
  }, [actions]);

  useEffect(() => {
    if (shared !== null) return undefined;
    let active = true;
    let timer: number | undefined;
    const delays = [1_000, 2_000, 5_000, 10_000, 20_000];
    const recover = () => {
      if (!active || document.visibilityState === 'hidden') return;
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        schedule();
        return;
      }
      if (snapshot.account.status !== 'unknown' && snapshot.account.status !== 'unavailable') return;
      void refresh();
    };
    const schedule = () => {
      if (timer !== undefined) return;
      const delay = delays.shift();
      if (active && delay !== undefined) {
        timer = window.setTimeout(() => {
          timer = undefined;
          recover();
          schedule();
        }, delay);
      }
    };
    window.addEventListener('online', recover);
    window.addEventListener('focus', recover);
    document.addEventListener('visibilitychange', recover);
    window.addEventListener('offline', schedule);
    return () => {
      active = false;
      window.clearTimeout(timer);
      window.removeEventListener('online', recover);
      window.removeEventListener('focus', recover);
      document.removeEventListener('visibilitychange', recover);
      window.removeEventListener('offline', schedule);
    };
  }, [refresh, shared, snapshot.account.status]);

  async function run(kind: 'login' | 'device' | 'read', observer?: LoginObserver): Promise<Refusal | null> {
    const blocked = kind !== 'read' && (operation.current || logoutState?.status === 'unknown' || logoutState?.nextAction === 'inspect');
    if (kind === 'login' && (!actions.authenticateAccount || blocked)) {
      observer?.onOperation?.(null);
      return null;
    }
    if (blocked || (kind === 'device' && !actions.initializeDevice)) return null;
    if (kind === 'login' && !snapshot.pendingLogin) {
      const detail = actions.loginRefusal?.();
      if (detail) return { subject: '登录', detail };
    }
    let refusal: Refusal | null = null;
    const id = ++generation.current;
    if (landing && kind === 'login' && !snapshot.pendingLogin) {
      landing.current = snapshot.account.status === 'authenticated' ? null : {};
    }
    operation.current = true; setBusy(kind); setProgress(null);
    if (kind === 'login' && !actions.openAuthorization) {
      try { popup.current = window.open('about:blank', '_blank'); if (popup.current) popup.current.opener = null; } catch { /* Link fallback. */ }
    }
    try {
      if (kind === 'login') {
        const values = { account: '', token: '' };
        const account = await (observer ? actions.authenticateAccount!(values, 'login', { onOperation: observer.onOperation })
          : actions.authenticateAccount!(values, 'login'));
        observer?.onResult(account);
        if (id !== generation.current) return null;
        const detail = resultRefusal(account);
        if (detail) return { subject: '登录', detail };
        if (landing?.current && account.status === 'authenticated') landing.current.owner = account.owner;
        setSnapshot(value => ({ ...value, account }));
      } else if (kind === 'device') {
        const device = await actions.initializeDevice!();
        if (id !== generation.current) return null;
        const detail = resultRefusal(device);
        if (detail) return { subject: '初始化当前设备', detail };
        setSnapshot(value => ({ ...value, device }));
      }
      if (actions.getAccountState) {
        try {
          const value = await actions.getAccountState();
          const detail = statusRefusal(value);
          if (detail) {
            if (kind === 'read' && id === generation.current) refusal = { subject: '刷新账号状态', detail };
          } else if (id === generation.current) {
            setSnapshot(previous => kind === 'device' && value.account.status === 'authenticated'
              && value.device.status !== 'ready' && ['failed', 'unavailable', 'unknown'].includes(previous.device.status)
              ? { ...value, device: previous.device } : value);
            if (kind === 'read') setLogoutState(previous => previous?.nextAction === 'inspect' ? previous : null);
          }
        } catch {
          if (id === generation.current && kind === 'read') {
            setSnapshot(value => ({ ...value, account: {
              status: 'unavailable', message: '账号服务不可用，请检查本机服务后刷新状态。',
            } }));
          }
        }
      }
    } catch {
      if (id !== generation.current) return null;
      setSnapshot((value): AccountSnapshot => kind === 'login'
        ? { ...value, account: value.account.status === 'authenticated'
            ? value.account
            : { status: 'unknown', message: '未收到登录结果，请刷新账号状态。' } }
        : kind === 'device'
          ? { ...value, device: value.device.status === 'ready'
              ? value.device
              : { status: 'unknown', message: '设备操作结果未确认，请刷新状态。' } }
          : { ...value, account: { status: 'unavailable', message: '账号服务不可用，请检查本机服务后刷新状态。' } });
    } finally {
      if (id === generation.current) { operation.current = false; setBusy(null); closeBlank(); }
    }
    return refusal;
  }
  async function logout(): Promise<Refusal | null> {
    if (operation.current || busy !== null || !actions.logoutAccount || logoutState?.status === 'unknown' || logoutState?.nextAction === 'inspect') return null;
    const id = ++generation.current;
    if (landing) landing.current = null;
    operation.current = true; setBusy('logout'); setProgress(null); setLogoutState(null);
    try {
      const result = await actions.logoutAccount();
      if (id !== generation.current) return null;
      if (result.refusal) return { subject: '退出本机登录', detail: result.refusal };
      setLogoutState(result);
      if (result.status === 'logged-out' || result.status === 'failed') {
        setSnapshot(unknown);
        if (result.snapshot) {
          setSnapshot(result.snapshot);
        } else {
          let next: AccountSnapshot | null = null;
          try { next = (await actions.getAccountState?.()) ?? null; } catch { next = null; }
          if (id === generation.current) setSnapshot(next ?? unknown);
        }
      } else if (result.status === 'unknown') setSnapshot(unknown);
    } catch {
      if (id === generation.current) {
        setSnapshot(unknown);
        setLogoutState({ status: 'unknown', message: '退出结果未知，请刷新账号状态确认；不会自动重复退出。' });
      }
    } finally {
      if (id === generation.current) { operation.current = false; setBusy(null); }
    }
    return null;
  }
  async function cancel(): Promise<{ confirmed: boolean; refusal: Refusal | null }> {
    const upfront = actions.cancelRefusal?.();
    if (upfront) return { confirmed: false, refusal: { subject: '取消授权', detail: upfront } };
    const id = ++generation.current;
    if (landing) landing.current = null;
    const previous = snapshot;
    cancelledSnapshot.current = null;
    setProgress(null); closeBlank(); setBusy('read');
    operation.current = true;
    let confirmed = false;
    let refusal: Refusal | null = null;
    try {
      if (!actions.cancelAccount) throw new Error('CANCEL_UNAVAILABLE');
      const result = snapshot.pendingLogin
        ? await actions.cancelAccount(snapshot.pendingLogin.operationId)
        : await actions.cancelAccount();
      if (result.refusal) refusal = { subject: '取消授权', detail: result.refusal };
      let next: AccountSnapshot | undefined;
      try { next = await actions.getAccountState?.(); }
      catch { /* The cancellation remains unconfirmed. */ }
      if (id !== generation.current) return { confirmed: false, refusal: null };
      // A resolved promise is not cancellation confirmation: the native
      // acknowledgement and the refreshed authoritative state must both agree
      // before the operation gate is released for another login.
      if (result.ok === true && result.cancelled === true && next) {
        cancelledSnapshot.current = next;
        setSnapshot(next);
        confirmed = true;
      } else {
        setSnapshot(previous);
      }
    } catch { if (id === generation.current) setSnapshot(previous); }
    finally { if (id === generation.current) { operation.current = !confirmed; setBusy(null); } }
    return { confirmed, refusal };
  }
  async function retry(): Promise<Refusal | null> {
    if (logoutState?.nextAction === 'inspect') return null;
    if (snapshot.account.status !== 'authenticated' && !snapshot.pendingLogin) {
      const detail = actions.loginRefusal?.();
      if (detail) return { subject: '登录', detail };
    }
    if (operation.current) {
      const cancelled = await cancel();
      if (!cancelled.confirmed) return cancelled.refusal;
      const recovered = cancelledSnapshot.current;
      cancelledSnapshot.current = null;
      if (recovered?.account.status === 'authenticated') return null;
    }
    // Unknown/pending work is never re-sent: read status/receipt first and only
    // proceed when the server proves a terminal (unauthenticated) state.
    if (snapshot.account.status === 'unknown') {
      if (!actions.getAccountState) return run('login');
      let current: AccountSnapshot | undefined;
      try { current = await actions.getAccountState(); } catch { current = undefined; }
      if (!current) {
        setSnapshot((value): AccountSnapshot => value.account.status === 'unknown'
          ? { ...value, account: { status: 'unavailable', message: '账号服务不可用，请检查本机服务后刷新状态。' } }
          : value);
        return null;
      }
      const detail = statusRefusal(current);
      if (detail) return { subject: '登录', detail };
      setSnapshot(current);
      if (current.account.status !== 'unauthenticated') return null;
    }
    if (snapshot.account.status === 'authenticated') return null;
    return run('login');
  }
  return shared ?? { landing, snapshot: source.current === actions ? snapshot : openingSnapshot(actions),
    statusLoaded: source.current === actions && statusLoaded, busy, progress, run, refresh, cancel, retry, logout, logoutState,
    hasLogout: typeof actions.logoutAccount === 'function',
    hasLogin: typeof actions.authenticateAccount === 'function',
    hasDeviceInit: typeof actions.initializeDevice === 'function',
    canLogout: logoutState?.status !== 'unknown' && logoutState?.nextAction !== 'inspect' };
}
