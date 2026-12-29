/**
 * Decision record (#1478 phone pairing on the PC GUI, 2026-12-20; design PR #1480 is a temporary reference that the
 * pairing journey work (#1476) will revise, so copy and layout live in the view and this file keeps only state):
 * - Opening the dialog reads mobile.pair.status once; 配对手机 calls mobile.pair.create and shows its pairingLink as
 *   a QR plus the grouped short code. While a session is live or a phone is waiting, status is read every 2 s and
 *   the countdown ticks every second; closing the dialog stops both.
 * - A phone that reached PENDING_CONFIRM with a clientPublic turns the dialog into 「允许手机连接？」. Allow calls
 *   mobile.pair.confirm. On updated computers both decisions are scoped to the displayed pairingId.
 *   稍后决定 only hides this prompt. 拒绝 invalidates the request at the daemon.
 * - Revoke asks first, then calls mobile.pair.revoke by bindingId. Unknown write outcomes are reported as unknown
 *   and the list is re-read, never resent.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  MobilePairingError,
  type MobilePairingApi,
  type MobilePairingSession,
  type MobilePairingStatus,
  type MobilePendingPhone,
  type MobilePhone,
} from '../api/mobile-pairing-api';

const POLL_MS = 2000;
const TICK_MS = 1000;

export const MOBILE_PAIRING_COPY = {
  FORWARDING_UNAVAILABLE: '转发服务还没就绪，暂时不能配对手机。请稍后重试；一直这样时运行 mobe doctor 检查。',
  SIDECAR_EXPOSE_UNSUPPORTED: '转发组件版本过旧，不能打开手机入口。请升级 mobe 后重试。',
  DAEMON_RESTORING: '服务正在恢复，请稍后再配对手机。',
  TARGET_UNRESOLVED: '这台电脑还没有绑定账号，不能配对手机。',
  PREVIEW_EXPIRED: '这个配对请求已过期，请重新生成二维码。',
  TARGET_NOT_FOUND: '没有找到这个请求或这台手机，列表已刷新。',
  unknown: '结果未知，列表已刷新，请核对后再操作；不会自动重发。',
  failed: (code: string) => `没有完成（${code}）。`,
  statusFailed: '读取手机列表失败。',
} as const;

export function mobilePairingMessage(error: unknown): string {
  if (!(error instanceof MobilePairingError)) return MOBILE_PAIRING_COPY.failed('UNKNOWN');
  if (error.dispatch === 'unknown') return MOBILE_PAIRING_COPY.unknown;
  const known = (MOBILE_PAIRING_COPY as Record<string, unknown>)[error.code];
  return typeof known === 'string' ? known : MOBILE_PAIRING_COPY.failed(error.code);
}

export type MobilePairingStage =
  | { readonly kind: 'overview' }
  | { readonly kind: 'allow'; readonly phone: MobilePendingPhone & { readonly clientPublic: string } }
  | { readonly kind: 'revoke'; readonly phone: MobilePhone };

export interface MobilePairingModel {
  readonly stage: MobilePairingStage;
  readonly status: MobilePairingStatus | null;
  readonly statusError: string | null;
  readonly session: MobilePairingSession | null;
  readonly remainingMs: number;
  readonly waitingPhone: (MobilePendingPhone & { readonly clientPublic: string }) | null;
  readonly allowedName: string | null;
  readonly rejectedName: string | null;
  readonly canReject: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly canConfirm: boolean;
  readonly canRevoke: boolean;
}

export interface MobilePairingActions {
  readonly onCreate: () => void;
  readonly onAllow: () => void;
  readonly onDecline: () => void;
  readonly onReject: () => void;
  readonly onReviewWaiting: () => void;
  readonly onAskRevoke: (phone: MobilePhone) => void;
  readonly onConfirmRevoke: () => void;
  readonly onCancelRevoke: () => void;
}

function waitingPhone(status: MobilePairingStatus | null): (MobilePendingPhone & { clientPublic: string }) | null {
  const pending = status?.pending;
  if (!pending || pending.status !== 'PENDING_CONFIRM' || !pending.clientPublic) return null;
  if (pending.pairingId !== undefined && !/^[0-9a-f]{32}$/.test(pending.pairingId)) return null;
  return { ...pending, clientPublic: pending.clientPublic };
}

export function useMobilePairingController(api: MobilePairingApi | undefined, open: boolean, now: () => number = Date.now) {
  const [status, setStatus] = useState<MobilePairingStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [session, setSession] = useState<MobilePairingSession | null>(null);
  const [nowMs, setNowMs] = useState(now);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [deferred, setDeferred] = useState<string | null>(null);
  const [rejectedName, setRejectedName] = useState<string | null>(null);
  const writing = useRef(false);
  const [revoking, setRevoking] = useState<MobilePhone | null>(null);
  const [allowedName, setAllowedName] = useState<string | null>(null);
  const generation = useRef(0);
  const reading = useRef<number | null>(null);

  const refresh = useCallback(async () => {
    if (!api || !open || writing.current || reading.current === generation.current) return;
    const current = ++generation.current;
    reading.current = current;
    try {
      const next = await api.status();
      if (current !== generation.current) return;
      setStatus(next);
      setSession(previous => {
        if (!previous?.pairingId) return previous;
        return next.pending?.pairingId === previous.pairingId && next.pending.status === 'PENDING_CONFIRM'
          ? previous : null;
      });
      if (next.pending?.pairingId) setRejectedName(null);
      setStatusError(null);
    } catch (failure) {
      if (current !== generation.current) return;
      setStatusError(failure instanceof MobilePairingError && failure.code in MOBILE_PAIRING_COPY
        ? mobilePairingMessage(failure)
        : MOBILE_PAIRING_COPY.statusFailed);
    } finally {
      if (reading.current === current) reading.current = null;
    }
  }, [api, open]);

  useEffect(() => {
    if (!open) {
      generation.current += 1;
      setSession(null);
      setError(null);
      setRevoking(null);
      setAllowedName(null);
      setDeferred(null);
      setStatus(null);
      setRejectedName(null);
      return;
    }
    void refresh();
    return () => {
      generation.current += 1;
      writing.current = false;
      setBusy(false);
      setStatus(null);
      setSession(null);
    };
  }, [open, refresh]);

  const applicant = waitingPhone(status);
  const waiting = applicant && applicant.expiresAtMs > nowMs ? applicant : null;
  const live = session !== null && session.expiresAtMs > nowMs;
  const watching = open && (live || waiting !== null || status?.pending?.status === 'CONFIRMED');

  useEffect(() => {
    if (!watching) return undefined;
    const poll = setInterval(() => void refresh(), POLL_MS);
    return () => clearInterval(poll);
  }, [watching, refresh]);

  useEffect(() => {
    if (!open || (!session && !waiting)) return undefined;
    setNowMs(now());
    const tick = setInterval(() => setNowMs(now()), TICK_MS);
    return () => clearInterval(tick);
  }, [open, session, now, waiting?.expiresAtMs]);

  const write = useCallback(async <T>(run: () => Promise<T>, after?: (value: T) => void) => {
    if (writing.current) return;
    const current = ++generation.current;
    writing.current = true;
    setBusy(true);
    setError(null);
    try {
      const result = await run();
      if (generation.current === current) after?.(result);
    } catch (failure) {
      if (generation.current === current) {
        if (failure instanceof MobilePairingError && failure.dispatch === 'unknown') setSession(null);
        setError(mobilePairingMessage(failure));
      }
    } finally {
      if (generation.current === current) {
        writing.current = false;
        setBusy(false);
        void refresh();
      }
    }
  }, [refresh]);

  const request = waiting?.pairingId ?? waiting?.clientPublic;
  const prompt = waiting && request !== deferred && !revoking ? waiting : null;
  const stage: MobilePairingStage = revoking
    ? { kind: 'revoke', phone: revoking }
    : prompt && api?.confirm ? { kind: 'allow', phone: prompt } : { kind: 'overview' };

  const model: MobilePairingModel = {
    stage,
    status,
    statusError,
    session,
    remainingMs: session ? Math.max(0, session.expiresAtMs - nowMs) : 0,
    waitingPhone: waiting,
    allowedName,
    rejectedName,
    canReject: Boolean(api?.reject && prompt?.pairingId),
    busy,
    error,
    canConfirm: Boolean(api?.confirm),
    canRevoke: Boolean(api?.revoke),
  };

  const actions: MobilePairingActions = {
    onCreate: () => {
      if (!api || busy) return;
      setAllowedName(null);
      void write(() => api.create(), (created) => {
        setRejectedName(null);
        setDeferred(null);
        setStatus(null);
        setNowMs(now());
        setSession(created);
      });
    },
    onAllow: () => {
      if (!api?.confirm || !prompt || busy || prompt.expiresAtMs <= now()) return;
      const name = prompt.installationName ?? '';
      void write(() => prompt.pairingId === undefined
        ? api.confirm!(prompt.clientPublic)
        : api.confirm!(prompt.clientPublic, prompt.pairingId), () => {
        setSession(null);
        setAllowedName(name);
        setStatus(previous => previous ? { ...previous, pending: null } : null);
      });
    },
    onReject: () => {
      if (!api?.reject || !prompt?.pairingId || busy || prompt.expiresAtMs <= now()) return;
      const { clientPublic, pairingId, installationName } = prompt;
      void write(() => api.reject!(clientPublic, pairingId), () => {
        setSession(null);
        setAllowedName(null);
        setRejectedName(installationName ?? '');
        setStatus(previous => previous ? { ...previous, pending: null } : null);
      });
    },
    onDecline: () => {
      if (!prompt || busy) return;
      api?.notices?.defer(prompt.pairingId);
      setDeferred(request ?? null);
    },
    onReviewWaiting: () => setDeferred(null),
    onAskRevoke: (phone) => {
      if (api?.revoke) setRevoking(phone);
    },
    onConfirmRevoke: () => {
      if (!api?.revoke || !revoking || busy) return;
      const target = revoking;
      void write(() => api.revoke!(target.bindingId), () => setRevoking(null));
    },
    onCancelRevoke: () => {
      if (!busy) setRevoking(null);
    },
  };
  return { model, actions };
}
