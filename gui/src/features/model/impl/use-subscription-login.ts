/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; provider-settings.md v4.1 §5):
 * - Polling is a chain of two-second timeouts, never an interval, guarded by a generation number so a poll that
 *   answers after cancel, a new login or unmount changes nothing.
 * - Three failed polls in a row stop the chain on `stalled`; a recheck polls once at once and resumes the chain.
 * - Cancel stops the chain first and then asks the daemon once. Unmounting during a running login sends one
 *   cancel and does not wait for it.
 * - The callback address is taken from its field by the view (read, then cleared) and is never kept in state.
 * - A start that answers after cancel, a new start, unmount or a connection change sends one cancel for the
 *   operation it names when that login is still running, on the connection it was started on. Unmount and a
 *   connection change both end the login the same way (critic-509 M4, 2026-12-09).
 * - A failed poll is read, not counted blindly (critic-509 M3, 2026-12-09): MODEL_AUTH_UNAVAILABLE ends the login
 *   as failed with its own sentence; a runtime refusal stops the chain on `stalled` and toasts through
 *   onRefused; anything else counts towards the stall.
 * - A callback whose outcome is unknown ends the dialog through onUnknown, which latches the page, and stops the
 *   chain without cancelling, since the login may have gone through.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { methodRefusal } from '../../../client';
import type { LoginFlow, ProviderAccountsApi } from './provider-accounts-api';
import { ProviderRequestError } from './provider-accounts-api';
import { failureCopy, LOGIN_COPY, PAGE_COPY } from './provider-copy';
import { validCallbackUrl, type LoginPhase } from './provider-keys-view-model';

export const POLL_INTERVAL_MS = 2000;
const STALL_AFTER = 3;

export interface LoginState {
  readonly provider: string;
  readonly phase: LoginPhase;
  readonly userCode: string | null;
  readonly verificationUrl: string | null;
  readonly error: string | null;
  readonly callbackBusy: boolean;
  readonly callbackError: string | null;
}

export interface LoginHandlers {
  readonly onDone: (provider: string) => void;
  readonly onRefused: (error: ProviderRequestError) => void;
  readonly onUnknown: () => void;
}

const RUNNING: ReadonlySet<LoginPhase> = new Set(['starting', 'installing', 'waiting', 'stalled']);

export function loginRunning(phase: LoginPhase): boolean {
  return RUNNING.has(phase);
}

function asFailure(error: unknown, action: ProviderRequestError['action']): ProviderRequestError {
  return error instanceof ProviderRequestError ? error : new ProviderRequestError('CLIENT_ERROR', action, 'unknown');
}

