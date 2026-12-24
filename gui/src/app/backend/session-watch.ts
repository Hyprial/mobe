/**
 * An open daemon.subscribe stream drives session checks on disconnect and page
 * return. Without a stream, or after a known eviction, status polls every
 * second. Transient poll failures enter status recovery, while a stream backs
 * off on disconnect. Each status read belongs to its starting session.
 * Foreground and trusted action events can renew an evicted session through
 * the same handshake as background recovery. A confirmed rebind discards
 * any handshake started before it. Catalog hints defer recovery until the
 * triggering request delivers its receipt, and are ignored after eviction.
 * Explicit rotation waits for the old session to end. Recovery has a 30-second
 * deadline, and writes are never replayed.
 */
import {
  bindBrowserBackend, BrowserBootstrapError, openBrowserSession, requestSessionStatus, sessionStatusError,
  type BrowserBackendBootstrap, type BrowserSession, type BrowserSessionOptions,
} from './browser-session';
import { superviseStream } from './connection';
import type { BackendTransition } from './types';

type WatchState = 'watching' | 'evicted' | 'probing' | 'hint' | 'catalog' | 'rebind' | 'rotation' | 'stopped';

function samePrincipal(before: BrowserSession, after: BrowserSession): boolean {
  return before.driver === 'daemon' && after.driver === 'daemon'
    && before.phase === 'ready' && after.phase === 'ready' && before.view === after.view
    && before.principal.owner === after.principal.owner && before.principal.actor === after.principal.actor
    && before.principal.node === after.principal.node;
}

function rejected(error: unknown): boolean {
  return error instanceof BrowserBootstrapError && (error.status === 401 || error.status === 403
    || error.code === 'SESSION_CONTRACT_UNSUPPORTED');
}

