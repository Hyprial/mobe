/**
 * Decision record (A7 account controls, 2026-11-07)
 *
 * - Every account action goes through the one GeneratedClient
 *   (auth.login.begin -> auth.operation.get -> terminal, cancel, relogin,
 *   logout, onboarding.status). No fetch, no path joining, no second transport.
 * - The receipt is the only truth: a terminal answer comes from the server
 *   receipt, never from the begin response or a local guess. A late poll after a
 *   cancel loses to the final receipt; the last write wins by receipt state.
 * - One operation may be in flight. A StrictMode/double mount reuses the same
 *   in-flight promise instead of beginning again; a remount only re-reads
 *   status/receipt. Unmount stops polling and never cancels the server
 *   operation implicitly.
 * - Polling has one absolute deadline computed at begin time (never accumulated)
 *   and every response is discarded when its generation is stale.
 * - unknown is never retried automatically. A manual retry reads status/receipt
 *   first; a new operation key is only minted after a proven terminal failure.
 * - Status is one observation. Pending login receipts belong to the login
 *   controller; reading status never advances authentication or replays writes.
 * - Concurrent receipt readers share one in-flight read per operation. A
 *   terminal result remains available to delayed consumers of that observation;
 *   status refresh and admitted account writes invalidate it. Unknown results
 *   are not cached, and changed selectors still fence late responses.
 * - A lost login or poll reply (#1794) requires a fresh status observation.
 *   An IPC timeout alone neither proves failure nor permits a new login.
 * - A first sign-in promotes the daemon and the host replaces the connection. The
 *   poll of the old shell then meets `BACKEND_CONNECTION_RETIRED` before its next
 *   read is sent. That retires the view (the answer is unknown, never a failed
 *   login) and tells nobody to reconnect: the connection is already replaced,
 *   and a second reconnect could restart the new page. The same code after
 *   dispatch is a lost answer, not a retired view.
 * - Session storage never holds a token. Only the public operation key lives in
 *   memory; every value shown here is a public receipt field.
 * - Login expiry (#2671, 2026-12-24): `onboarding.status` carries the optional
 *   `loginExpired`; it means this device found that the sign-in must be
 *   renewed. Its absence means "not found yet", never "the sign-in is valid".
 *   `projectAccountStatus` forwards `loginExpired: true` only when the value is
 *   strictly `true`, keeping `authenticated` status intact and leaving the
 *   projection unchanged otherwise.
 * - Unfinished renewal (#2671, 2026-12-25): an authenticated account with
 *   `loginExpired: true` and a pending or unknown login receipt also keeps
 *   `pendingLogin: { operationId }` so the renewal is cancelled, not restarted.
 * - Signed-in receipt memory (#2671, 2026-12-25): reading a login receipt never
 *   replaces `lastStatus` while it says `authenticated`; only a status read
 *   changes it, so an ended renewal still resolves the next attempt as
 *   `auth.relogin`, never `auth.login.begin`.
 */
import {
  CatalogDriftError, ClientError, DomainError, TransportError, accessRefusal, type MethodAccess, type MethodRefusal,
} from '../../../client';
import type { GeneratedClient } from '../../../client/generated';
import type { OnboardingStatusResult } from '../../../client/generated/types';
import type { AuthCancelResult } from '../../../platform/auth';
import type {
  AccountActionResult,
  AccountActions,
  AccountLogoutResult,
  AccountProgress,
  AccountSnapshot,
  DeviceActionResult,
  LoginAttemptOptions,
  LoginEnding,
} from './account-types';
import { safeAuthorizationUrl } from './authorization-url';

type AccountClient = Pick<GeneratedClient, 'auth' | 'onboarding'>;

const LOGIN_BUDGET_MS = 180_000;
const POLL_INTERVAL_MS = 2_000;
const MAX_POLL_INTERVAL_MS = 5_000;
const LOGIN_TIMEOUT = '还没收到登录结果。请点击「刷新账号状态」核对本次授权。';
const LOGIN_AGAIN = '本次授权已结束，尚未登录。请点击「登录 mobe」，在新授权页核对账号并批准。';
const TERMINAL_LOGIN = new Set(['authenticated', 'cancelled', 'denied', 'expired', 'failed']);