export function useSubscriptionLogin(api: ProviderAccountsApi, handlers: LoginHandlers) {
  const [login, setLogin] = useState<LoginState | null>(null);
  const generation = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const operation = useRef<string | null>(null);
  const failures = useRef(0);
  const phaseRef = useRef<LoginPhase | null>(null);
  const handlersRef = useRef(handlers);
  handlersRef.current = handlers;
  const apiRef = useRef(api);
  apiRef.current = api;

  const update = useCallback((next: (current: LoginState) => LoginState) => {
    setLogin((current) => {
      if (!current) return current;
      const value = next(current);
      phaseRef.current = value.phase;
      return value;
    });
  }, []);

  const stopChain = useCallback(() => {
    generation.current += 1;
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  }, []);

  const applyFlow = useCallback((flow: LoginFlow, provider: string) => {
    if (flow.operationId) operation.current = flow.operationId;
    update((current) => ({
      ...current,
      phase: flow.state === 'ready' ? 'done' : flow.state,
      userCode: flow.userCode ?? current.userCode,
      verificationUrl: flow.verificationUrl ?? current.verificationUrl,
      error: flow.state === 'failed' ? LOGIN_COPY.failed : null,
    }));
    if (flow.state === 'done' || flow.state === 'ready') handlersRef.current.onDone(provider);
    return !loginRunning(flow.state === 'ready' ? 'done' : flow.state);
  }, [update]);

  const poll = useCallback((provider: string, mine: number) => {
    const status = apiRef.current.loginStatus;
    const operationId = operation.current;
    if (!status || !operationId) return;
    status(operationId).then(
      (flow) => {
        if (mine !== generation.current) return;
        failures.current = 0;
        if (applyFlow(flow, provider)) return;
        timer.current = setTimeout(() => poll(provider, mine), POLL_INTERVAL_MS);
      },
      (error: unknown) => {
        if (mine !== generation.current) return;
        const failure = asFailure(error, 'poll');
        if (methodRefusal(failure)) {
          update((current) => ({ ...current, phase: 'stalled' }));
          handlersRef.current.onRefused(failure);
          return;
        }
        if (failure.code === 'MODEL_AUTH_UNAVAILABLE') {
          update((current) => ({ ...current, phase: 'failed', error: failureCopy(failure).text }));
          return;
        }
        failures.current += 1;
        if (failures.current >= STALL_AFTER) {
          update((current) => ({ ...current, phase: 'stalled' }));
          return;
        }
        timer.current = setTimeout(() => poll(provider, mine), POLL_INTERVAL_MS);
      },
    );
  }, [applyFlow, update]);

  const begin = useCallback((provider: string) => {
    const target = apiRef.current;
    const start = target.beginLogin;
    if (!start) return;
    stopChain();
    const mine = generation.current;
    operation.current = null;
    failures.current = 0;
    phaseRef.current = 'starting';
    setLogin({ provider, phase: 'starting', userCode: null, verificationUrl: null, error: null, callbackBusy: false, callbackError: null });
    start(provider).then(
      (flow) => {
        if (mine !== generation.current) {
          const operationId = flow.operationId;
          const running = loginRunning(flow.state === 'ready' ? 'done' : flow.state);
          if (operationId && running && target.cancelLogin) target.cancelLogin(operationId).catch(() => undefined);
          return;
        }
        if (applyFlow(flow, provider)) return;
        timer.current = setTimeout(() => poll(provider, mine), POLL_INTERVAL_MS);
      },
      (error: unknown) => {
        if (mine !== generation.current) return;
        const failure = asFailure(error, 'begin-login');
        if (methodRefusal(failure)) {
          phaseRef.current = null;
          setLogin(null);
          handlersRef.current.onRefused(failure);
          return;
        }
        const copy = failureCopy(failure);
        if (copy.kind === 'unknown') {
          phaseRef.current = null;
          setLogin(null);
          handlersRef.current.onUnknown();
          return;
        }
        update((current) => ({ ...current, phase: 'failed', error: copy.text }));
      },
    );
  }, [applyFlow, poll, stopChain, update]);

  const cancel = useCallback(() => {
    stopChain();
    const operationId = operation.current;
    operation.current = null;
    update((current) => ({ ...current, phase: 'canceled', error: null }));
    if (operationId && apiRef.current.cancelLogin) apiRef.current.cancelLogin(operationId).catch(() => undefined);
  }, [stopChain, update]);

  const recheck = useCallback(() => {
    if (!login) return;
    stopChain();
    failures.current = 0;
    update((current) => ({ ...current, phase: current.userCode ? 'waiting' : 'installing' }));
    poll(login.provider, generation.current);
  }, [login, poll, stopChain, update]);

  const submitCallback = useCallback((take: () => string) => {
    const value = take();
    const send = apiRef.current.submitCallback;
    const operationId = operation.current;
    if (!login || !send || !operationId) return;
    if (!validCallbackUrl(value)) {
      update((current) => ({ ...current, callbackError: PAGE_COPY.badCallbackUrl }));
      return;
    }
    const provider = login.provider;
    const mine = generation.current;
    update((current) => ({ ...current, callbackBusy: true, callbackError: null }));
    send(operationId, value).then(
      (flow) => {
        if (mine !== generation.current) return;
        update((current) => ({ ...current, callbackBusy: false }));
        if (applyFlow(flow, provider)) stopChain();
      },
      (error: unknown) => {
        if (mine !== generation.current) return;
        const failure = asFailure(error, 'callback');
        if (methodRefusal(failure)) {
          update((current) => ({ ...current, callbackBusy: false }));
          handlersRef.current.onRefused(failure);
          return;
        }
        const copy = failureCopy(failure);
        if (copy.kind === 'unknown') {
          stopChain();
          operation.current = null;
          phaseRef.current = null;
          setLogin(null);
          handlersRef.current.onUnknown();
          return;
        }
        update((current) => ({ ...current, callbackBusy: false, callbackError: copy.text }));
      },
    );
  }, [applyFlow, login, stopChain, update]);

  const close = useCallback(() => {
    stopChain();
    operation.current = null;
    phaseRef.current = null;
    setLogin(null);
  }, [stopChain]);

  useEffect(() => () => {
    const running = phaseRef.current !== null && loginRunning(phaseRef.current);
    const operationId = operation.current;
    generation.current += 1;
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
    operation.current = null;
    phaseRef.current = null;
    if (running && operationId && api.cancelLogin) api.cancelLogin(operationId).catch(() => undefined);
    setLogin(null);
  }, [api]);

  return { login, begin, cancel, recheck, submitCallback, close };
}
