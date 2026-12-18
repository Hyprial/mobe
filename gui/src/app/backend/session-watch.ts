/**
 * Same-window lifecycle: poll the host control channel for generation changes.
 * A catalog hint schedules a handshake on the next watcher tick, after the
 * triggering request can deliver its receipt and signal an explicit rotation.
 * Recovery retires adapters and clears protected UI before a new handshake.
 * No business operation is replayed; expiry requires a new launch.
 * Recovery has one 30-second deadline, including rotation waits and handshakes.
 * A successful handshake clears it; failures never extend the same deadline.
 */
import {
  BrowserBootstrapError, connectBrowserBackend, requestSessionStatus,
  type BrowserBackendBootstrap, type BrowserSession, type BrowserSessionOptions,
} from './browser-session';
import type { BackendTransition } from './types';

function samePrincipal(before: BrowserSession, after: BrowserSession): boolean {
  return before.driver === 'daemon' && after.driver === 'daemon'
    && before.phase === 'ready' && after.phase === 'ready' && before.view === after.view
    && before.principal.owner === after.principal.owner && before.principal.actor === after.principal.actor
    && before.principal.node === after.principal.node;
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
  let recovery: 'catalog' | 'session' | 'rotation' | undefined;
  let catalogChangePending = false;
  let timer: ReturnType<typeof setTimeout>;
  let recoveryTimer: ReturnType<typeof setTimeout> | undefined;
  const stop = () => {
    stopped = true;
    clearTimeout(timer);
    clearTimeout(recoveryTimer);
    unsubscribe();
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
  };
  const transition = (reason: BackendTransition, awaitRotation: boolean) => {
    if (stopped) return;
    if (!awaitRotation) {
      if (!recovery) catalogChangePending = true;
      return;
    }
    change('rotation', reason);
  };
  let unsubscribe = current.subscribeTransition(transition);
  const waitingForRotation = () => recovery === 'rotation';
  const tick = async () => {
    try {
      if (catalogChangePending) change('catalog');
      if (!recovery || waitingForRotation()) {
        const response = await requestSessionStatus(current.session, options);
        if (stopped) return;
        if (!response.ok) throw new BrowserBootstrapError('SESSION_UNAVAILABLE', 'the view session is unavailable', response.status);
        const body = await response.json() as { ok?: boolean; current?: boolean };
        if (stopped) return;
        if (body.ok !== true || typeof body.current !== 'boolean') throw new BrowserBootstrapError('SESSION_INVALID_RESPONSE', 'the host session response is invalid');
        if (!body.current) {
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
        current = next;
        recovery = undefined;
        unsubscribe = current.subscribeTransition(transition);
        callbacks.connected(next, restoreNavigation);
      }
    } catch (error) {
      if (stopped) return;
      change('session');
      if (error instanceof BrowserBootstrapError && (error.status === 401 || error.status === 403)) {
        fail(error);
      }
    } finally {
      if (!stopped) timer = setTimeout(() => { void tick(); }, 1000);
    }
  };
  timer = setTimeout(() => { void tick(); }, 1000);
  return stop;
}
