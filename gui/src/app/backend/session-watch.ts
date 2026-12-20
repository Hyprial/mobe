/**
 * Same-window lifecycle: watch the host control channel for generation changes.
 * When the connection keeps a daemon.subscribe stream, the watcher does not
 * poll: each stream end, page return and session expiry costs one coalesced
 * session/status read. A current session reopens the stream with its backoff,
 * a stale one starts recovery, and a failed read counts as a disconnect.
 * Without a stream the 1-second status poll remains (#1542).
 * A catalog hint schedules a handshake on a 0 ms timer, after the triggering
 * request delivers its receipt and can signal an explicit rotation.
 * Recovery retires adapters and clears protected UI before a new handshake,
 * retrying every second. No business operation is replayed; expiry requires a
 * new launch. Recovery has one 30-second deadline, including rotation waits
 * and handshakes. A successful handshake clears it; failures never extend it.
 */
import {
  BrowserBootstrapError, connectBrowserBackend, requestSessionStatus,
  type BrowserBackendBootstrap, type BrowserSession, type BrowserSessionOptions,
} from './browser-session';
import { superviseStream } from './connection';
import type { BackendTransition } from './types';

const MAX_TIMER_MS = 2_147_483_647;

function samePrincipal(before: BrowserSession, after: BrowserSession): boolean {
  return before.driver === 'daemon' && after.driver === 'daemon'
    && before.phase === 'ready' && after.phase === 'ready' && before.view === after.view
    && before.principal.owner === after.principal.owner && before.principal.actor === after.principal.actor
    && before.principal.node === after.principal.node;
}

function rejected(error: unknown): boolean {
  return error instanceof BrowserBootstrapError && (error.status === 401 || error.status === 403);
}

export function watchBrowserSession(
  initial: BrowserBackendBootstrap,
  callbacks: {
    readonly changing: (reason: BackendTransition) => void;
    readonly connected: (next: BrowserBackendBootstrap, restoreNavigation: boolean) => void;
    readonly failed: (error: unknown) => void;
  },
  options: BrowserSessionOptions = {},
): () => void {
  let current = initial;
  let stopped = false;
  let running = false;
  let recovery: 'catalog' | 'session' | 'rotation' | undefined;
  let catalogChangePending = false;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let recoveryTimer: ReturnType<typeof setTimeout> | undefined;
  let expiryTimer: ReturnType<typeof setTimeout> | undefined;
  let statusRead: Promise<boolean> | undefined;
  let unsupervise: (() => void) | undefined;
  let unsubscribe = () => {};
  const streaming = () => unsupervise !== undefined;
  const schedule = (delay: number) => {
    clearTimeout(timer);
    timer = setTimeout(() => { void tick(); }, delay);
  };
  const stop = () => {
    stopped = true;
    clearTimeout(timer);
    clearTimeout(recoveryTimer);
    clearTimeout(expiryTimer);
    unsubscribe();
    unsupervise?.();
    current.connection.retire();
  };
  const fail = (error: unknown) => {
    if (stopped) return;
    stop();
    callbacks.failed(error);
  };
  const change = (mode: 'catalog' | 'session' | 'rotation', reason: BackendTransition = 'reconnect') => {
    if (recovery) {
      if (mode === 'rotation' && recovery !== 'rotation') {
        recovery = mode;
        callbacks.changing(reason);
      }
      return;
    }
    recovery = mode;
    catalogChangePending = false;
    recoveryTimer = setTimeout(() => fail(new BrowserBootstrapError(
      'SESSION_RECOVERY_TIMEOUT', 'the local service did not recover within 30 seconds',
    )), 30_000);
    current.connection.retire();
    callbacks.changing(reason);
    if (!running) schedule(mode === 'rotation' ? 1000 : 0);
  };
  const transition = (reason: BackendTransition, awaitRotation: boolean) => {
    if (stopped) return;
    if (!awaitRotation) {
      if (!recovery) {
        catalogChangePending = true;
        if (!running) schedule(0);
      }
      return;
    }
    change('rotation', reason);
  };
  const readStatus = async (): Promise<boolean> => {
    const response = await requestSessionStatus(current.session, options);
    if (!response.ok) throw new BrowserBootstrapError('SESSION_UNAVAILABLE', 'the view session is unavailable', response.status);
    const body = await response.json() as { ok?: boolean; current?: boolean };
    if (body.ok !== true || typeof body.current !== 'boolean') throw new BrowserBootstrapError('SESSION_INVALID_RESPONSE', 'the host session response is invalid');
    return body.current;
  };
  const check = (): Promise<boolean> => {
    if (stopped || recovery || catalogChangePending) return Promise.resolve(false);
    statusRead ??= (async () => {
      const session = current;
      const settled = () => stopped || current !== session || recovery !== undefined;
      try {
        const live = await readStatus();
        if (settled()) return false;
        if (!live) change('session');
        return live;
      } catch (error) {
        if (settled()) return false;
        if (!rejected(error)) return true;
        change('session');
        fail(error);
        return false;
      } finally {
        statusRead = undefined;
      }
    })();
    return statusRead;
  };
  const attach = () => {
    unsubscribe = current.subscribeTransition(transition);
    unsupervise = superviseStream(current.connection, check);
    clearTimeout(expiryTimer);
    expiryTimer = streaming()
      ? setTimeout(() => { void check(); }, Math.min(MAX_TIMER_MS, Math.max(0, current.session.expiresAt - Date.now())))
      : undefined;
  };
  const waitingForRotation = () => recovery === 'rotation';
  const tick = async () => {
    running = true;
    try {
      if (catalogChangePending) change('catalog');
      if (!recovery || waitingForRotation()) {
        const live = await readStatus();
        if (stopped) return;
        if (!live) {
          if (waitingForRotation()) recovery = 'session';
          else change('session');
        }
      }
      if (recovery && !waitingForRotation()) {
        const next = await connectBrowserBackend(options);
        if (stopped || waitingForRotation()) { next.connection.retire(); return; }
        const restoreNavigation = recovery === 'catalog' && samePrincipal(current.session, next.session);
        clearTimeout(recoveryTimer);
        recoveryTimer = undefined;
        unsubscribe();
        unsupervise?.();
        current = next;
        recovery = undefined;
        attach();
        callbacks.connected(next, restoreNavigation);
      }
    } catch (error) {
      if (stopped) return;
      change('session');
      if (rejected(error)) fail(error);
    } finally {
      running = false;
      if (!stopped && (!streaming() || recovery || catalogChangePending)) schedule(1000);
    }
  };
  attach();
  if (!streaming() && !catalogChangePending) schedule(1000);
  return stop;
}