export function watchBrowserSession(
  initial: BrowserBackendBootstrap,
  callbacks: {
    readonly changing: (reason: BackendTransition, clearInputs?: boolean) => void;
    readonly connected: (next: BrowserBackendBootstrap, restoreNavigation: boolean) => void;
    readonly failed: (error: unknown) => void;
  },
  options: BrowserSessionOptions = {},
): () => void {
  let current = initial;
  let state: WatchState = 'watching';
  let timer: ReturnType<typeof setTimeout> | undefined;
  let deadline: ReturnType<typeof setTimeout> | undefined;
  let statusRead: { session: BrowserSession; rotation: boolean; result: Promise<boolean> } | undefined;
  let handshake: Promise<void> | undefined;
  let unsupervise: (() => void) | undefined;
  let unsubscribe = () => {};

  const observing = () => state === 'watching' || state === 'probing' || state === 'evicted';
  const schedule = (delay = 1000) => {
    clearTimeout(timer);
    timer = setTimeout(tick, delay);
  };
  const clearDeadline = () => {
    clearTimeout(deadline);
    deadline = undefined;
  };
  const stop = () => {
    state = 'stopped';
    clearTimeout(timer);
    clearDeadline();
    document.removeEventListener('visibilitychange', onVisibility);
    document.removeEventListener('click', onAction, true);
    document.removeEventListener('keydown', onAction, true);
    unsubscribe();
    unsupervise?.();
    current.connection.retire();
  };
  const fail = (error: unknown) => {
    stop();
    callbacks.failed(error);
  };
  const startDeadline = () => {
    deadline ??= setTimeout(() => fail(new BrowserBootstrapError(
      'SESSION_RECOVERY_TIMEOUT', 'the local service did not recover within 30 seconds',
    )), 30_000);
  };
  const change = (mode: 'catalog' | 'rebind' | 'rotation', reason: BackendTransition = 'reconnect') => {
    const clearInputs = mode === 'rebind' && state === 'evicted';
    state = mode;
    startDeadline();
    current.connection.retire();
    if (clearInputs) callbacks.changing(reason, true);
    else callbacks.changing(reason);
  };
  const transition = (reason: BackendTransition, awaitRotation: boolean) => {
    if (state === 'stopped' || state === 'rotation') return;
    if (awaitRotation) {
      change('rotation', reason);
      schedule();
    } else if (state === 'watching' || state === 'probing') {
      state = 'hint';
      schedule(statusRead ? 1000 : 0);
    }
  };
  const check = (rotation = false): Promise<boolean> => {
    const valid = () => rotation ? state === 'rotation' : observing();
    if (!valid()) return Promise.resolve(false);
    const session = current.session;
    if (statusRead?.session === session && statusRead.rotation === rotation) return statusRead.result;
    const ownsStatus = () => current.session === session && valid();
    const result = (async (): Promise<boolean> => {
      try {
        const response = await requestSessionStatus(session, options);
        if (!response.ok) throw await sessionStatusError(response);
        const body = await response.json() as { ok?: boolean; current?: boolean; reason?: string };
        if (!ownsStatus()) return false;
        if (body.ok !== true || typeof body.current !== 'boolean') throw new BrowserBootstrapError('SESSION_INVALID_RESPONSE', 'the host session response is invalid');
        if (rotation) {
          if (body.current) schedule();
          else {
            state = 'rebind';
            void recover();
          }
        } else if (!body.current && body.reason !== 'evicted') {
          change('rebind');
          schedule(0);
        } else {
          state = body.current ? 'watching' : 'evicted';
          clearDeadline();
          if (!unsupervise || state === 'evicted') schedule();
        }
        return !rotation && body.current;
      } catch (error) {
        if (!ownsStatus()) return false;
        if (rejected(error)) {
          fail(error);
          return false;
        }
        if (!rotation && !unsupervise && state !== 'evicted') {
          state = 'probing';
          startDeadline();
        }
        if (rotation || !unsupervise || state === 'evicted') schedule();
        return !rotation && state !== 'evicted';
      }
    })().finally(() => { if (statusRead?.result === result) statusRead = undefined; });
    statusRead = { session, rotation, result };
    return result;
  };
  const attach = () => {
    unsubscribe = current.subscribeTransition(transition);
    unsupervise = superviseStream(current.connection, check);
    if (!unsupervise && state === 'watching') schedule();
  };
  const install = (next: BrowserSession) => {
    if (state === 'stopped' || state === 'rotation') return;
    const previous = current.session;
    const principalMatches = samePrincipal(previous, next);
    const bindingMatches = principalMatches && previous.catalog.backendEpoch === next.catalog.backendEpoch;
    const renewed = state === 'evicted' && current.renew(next);
    const restoreNavigation = state === 'catalog' ? principalMatches : bindingMatches && (
      state === 'hint' || (state === 'evicted' && previous.catalog.backendPhase !== next.catalog.backendPhase)
    );
    const needsTransition = state === 'evicted' || state === 'hint';
    const replacement = renewed ? current : bindBrowserBackend(next, options);
    clearTimeout(timer);
    clearDeadline();
    statusRead = undefined;
    state = 'watching';
    if (renewed) {
      if (!unsupervise) schedule();
      return;
    }
    if (needsTransition) {
      if (restoreNavigation) callbacks.changing('reconnect');
      else callbacks.changing('reconnect', true);
    }
    unsubscribe();
    unsupervise?.();
    current.connection.retire();
    current = replacement;
    attach();
    callbacks.connected(current, restoreNavigation);
  };
  const recover = (): Promise<void> => {
    if (handshake) return handshake;
    const startedInRebind = state === 'rebind';
    const overtakenByRebind = () => !startedInRebind && state === 'rebind';
    handshake = openBrowserSession(options).then(next => {
      if (!overtakenByRebind()) install(next);
    }).catch(error => {
      if (state !== 'stopped' && state !== 'rotation' && !overtakenByRebind() && rejected(error)) fail(error);
    }).finally(() => {
      handshake = undefined;
      if (state === 'hint' || overtakenByRebind()) schedule(0);
      else if (state === 'catalog' || state === 'rebind' || state === 'rotation') schedule();
    });
    return handshake;
  };
  function tick() {
    if (state === 'hint') {
      if (handshake) return;
      change('catalog');
    }
    if (state === 'catalog' || state === 'rebind') void recover();
    else if (state !== 'rotation' || !handshake) void check(state === 'rotation');
  }
  function onVisibility() {
    if (document.visibilityState !== 'visible') return;
    const session = current.session;
    void check().then(() => {
      if (state === 'evicted' && current.session === session) void recover();
    });
  }
  function onAction(event: Event) {
    if (event.isTrusted && state === 'evicted') void recover();
  }
  document.addEventListener('visibilitychange', onVisibility);
  document.addEventListener('click', onAction, true);
  document.addEventListener('keydown', onAction, true);
  attach();
  return stop;
}
