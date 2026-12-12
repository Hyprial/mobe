/**
 * Decision record (GUI rework P4 layer A, 2026-12-09; P1 provider intent & login fix, 2026-12-12):
 * - Polling is a chain of two-second timeouts, never an interval, guarded by connection, operation id and
 *   generation so a late reply changes nothing; a reply carrying a mismatched operation id transitions a poll
 *   to `stalled` (recoverable via recheck) and ends a callback write as unknown without retry.
 * - Each waiting snapshot replaces `userCode` and `verificationUrl` directly instead of carrying stale values
 *   forward; non-waiting phases clear both fields.
 * - Three failed polls in a row stop the chain on `stalled`; recheck resumes the last active phase (keeping
 *   URL-only and pending waiting flows in `waiting` instead of falling back to `installing`) and polls once at
 *   once before continuing the two-second chain.
 * - Cancel runs once while running, stops the chain, clears credentials, asks the daemon once and refreshes the
 *   directory on settle; local cancel acknowledgment is marked distinct from a daemon-confirmed `canceled` state.
 *   Unmounting during a running login sends one cancel and does not wait for it.
 * - The callback address is taken from its field by the view (read, then cleared) and is never kept in state.
 * - A start that answers after cancel, a new start, unmount or a connection change sends one cancel for the
 *   operation it names when that login is still running, on the connection it was started on.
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
  readonly cancelRequested: boolean;
  readonly callbackBusy: boolean;
  readonly callbackError: string | null;
}

export interface LoginHandlers {
  readonly onDone: (provider: string) => void;
  readonly onCanceled?: () => void;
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
  const lastActivePhase = useRef<'installing' | 'waiting'>('installing');
  const mounted = useRef(true);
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
    const phase: LoginPhase = flow.state === 'ready' ? 'done' : flow.state;
    if (phase === 'installing' || phase === 'waiting') lastActivePhase.current = phase;
    const waiting = phase === 'waiting';
    update((current) => ({
      ...current,
      phase,
      userCode: waiting && flow.userCode ? flow.userCode : null,
      verificationUrl: waiting && flow.verificationUrl ? flow.verificationUrl : null,
      error: phase === 'failed' ? LOGIN_COPY.failed : null,
      cancelRequested: false,
    }));
    if (phase === 'done') handlersRef.current.onDone(provider);
    return !loginRunning(phase);
  }, [update]);

  const poll = useCallback((provider: string, mine: number) => {
    const target = apiRef.current;
    const status = target.loginStatus;
    const operationId = operation.current;
    if (!status || !operationId) return;
    status(operationId).then(
      (flow) => {
        if (mine !== generation.current || target !== apiRef.current || operationId !== operation.current) return;
        if (flow.operationId !== null && flow.operationId !== operationId) {
          update((current) => ({ ...current, phase: 'stalled' }));
          return;
        }
        failures.current = 0;
        if (applyFlow(flow, provider)) return;
        timer.current = setTimeout(() => poll(provider, mine), POLL_INTERVAL_MS);
      },
      (error: unknown) => {
        if (mine !== generation.current || target !== apiRef.current || operationId !== operation.current) return;
        const failure = asFailure(error, 'poll');
        if (methodRefusal(failure)) {
          update((current) => ({ ...current, phase: 'stalled' }));
          handlersRef.current.onRefused(failure);
          return;
        }
        if (failure.code === 'MODEL_AUTH_UNAVAILABLE') {
          update((current) => ({ ...current, phase: 'failed', userCode: null, verificationUrl: null, error: failureCopy(failure).text }));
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
    lastActivePhase.current = 'installing';
    phaseRef.current = 'starting';
    setLogin({
      provider,
      phase: 'starting',
      userCode: null,
      verificationUrl: null,
      error: null,
      cancelRequested: false,
      callbackBusy: false,
      callbackError: null,
    });
    start(provider).then(
      (flow) => {
        if (mine !== generation.current || target !== apiRef.current) {
          const operationId = flow.operationId;
          const running = loginRunning(flow.state === 'ready' ? 'done' : flow.state);
          if (operationId && running && target.cancelLogin) {
            target.cancelLogin(operationId).catch(() => undefined).finally(() => {
              if (mounted.current && target === apiRef.current) handlersRef.current.onCanceled?.();
            });
          } else if (mounted.current && target === apiRef.current && (flow.state === 'done' || flow.state === 'ready')) {
            handlersRef.current.onCanceled?.();
          }
          return;
        }
        if (applyFlow(flow, provider)) return;
        timer.current = setTimeout(() => poll(provider, mine), POLL_INTERVAL_MS);
      },
      (error: unknown) => {
        if (mine !== generation.current || target !== apiRef.current) return;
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
        update((current) => ({ ...current, phase: 'failed', userCode: null, verificationUrl: null, error: copy.text }));
      },
    );
  }, [applyFlow, poll, stopChain, update]);

  const cancel = useCallback(() => {
    if (phaseRef.current === null || !loginRunning(phaseRef.current)) return;
    const target = apiRef.current;
    stopChain();
    const operationId = operation.current;
    operation.current = null;
    update((current) => ({
      ...current,
      phase: 'canceled',
      userCode: null,
      verificationUrl: null,
      error: null,
      cancelRequested: true,
      callbackBusy: false,
      callbackError: null,
    }));
    if (operationId && target.cancelLogin) {
      target.cancelLogin(operationId).then(
        () => {
          if (mounted.current && target === apiRef.current) handlersRef.current.onCanceled?.();
        },
        (error: unknown) => {
          if (!mounted.current || target !== apiRef.current) return;
          const failure = asFailure(error, 'cancel');
          if (methodRefusal(failure)) handlersRef.current.onRefused(failure);
          handlersRef.current.onCanceled?.();
        },
      );
      return;
    }
    if (operationId) handlersRef.current.onCanceled?.();
  }, [stopChain, update]);

  const recheck = useCallback(() => {
    if (!login || !operation.current) return;
    stopChain();
    failures.current = 0;
    const resumedPhase: 'waiting' | 'installing' =
      login.userCode || login.verificationUrl || lastActivePhase.current === 'waiting' ? 'waiting' : 'installing';
    update((current) => ({ ...current, phase: resumedPhase }));
    poll(login.provider, generation.current);
  }, [login, poll, stopChain, update]);

  const submitCallback = useCallback((take: () => string) => {
    const value = take();
    const target = apiRef.current;
    const send = target.submitCallback;
    const operationId = operation.current;
    if (!login || !send || !operationId || login.callbackBusy) return;
    if (!validCallbackUrl(value)) {
      update((current) => ({ ...current, callbackError: PAGE_COPY.badCallbackUrl }));
      return;
    }
    const provider = login.provider;
    const mine = generation.current;
    update((current) => ({ ...current, callbackBusy: true, callbackError: null }));
    send(operationId, value).then(
      (flow) => {
        if (mine !== generation.current || target !== apiRef.current || operationId !== operation.current) return;
        if (flow.operationId !== null && flow.operationId !== operationId) {
          stopChain();
          operation.current = null;
          phaseRef.current = null;
          setLogin(null);
          handlersRef.current.onUnknown();
          return;
        }
        update((current) => ({ ...current, callbackBusy: false }));
        if (applyFlow(flow, provider)) stopChain();
        else if (timer.current === null) timer.current = setTimeout(() => poll(provider, mine), POLL_INTERVAL_MS);
      },
      (error: unknown) => {
        if (mine !== generation.current || target !== apiRef.current || operationId !== operation.current) return;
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

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      const running = phaseRef.current !== null && loginRunning(phaseRef.current);
      const operationId = operation.current;
      generation.current += 1;
      if (timer.current !== null) clearTimeout(timer.current);
      timer.current = null;
      operation.current = null;
      phaseRef.current = null;
      if (running && operationId && api.cancelLogin) api.cancelLogin(operationId).catch(() => undefined);
      setLogin(null);
    };
  }, [api]);

  return { login, begin, cancel, recheck, submitCallback, close };
}