export interface ConnectedAccountPort {
  readonly actions: Pick<
    AccountActions,
    | 'authenticateAccount'
    | 'cancelAccount'
    | 'cancelRefusal'
    | 'loginRefusal'
    | 'getAccountState'
    | 'readLoginOperation'
    | 'logoutAccount'
    | 'subscribeAccountProgress'
  >;
  /** True while one admitted operation is still polled by this port. */
  readonly busy: () => boolean;
  /** The last operation id this port began (public selector only). */
  readonly operationId: () => string | null;
}

interface ActiveOperation {
  readonly key: string;
  readonly promise: Promise<AccountActionResult>;
}

function unavailable(message: string): AccountActionResult {
  return { status: 'unavailable', message };
}
function failed(message: string, retryable = true, loginEnding?: LoginEnding): AccountActionResult {
  return { status: 'failed', message, retryable, ...(loginEnding ? { loginEnding } : {}) };
}
function rejectedLogin(ending: 'expired' | 'denied'): AccountActionResult {
  return failed(ending === 'expired' ? '授权已过期，请重新登录。' : '授权未获允许，请重新登录。', true, ending);
}
function unknown(message: string): AccountActionResult {
  return { status: 'unknown', message };
}

function deviceProgress(verification: {
  verificationUri: string; userCode: string; expiresAt: string; intervalSeconds: number;
}): AccountProgress | null {
  const verificationUri = safeAuthorizationUrl(verification.verificationUri);
  const expiresAt = Date.parse(verification.expiresAt);
  const expiresIn = Math.ceil((expiresAt - Date.now()) / 1000);
  if (!verificationUri || !Number.isFinite(expiresIn) || expiresIn <= 0) return null;
  return {
    event: 'device', verificationUri, userCode: verification.userCode,
    expiresIn, expiresAt, interval: verification.intervalSeconds,
  };
}

function refused(access: MethodAccess | undefined, method: string): MethodRefusal | null {
  return accessRefusal(access, method);
}

/** The bounded artifact labels a domain error reported, when it carried any. */
function removedLabels(error: ClientError): readonly string[] | undefined {
  if (!(error instanceof DomainError)) return undefined;
  const data = error.data;
  if (data === null || typeof data !== 'object') return undefined;
  const removed = (data as { readonly removed?: unknown }).removed;
  if (!Array.isArray(removed) || removed.length === 0) return undefined;
  if (!removed.every((label) => typeof label === 'string' && label.length > 0)) {
    return undefined;
  }
  return removed as readonly string[];
}

function loginToReconcile(status: OnboardingStatusResult) {
  return status.operations.find(item => item.kind === 'login' && item.state === 'pending')
    ?? status.operations.find(item => item.kind === 'login' && item.state === 'unknown');
}

function device(status: OnboardingStatusResult): DeviceActionResult {
  if (status.authenticated && status.deviceReady && status.initialized && status.phase === 'serving') return { status: 'ready' };
  if (status.operations.some(item => ['device', 'initialize'].includes(item.kind) && ['pending', 'accepted', 'promoting', 'unknown'].includes(item.state))) {
    return { status: 'unknown', message: '初始化结果尚未确认，请刷新状态。' };
  }
  if (status.authenticated && status.deviceReady) {
    return { status: 'not-ready', message: '设备已登录，但初始化状态尚未完成。' };
  }
  return { status: 'not-ready' };
}

/**
 * Project one status receipt. Pending work is reported as unknown, never as a
 * success: only the server receipt can say an operation finished.
 */
export function projectAccountStatus(status: OnboardingStatusResult): AccountSnapshot {
  const endedLogins = status.operations.flatMap(({ kind, operationId, state }) =>
    kind === 'login' && (state === 'failed' || state === 'expired' || state === 'denied' || state === 'cancelled')
      ? [{ operationId, ending: state }] : []);
  const base = { device: device(status), ...(endedLogins.length ? { endedLogins } : {}) };
  if (status.authenticated) {
    const username = (status as { readonly username?: string | null }).username;
    const unresolved = status.loginExpired === true ? loginToReconcile(status) : undefined;
    return {
      ...base,
      ...(unresolved ? { pendingLogin: { operationId: unresolved.operationId } } : {}),
      account: {
        status: 'authenticated',
        ...(status.owner ? { owner: status.owner } : {}),
        ...(username ? { username } : {}),
        ...(status.loginExpired === true ? { loginExpired: true } : {}),
      },
    };
  }
  // A non-owner home may still hold an unresolved login receipt.  Neither a
  // pending nor an ``unknown`` receipt is a signed-out home: both keep the
  // operation id so the caller can reconcile instead of starting a second login.
  const unresolved = loginToReconcile(status);
  if (unresolved) {
    return {
      ...base,
      pendingLogin: { operationId: unresolved.operationId },
      account: {
        status: 'unknown',
        message:
          unresolved.state === 'pending'
            ? '正在核对授权状态。'
            : '未收到登录结果，请刷新账号状态。',
      },
    };
  }
  const ended = [...status.operations].reverse().find(operation => operation.kind === 'login');
  const ending = ended?.state;
  if (ending === 'failed' || ending === 'expired' || ending === 'denied') {
    return { ...base, account: ending === 'failed' ? failed(LOGIN_AGAIN, false) : rejectedLogin(ending) };
  }
  return { ...base, account: { status: 'unauthenticated' } };
}

