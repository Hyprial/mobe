import { useCallback, useEffect, useRef, useState } from 'react';
import type { MobileBridgeError, MobileShellBridge, MobileShellState } from './mobile-shell';

type Pending = Extract<MobileShellState, { status: 'pairing_pending' }>;

export interface PhonePairingRound {
  readonly targetHost: string;
  current(): Pending | undefined;
  beginRescan(discardingPoll: boolean): void;
}

export function isTerminalPairingError(error: MobileBridgeError | undefined) {
  return error?.code === 'PREVIEW_EXPIRED' || error?.code === 'CALLER_NOT_AUTHORIZED';
}

export function pairingOutcome(error: MobileBridgeError | undefined): string | null {
  if (error?.code !== 'PREVIEW_EXPIRED') return null;
  const data = error.data;
  return data && typeof data === 'object' && 'reason' in data && data.reason === 'pairing-rejected'
    ? '电脑拒绝了配对。请在电脑上重新生成二维码，再扫码。'
    : '配对码已失效。请在电脑上重新生成二维码，再扫码。';
}

export function usePhonePairingWait(
  bridge: MobileShellBridge,
  round: PhonePairingRound | undefined,
  deadline: number | undefined,
  interval: number,
  apply: (next: MobileShellState, keepPairingPage: boolean, target: string) => boolean,
  refresh: (wake: boolean, target: string) => Promise<void>,
  showForm: (open: boolean) => void,
  setError: (error: MobileBridgeError | null) => void,
  normalize: (error: unknown) => MobileBridgeError,
) {
  const running = useRef<{ round: PhonePairingRound; discarded: boolean } | null>(null);
  const exiting = useRef<PhonePairingRound | null>(null);
  const [manual, setManual] = useState<PhonePairingRound | null>(null);
  const [leaving, setLeaving] = useState<PhonePairingRound | null>(null);
  const [expired, setExpired] = useState(false);

  const check = useCallback(async (clicked = false) => {
    const pending = round?.current();
    if (!round || !pending || exiting.current === round) return;
    if (Date.now() >= pending.expiresAtMs) {
      setExpired(true);
      return;
    }
    if (clicked) setManual(round);
    if (running.current?.round === round) return;
    const ticket = running.current = { round, discarded: false };
    try {
      let next: MobileShellState;
      try {
        next = await bridge.pollPairing();
      } catch (error) {
        const latest = round.current();
        if (!latest) return;
        const failure = normalize(error);
        if (isTerminalPairingError(failure)) {
          apply({ status: 'unpaired', hosts: latest.hosts, lastError: failure }, true, round.targetHost);
        } else if (!ticket.discarded) {
          setError(failure);
          void refresh(false, round.targetHost);
        }
        return;
      }
      if (!round.current()) return;
      if (ticket.discarded && !(next.status === 'unpaired' && isTerminalPairingError(next.lastError))) return;
      if ((next.status === 'connected' || next.status === 'pairing_pending') && next.targetHost !== round.targetHost) {
        setError({ code: 'TARGET_NOT_FOUND', message: '目标电脑已变化，请重新扫码。', dispatch: 'not-dispatched' });
        return;
      }
      setError(null);
      if (!apply(next, false, round.targetHost)) {
        setError({ code: 'PAIRING_REQUIRED', dispatch: 'not-dispatched', message: '无法核实配对结果，请重新配对。' });
      }
    } catch (error) {
      if (round.current() && !ticket.discarded) setError(normalize(error));
    } finally {
      if (running.current === ticket) {
        running.current = null;
        if (round.current()) setManual(null);
      }
    }
  }, [apply, bridge, normalize, refresh, round, setError, showForm]);

  useEffect(() => {
    if (!round || deadline === undefined) return;
    const remaining = deadline - Date.now();
    setExpired(remaining <= 0);
    if (remaining <= 0) return;
    const timer = globalThis.setInterval(() => void check(), interval);
    const end = globalThis.setTimeout(() => {
      globalThis.clearInterval(timer);
      if (round.current()?.expiresAtMs === deadline) setExpired(true);
    }, remaining);
    return () => {
      globalThis.clearTimeout(end);
      globalThis.clearInterval(timer);
    };
  }, [check, deadline, interval, round]);

  const rescan = async () => {
    if (!round?.current() || exiting.current === round) return;
    exiting.current = round;
    setLeaving(round);
    const poll = running.current?.round === round ? running.current : null;
    if (poll) poll.discarded = true;
    round.beginRescan(poll !== null);
    try {
      const next = await bridge.disconnectHost();
      if (!round.current()) return;
      if (next.status !== 'unpaired' && next.status !== 'disconnected') {
        setError({ code: 'PAIRING_PENDING', message: '未能结束等待，请重试。', dispatch: 'unknown' });
        return;
      }
      apply(next, true, round.targetHost);
      showForm(true);
    } catch (error) {
      if (round.current()) setError(normalize(error));
    } finally {
      if (exiting.current === round) {
        exiting.current = null;
        if (round.current()) setLeaving(null);
      }
    }
  };

  return { check, rescan, checking: manual === round, leaving: leaving === round, expired };
}
