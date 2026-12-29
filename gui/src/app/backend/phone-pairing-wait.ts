import { useCallback, useEffect, useRef, useState } from 'react';
import type { MobileBridgeError, MobileShellBridge, MobileShellState } from './mobile-shell';

type Pending = Extract<MobileShellState, { status: 'pairing_pending' }>;

export function pairingOutcome(error: MobileBridgeError | undefined): string | null {
  if (error?.code !== 'PREVIEW_EXPIRED') return null;
  const data = error.data;
  return data && typeof data === 'object' && 'reason' in data && data.reason === 'pairing-rejected'
    ? '电脑拒绝了配对。请在电脑上重新生成二维码，再扫码。'
    : '配对码已失效。请在电脑上重新生成二维码，再扫码。';
}

export function usePhonePairingWait(
  bridge: MobileShellBridge,
  pending: Pending | undefined,
  interval: number,
  apply: (next: MobileShellState, keepPairingPage?: boolean) => boolean,
  showForm: (open: boolean) => void,
  setError: (error: MobileBridgeError | null) => void,
  normalize: (error: unknown) => MobileBridgeError,
) {
  const target = pending?.targetHost;
  const deadline = pending?.expiresAtMs;
  const running = useRef<symbol | null>(null);
  const [leaving, setLeaving] = useState(false);
  const [expired, setExpired] = useState(false);

  const check = useCallback(async () => {
    if (!target || deadline === undefined || running.current) return;
    if (Date.now() >= deadline) {
      setExpired(true);
      return;
    }
    const ticket = Symbol();
    running.current = ticket;
    try {
      let next: MobileShellState;
      let failure: MobileBridgeError | null = null;
      try {
        next = await bridge.pollPairing();
      } catch (error) {
        if (running.current !== ticket) return;
        failure = normalize(error);
        next = await bridge.shellState();
      }
      if (running.current !== ticket) return;
      if ((next.status === 'connected' || next.status === 'pairing_pending') && next.targetHost !== target) {
        setError({ code: 'TARGET_NOT_FOUND', message: '目标电脑已变化，请重新扫码。', dispatch: 'not-dispatched' });
        return;
      }
      setError(failure);
      apply(next);
    } catch (error) {
      if (running.current === ticket) setError(normalize(error));
    } finally {
      if (running.current === ticket) running.current = null;
    }
  }, [apply, bridge, deadline, normalize, setError, target]);

  useEffect(() => {
    if (deadline === undefined) return;
    setLeaving(false);
    const remaining = deadline - Date.now();
    setExpired(remaining <= 0);
    const timer = remaining > 0 ? globalThis.setInterval(() => void check(), interval) : undefined;
    const end = globalThis.setTimeout(() => {
      globalThis.clearInterval(timer);
      setExpired(true);
    }, Math.max(0, remaining));
    return () => {
      running.current = null;
      globalThis.clearTimeout(end);
      globalThis.clearInterval(timer);
    };
  }, [check, deadline, interval]);

  const rescan = async () => {
    if (!target || leaving) return;
    const ticket = Symbol();
    running.current = ticket;
    setLeaving(true);
    try {
      const next = await bridge.disconnectHost();
      if (running.current !== ticket) return;
      if (next.status !== 'unpaired' && next.status !== 'disconnected') {
        setError({ code: 'PAIRING_PENDING', message: '未能结束等待，请重试。', dispatch: 'unknown' });
        return;
      }
      apply(next, true);
      showForm(true);
    } catch (error) {
      if (running.current === ticket) setError(normalize(error));
    } finally {
      if (running.current === ticket) {
        running.current = null;
        setLeaving(false);
      }
    }
  };

  return { check, rescan, leaving, expired };
}