function newOperationKey(): string {
  const crypto_ = globalThis.crypto;
  if (crypto_ && typeof crypto_.randomUUID === 'function') return crypto_.randomUUID();
  return `opkey-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
}

function sleep(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('aborted', 'AbortError'));
      return;
    }
    const timer = setTimeout(() => {
      signal?.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    function onAbort(): void {
      clearTimeout(timer);
      reject(new DOMException('aborted', 'AbortError'));
    }
    signal?.addEventListener('abort', onAbort, { once: true });
  });
}

function ipcTimeout(error: unknown): boolean {
  return error instanceof ClientError && error.code === 'IPC_TIMEOUT';
}

function transitionUnavailable(error: unknown): boolean {
  if (!(error instanceof ClientError) || error.dispatch !== 'not-dispatched') return false;
  if (error.diagnostics.status === 429 && error.code === 'HTTP_BUSY') return true;
  return error.diagnostics.status === 503
    && ['DAEMON_UNAVAILABLE', 'DAEMON_RESTORING', 'HTTP_NOT_READY'].includes(error.code);
}

async function observeTransition<T>(
  read: () => Promise<T>,
  current: () => boolean,
  deadline = Number.POSITIVE_INFINITY,
  signal?: AbortSignal,
): Promise<T> {
  for (let delay = 250; ; delay *= 2) {
    try {
      return await read();
    } catch (error) {
      if (!transitionUnavailable(error) || delay > POLL_INTERVAL_MS || !current() || Date.now() + delay >= deadline) throw error;
      await sleep(delay, signal);
      if (!current() || signal?.aborted || Date.now() >= deadline) throw error;
    }
  }
}

export function createConnectedAccountPort(
  client: AccountClient,
  access?: MethodAccess,
  onReconnect?: () => void,
): ConnectedAccountPort {
  const inFlight: { current: ActiveOperation | null } = { current: null };
  const receiptReads = new Map<string, Promise<AccountActionResult>>();
  let reconciledLogin: { operationId: string; account: AccountActionResult } | null = null;
  let lastOperationId: string | null = null;
  let cancelAwaitingStatus: string | null = null;
  // The last receipt projection, used only to choose login vs same-owner
  // relogin. It is never a credential and never survives a reload.
  let lastStatus: AccountSnapshot | null = null;
  let lastSeenLogin: string | undefined;
  let awaitingBeginStatus: 'unknown' | 'unavailable' | null = null;
  let loginConflict: { operationId: string; message: string } | null = null;
  // The one login receipt this port has not reconciled yet.  It is public data
  // (an operation id) and it is what stops a retry from opening a second login.
  let unreconciledLoginId: string | null = null;
  const listeners = new Set<(progress: AccountProgress) => void>();

  const notify = (progress: AccountProgress): void => {
    for (const listener of [...listeners]) {
      try {
        listener(progress);
      } catch {
        // A listener failure never changes the operation outcome.
      }
    }
  };

  let viewRetired = false;
  let loginStatusDue = false;
  const reconnecting = () => unknown('登录期间连接已变化，正在重新连接本机服务。如未恢复，请重新打开 mobe。');
  function retiredAfterLogin(error: unknown): boolean {
    if (viewRetired) return true;
    if ((!loginStatusDue && !unreconciledLoginId) || !(error instanceof ClientError) || error.dispatch !== 'not-dispatched') return false;
    if (error.code === 'BACKEND_CONNECTION_RETIRED') {
      viewRetired = true;
      return true;
    }
    const changedCatalog = error instanceof CatalogDriftError && error.diagnostics.status === 409;
    const replacedSession = (error.code === 'SESSION_REQUIRED' && error.diagnostics.status === 401)
      || (error.code === 'GUI_SESSION_CHANGED' && error.diagnostics.status === 409);
    if (!changedCatalog && !replacedSession) return false;
    viewRetired = true;
    onReconnect?.();
    return true;
  }
  const reconnectingStatus = (): AccountSnapshot => ({
    account: reconnecting(),
    device: { status: 'unknown', message: '设备状态尚未确认。' },
  });
  let statusRead = 0;
  function loginFailure(operationId: string, error?: { code: string; message: string } | null): AccountActionResult {
    if (error?.code === 'IDENTITY_CONFLICT') {
      loginConflict = { operationId, message: error.message };
      return failed(error.message, false);
    }
    return failed(error?.message ?? LOGIN_AGAIN);
  }

  async function readStatus(): Promise<AccountSnapshot> {
    if (viewRetired) return reconnectingStatus();
    const observation = ++statusRead;
    const whileLoggingIn = inFlight.current !== null;
    const superseded = (): AccountSnapshot => ({
      account: unknown('登录状态已变化，请刷新账号状态。'),
      device: { status: 'unknown', message: '设备状态尚未确认。' },
    });
    reconciledLogin = null;
    const refusal = refused(access, 'onboarding.status');
    if (refusal) {
      const unavailableSnapshot: AccountSnapshot = {
        account: { status: 'unavailable', refusal },
        device: { status: 'unavailable', refusal },
      };
      return unavailableSnapshot;
    }
    try {
      const receipt = await observeTransition(() => client.onboarding.status({}), () => !viewRetired && observation === statusRead);
      if (viewRetired) return reconnectingStatus();
      if (observation !== statusRead) return superseded();
      const projected = projectAccountStatus(receipt);
      if (cancelAwaitingStatus !== null && cancelAwaitingStatus === lastOperationId
        && projected.endedLogins?.some(row => row.operationId === cancelAwaitingStatus && row.ending === 'cancelled')) {
        inFlight.current = null;
        cancelAwaitingStatus = null;
      } else if (whileLoggingIn) return projected;
      reconciledLogin = null;
      unreconciledLoginId = loginToReconcile(receipt)?.operationId ?? null;
      loginStatusDue = false;
      const latest = [...receipt.operations].reverse().find((operation) => operation.kind === 'login');
      const failedBeforeVerification = awaitingBeginStatus && latest?.state === 'failed'
        && latest.operationId !== lastSeenLogin && projected.account.status === 'failed' && !unreconciledLoginId;
      const prior = lastStatus?.account;
      let failedStart = false;
      if (failedBeforeVerification && awaitingBeginStatus === 'unavailable'
        && (prior?.status === 'unauthenticated' || (prior?.status === 'failed' && prior.loginEnding === 'start-failed'))) {
        const seen = new Set(lastStatus?.endedLogins?.map(row => row.operationId));
        const fresh = projected.endedLogins?.filter(row => !seen.has(row.operationId));
        failedStart = fresh?.length === 1 && fresh[0].operationId === latest.operationId;
      }
      if (latest?.state !== 'failed' || latest.operationId !== loginConflict?.operationId
        || projected.account.status !== 'failed') loginConflict = null;
      const snapshot = loginConflict
        ? { ...projected, account: failed(loginConflict.message, false) }
        : failedBeforeVerification
          ? { ...projected, account: failed('未能获取授权页，请检查网络或登录服务后重试。', true, failedStart ? 'start-failed' : undefined) }
          : projected;
      lastSeenLogin = latest?.operationId;
      awaitingBeginStatus = null;
      lastStatus = snapshot;
      return snapshot;
    } catch (error) {
      if (observation !== statusRead) return superseded();
      reconciledLogin = null;
      if (retiredAfterLogin(error)) return reconnectingStatus();
      const message = error instanceof TransportError && error.kind === 'network'
        ? '无法连接本机服务，请重新打开 mobe。'
        : error instanceof ClientError && ['SESSION_REQUIRED', 'SESSION_EXPIRED', 'UNAUTHORIZED'].includes(error.code)
          ? '界面会话已失效，请重新打开 mobe。'
          : '暂时无法读取账号信息，请刷新重试。';
      return {
        account: ipcTimeout(error) && (awaitingBeginStatus || unreconciledLoginId) ? unknown(LOGIN_TIMEOUT) : unavailable(message),
        device: { status: 'unknown', message: '设备状态尚未确认。' },
      };
    }
  }

  function readLoginOperation(operationId: string): Promise<AccountActionResult> {
    if (inFlight.current && lastOperationId === operationId) return inFlight.current.promise;
    if (viewRetired) return Promise.resolve(reconnecting());
    const refusal = refused(access, 'auth.operation.get');
    if (refusal) return Promise.resolve({ status: 'unavailable', refusal });
    if (reconciledLogin?.operationId === operationId) return Promise.resolve(reconciledLogin.account);
    const existing = receiptReads.get(operationId);
    if (existing) return existing;
    const pending = readLoginReceipt(operationId).finally(() => {
      if (receiptReads.get(operationId) === pending) receiptReads.delete(operationId);
    });
    receiptReads.set(operationId, pending);
    return pending;
  }

  async function readLoginReceipt(operationId: string): Promise<AccountActionResult> {
    if (operationId !== unreconciledLoginId) return unknown('登录操作已变化，请刷新账号状态。');
    try {
      const { operation } = await observeTransition(
        () => client.auth.operation.get({ operationId }), () => !viewRetired && operationId === unreconciledLoginId,
      );
      if (viewRetired) return reconnecting();
      if (operationId !== unreconciledLoginId) return unknown('登录操作已变化，请刷新账号状态。');
      if (operation.kind !== 'login' || operation.operationId !== operationId) return unknown('授权回执不匹配，请刷新账号状态。');
      let account: AccountActionResult;
      if (operation.state === 'authenticated') {
        const completion = operation.completion;
        if (completion?.stage === 'stopped') {
          account = failed(completion.failure?.message ?? '授权后服务未就绪，请检查状态后重试。', true, 'stopped');
        } else if (completion && completion.stage !== 'serving') {
          return unknown('授权已完成，正在等待本机服务就绪。');
        } else {
          account = { status: 'authenticated', ...(operation.owner ? { owner: operation.owner } : {}) };
        }
      } else if (operation.state === 'failed') {
        account = loginFailure(operationId, operation.error);
      } else if (operation.state === 'expired' || operation.state === 'denied') {
        account = rejectedLogin(operation.state);
      } else if (operation.state === 'cancelled') {
        account = { status: 'unauthenticated' };
      } else if (operation.state === 'pending') {
        if (!operation.verification) {
          return { status: 'unknown', pendingAuthorization: null, message: '尚未取得授权页，请刷新账号状态。' };
        }
        const pendingAuthorization = deviceProgress(operation.verification);
        return {
          status: 'unknown', pendingAuthorization,
          message: pendingAuthorization
            ? '正在等待授权完成，请在授权页继续。'
            : '请刷新账号状态。如果仍未显示授权链接，请取消授权后重新登录。',
        };
      } else if (operation.state === 'unknown'
        && operation.completion?.stage === 'stopped'
        && operation.completion.failure) {
        account = failed(operation.completion.failure.message, true, 'stopped');
      } else {
        return unknown('未收到登录结果，请刷新账号状态。');
      }
      unreconciledLoginId = null;
      reconciledLogin = { operationId, account };
      if (lastStatus && lastStatus.account.status !== 'authenticated') {
        lastStatus = { account, device: lastStatus.device };
      }
      return account;
    } catch (error) {
      if (retiredAfterLogin(error)) return reconnecting();
      return unknown(ipcTimeout(error) ? LOGIN_TIMEOUT : '无法读取授权回执，请刷新账号状态。');
    }
  }

  async function pollLogin(
    operationId: string,
    operationKey: string,
    budgetDeadlineAt: number,
    signal?: AbortSignal,
  ): Promise<AccountActionResult> {
    // The public verification window is the absolute upper bound: polling never
    // outlives the code the user was shown, and the interval is the one the
    // server published (never a local constant, never faster after a slow-down).
    let deadlineAt = budgetDeadlineAt;
    let interval = POLL_INTERVAL_MS;
    const current = () => inFlight.current?.key === operationKey;
    while (true) {
      if (viewRetired) return reconnecting();
      if (!current()) return failed('授权已取消。', false);
      const remaining = deadlineAt - Date.now();
      if (remaining <= 0) {
        return unknown(`授权操作 ${operationId} 未在期限内确认；不会自动重发。`);
      }
      let receipt;
      try {
        receipt = await observeTransition(
          () => client.auth.operation.get({ operationId }, { signal, budgetMs: Math.max(1_000, deadlineAt - Date.now()) }),
          () => !viewRetired && current(), deadlineAt, signal,
        );
      } catch (error) {
        if (error instanceof DOMException && error.name === 'AbortError') throw error;
        if (!current()) return failed('授权已取消。', false);
        if (retiredAfterLogin(error)) return reconnecting();
        if (ipcTimeout(error) || transitionUnavailable(error)) {
          if (operationId === lastOperationId) unreconciledLoginId = operationId;
          return unknown(ipcTimeout(error) ? LOGIN_TIMEOUT : '正在重新连接本机服务，请刷新账号状态核对原授权。');
        }
        const lost = error instanceof ClientError && error.dispatch === 'unknown';
        return lost
          ? unknown(`授权操作 ${operationId} 的最新回执未知；不会自动重发。`)
          : failed('无法读取授权回执，请手动重试。');
      }
      if (viewRetired) return reconnecting();
      if (!current()) return failed('授权已取消。', false);
      const operation = receipt.operation;
      if (operation.kind === 'logout') {
        return failed('服务端返回了不匹配的回执类型。', false);
      }
      if (operation.operationId !== operationId) {
        unreconciledLoginId = operationId;
        return unknown('授权回执不匹配，请刷新账号状态。');
      }
      if (operation.verification) {
        const expiresAt = Date.parse(operation.verification.expiresAt);
        if (Number.isFinite(expiresAt)) {
          // Absolute bound from the receipt, not an accumulated interval.
          deadlineAt = Math.min(deadlineAt, expiresAt);
        }
        const published = operation.verification.intervalSeconds;
        if (Number.isFinite(published) && published > 0) {
          // The server owns the schedule: a slow-down is honoured and a shorter
          // local interval can never make the worker poll the issuer earlier.
          interval = published * 1_000;
        }
        const progress = deviceProgress(operation.verification);
        if (progress && operation.state === 'pending') notify(progress);
      }
      if (operation.state === 'authenticated') {
        const stage = operation.completion?.stage;
        if (!operation.completion || stage === 'serving') {
          notify({ event: 'authenticated', ...(operation.owner ? { owner: operation.owner } : {}) });
          return { status: 'authenticated', ...(operation.owner ? { owner: operation.owner } : {}) };
        }
        if (stage === 'stopped') {
          return failed(operation.completion.failure?.message ?? '授权后服务未就绪，请检查状态后重试。', true, 'stopped');
        }
      } else if (TERMINAL_LOGIN.has(operation.state)) {
        if (operation.state === 'cancelled') {
          return failed('授权已取消。', false, 'cancelled');
        }
        if (operation.state === 'failed') {
          return loginFailure(operationId, operation.error);
        }
        if (operation.state === 'expired' || operation.state === 'denied') {
          return rejectedLogin(operation.state);
        }
        return failed(`授权未完成（${operation.state}）。`, true);
      } else if (operation.state !== 'pending') {
        if (operation.completion?.stage === 'stopped' && operation.completion.failure) {
          return failed(operation.completion.failure.message, true, 'stopped');
        }
        return unknown(`授权操作 ${operation.operationId} 的回执状态未知；不会自动重发。`);
      }
      interval = Math.min(MAX_POLL_INTERVAL_MS, Math.max(POLL_INTERVAL_MS, interval));
      const wait = Math.min(interval, Math.max(0, deadlineAt - Date.now()));
      if (wait <= 0) {
        return unknown(`授权操作 ${operationId} 未在期限内确认；不会自动重发。`);
      }
      await sleep(wait, signal);
    }
  }

  function loginRefusal(): MethodRefusal | null {
    const method = lastStatus?.account.status === 'authenticated' ? 'auth.relogin' : 'auth.login.begin';
    return refused(access, method) ?? refused(access, 'auth.operation.get');
  }

  function cancelRefusal(): MethodRefusal | null {
    return refused(access, 'auth.operation.cancel');
  }

  async function beginLogin(operationKey: string, { signal, onOperation }: LoginAttemptOptions): Promise<AccountActionResult> {
    // An already-authenticated home uses the same-owner relogin alias; a fresh
    // home begins an ordinary login. Both are GeneratedClient calls.
    const relogin = lastStatus?.account.status === 'authenticated';
    const refusal = loginRefusal();
    if (refusal) return { status: 'unavailable', refusal };
    const deadlineAt = Date.now() + LOGIN_BUDGET_MS;
    let operationId: string | null = null;
    try {
      const begin = relogin
        ? await client.auth.relogin({ operationKey, until: 'serving' }, { signal, budgetMs: LOGIN_BUDGET_MS })
        : await client.auth.login.begin(
            { intent: 'login', operationKey, until: 'serving' },
            { signal, budgetMs: LOGIN_BUDGET_MS },
          );
      operationId = begin.operationId;
      lastOperationId = operationId;
      loginStatusDue = true;
      onOperation?.(operationId);
      if (begin.verification) {
        const progress = deviceProgress(begin.verification);
        if (progress && begin.state === 'pending') notify(progress);
      }
      // Even a terminal begin projection must be confirmed by its receipt.
      const expiresAt = begin.verification ? Date.parse(begin.verification.expiresAt) : NaN;
      return await pollLogin(begin.operationId, operationKey, Number.isFinite(expiresAt) ? Math.min(deadlineAt, expiresAt) : deadlineAt, signal);
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') throw error;
      if (error instanceof ClientError) {
        if (!operationId && ipcTimeout(error) && error.dispatch === 'unknown') {
          awaitingBeginStatus = 'unknown';
          loginStatusDue = true;
          return unknown(LOGIN_TIMEOUT);
        }
        if (!operationId && error.code === 'IDENTITY_SOURCE_UNAVAILABLE') {
          awaitingBeginStatus = error.dispatch === 'dispatched' ? 'unavailable' : 'unknown';
          return unknown('尚未确认登录结果，请刷新账号状态。');
        }
        if (error.dispatch === 'unknown' || error.code === 'SUBMIT_OUTCOME_UNKNOWN') {
          return unknown(
            operationId
              ? `授权操作 ${operationId} 的提交结果未知；不会自动重发。`
              : '授权提交结果未知；不会自动重发。',
          );
        }
        return failed(error.message || '无法开始授权。', true);
      }
      return failed('无法开始授权。', true);
    }
  }

  function authenticateAccount(
    _values: { readonly account: string; readonly token: string },
    mode: 'login' | 'register',
    options: LoginAttemptOptions = {},
  ): Promise<AccountActionResult> {
    if (viewRetired) return Promise.resolve(reconnecting());
    if (mode === 'register') {
      return Promise.resolve(
        unavailable('本机不提供注册；请使用官方授权页登录。'),
      );
    }
    // Double mount / route switch: reuse the one in-flight operation instead of
    // beginning a second one. The hook's own guard already refuses a second
    // user-initiated begin while busy.
    if (inFlight.current || awaitingBeginStatus || unreconciledLoginId !== null) options.onOperation?.(null);
    if (inFlight.current) return inFlight.current.promise;
    // An unresolved receipt must be read, not replaced: a new key here would
    // start a second login behind the user's back.
    if (awaitingBeginStatus) return Promise.resolve(unknown('尚未确认登录结果，请刷新账号状态。'));
    if (unreconciledLoginId !== null) {
      return Promise.resolve(unknown(loginStatusDue
        ? LOGIN_TIMEOUT
        : `授权操作 ${unreconciledLoginId} 的结果仍需核对；请先刷新账号状态，不会自动重发。`));
    }
    const key = newOperationKey();
    lastOperationId = null;
    cancelAwaitingStatus = null;
    loginConflict = null;
    statusRead += 1;
    reconciledLogin = null;
    const promise = (async () => {
      try {
        return await beginLogin(key, options);
      } finally {
        if (inFlight.current?.key === key) inFlight.current = null;
      }
    })();
    inFlight.current = { key, promise };
    return promise;
  }

  async function receiptCancelled(operationId: string): Promise<boolean | null> {
    try {
      const receipt = await client.auth.operation.get({ operationId });
      const operation = receipt.operation;
      if (operation.kind !== 'login' || operation.operationId !== operationId) return false;
      if (operation.state === 'cancelled' && lastOperationId === operationId) inFlight.current = null;
      return operation.state !== 'authenticated' && operation.state !== 'pending';
    } catch {
      return null;
    }
  }

  async function cancelAccount(restoredId?: string): Promise<AuthCancelResult> {
    if (viewRetired) return { ok: false, cancelled: false };
    if (restoredId !== undefined && restoredId !== unreconciledLoginId) return { ok: false, cancelled: false };
    const operationId = restoredId ?? lastOperationId;
    const refusal = cancelRefusal();
    if (refusal) return { ok: false, cancelled: false, refusal };
    if (!operationId) return { ok: true, cancelled: false };
    reconciledLogin = null;
    unreconciledLoginId = null;
    try {
      const result = await client.auth.operation.cancel({ operationId });
      // The receipt decides: a late poll that already authenticated wins.
      const cancelled = await receiptCancelled(operationId);
      if (lastOperationId === operationId) {
        cancelAwaitingStatus = result.ok && result.cancelled && cancelled === null ? operationId : null;
      }
      return { ok: result.ok, cancelled: cancelled ?? result.cancelled };
    } catch {
      return { ok: false, cancelled: false };
    }
  }

  async function logoutAccount(): Promise<AccountLogoutResult> {
    if (viewRetired) return { status: 'unknown', message: '请等待界面重新连接。' };
    const refusal = refused(access, 'auth.logout');
    if (refusal) return { status: 'unknown', refusal };
    reconciledLogin = null;
    unreconciledLoginId = null;
    loginConflict = null;
    let operationId: string;
    try {
      const accepted = await client.auth.logout({ confirm: true, operationKey: newOperationKey() });
      operationId = accepted.operationId;
      if (accepted.state === 'failed') {
        return { status: 'failed', message: '退出未完成，请重新打开 mobe。', removed: accepted.removed, nextAction: accepted.nextAction };
      }
      if (accepted.state === 'unknown') {
        return { status: 'unknown', message: '退出结果未知，请刷新账号状态。', removed: accepted.removed, nextAction: accepted.nextAction };
      }
      if (accepted.loggedOut) {
        return { status: 'logged-out', message: '本机登录已确认退出。', removed: accepted.removed, nextAction: accepted.nextAction };
      }
    } catch (error) {
      const lost = error instanceof ClientError && error.dispatch === 'unknown';
      if (lost) {
        return { status: 'unknown', message: '退出请求结果未知；请刷新账号状态后再重试。' };
      }
      if (error instanceof ClientError) {
        const removed = removedLabels(error);
        return {
          status: 'failed',
          message:
            removed === undefined
              ? `退出请求未被接受（${error.code}）。`
              : `部分登录信息已移除（${error.code}），请重新打开 mobe。`,
          code: error.code,
          ...(removed === undefined ? {} : { removed, nextAction: 'inspect' as const }),
        };
      }
      return { status: 'failed', message: '退出请求未被接受。' };
    }
    // accepted != completed: poll the receipt, never navigate optimistically.
    const deadlineAt = Date.now() + LOGIN_BUDGET_MS;
    while (Date.now() < deadlineAt) {
      try {
        const receipt = await client.auth.operation.get({ operationId });
        const operation = receipt.operation;
        if (operation.kind === 'logout') {
          if (operation.state === 'completed') {
            // ``failure`` is a strict, secret-free server reason; when it is
            // null the exit was clean. Never invert that polarity.
            return {
              status: 'logged-out',
              removed: operation.removed,
              nextAction: 'login',
              message: operation.failure
                ? `本机登录已退出；服务端报告异常：${operation.failure.reason}，请刷新状态。`
                : '本机登录已确认退出。',
            };
          }
          if (operation.state === 'failed') {
            return { status: 'failed', message: '退出未完成，请重新打开 mobe。',
              removed: operation.removed, nextAction: 'inspect',
              ...(operation.failure ? { code: operation.failure.reason } : {}) };
          }
          if (operation.state === 'unknown') {
            return { status: 'unknown', message: '退出结果未知；请刷新账号状态。', removed: operation.removed, nextAction: 'inspect' };
          }
        }
      } catch {
        return { status: 'unknown', message: '退出结果未知；请刷新账号状态。' };
      }
      await sleep(POLL_INTERVAL_MS);
    }
    return { status: 'unknown', message: '退出操作已受理，但未在期限内确认完成。' };
  }

  const actions = Object.freeze({
    getAccountState: readStatus,
    readLoginOperation,
    authenticateAccount,
    cancelAccount,
    cancelRefusal,
    loginRefusal,
    logoutAccount,
    subscribeAccountProgress(listener: (progress: AccountProgress) => void): () => void {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
  });

  return Object.freeze({
    actions,
    busy: () => inFlight.current !== null,
    operationId: () => lastOperationId,
  });
}
