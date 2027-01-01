/**
 * Decision record (W4b mobile narrow bridge & single-point GUI injection, 2026-12-07):
 * - The composition root selects a native phone or Mac bridge. Only the phone supports multiple hosts.
 *   A remote Mac window keeps one target visible and isolates drafts and UI handles across bindings.
 * - Never references browser network primitives (`fetch`, `XMLHttpRequest`,
 *   `WebSocket`, `HttpTransport`) or daemon request path literals, and never
 *   switches on daemon method names. Every invocation forwards verbatim to the
 *   pinned `(targetHost, generation)` Rust bridge command.
 * - A scoped phone passes the same empty request object through the generated
 *   client for wake and stream verification. Only that probe suspends drafts
 *   on method skew, before a local snapshot can replace the active connection.
 * - Catalog recovery owns the retired connection until a verified handshake, revocation or user action.
 *   A phone poll failure releases the shared check before its independent native status read completes.
 *   The wait round owns the check across deadline updates. Terminal errors end that round synchronously.
 * - Switching hosts, disconnecting, or encountering revocation calls
 *   `connection.retire()` on the previous `ManagedBackendConnection` before
 *   mounting the next generation so late responses cannot bleed across PCs.
 * - The phone hands the shared assembly the account named by the daemon-verified `HelloOk` and its host link
 *   (#2429, 2026-12-24). The account actions and state are the computer's own (`features/account`, paired account).
 * - Negotiated `server-stream` methods retain literal `mode: 'server-stream'`
 *   only when the connected descriptor advertises `server-stream`; unary and
 *   unnegotiated methods omit `mode`. `createMobileTransport` enforces at most
 *   one active stream per generation and cancels active streams on retire or
 *   page visibility hide.
 * - Pairing by QR (#1478, #2136): the unpaired page opens a full-screen scanner and photo picker. A valid code
 *   imports the intro and starts pairing in one step. Both paths use the same editable device name, with the
 *   platform default for empty input. The pairing page and its dialog share the existing system theme.
 * - Importing an intro is only the first pairing step (#2162). While another computer is connected the bridge still
 *   answers `connected`, so an import updates the known computers and keeps the pairing page; a failed pairing then
 *   shows its reason there and can be retried. A protocol mismatch leaves it for the page with the update advice.
 * Decision update (#1487, 2026-12-20; owner phone feedback):
 * - The connected view has no connection bar. The connected computer, switching, adding and disconnecting are a
 *   host link (`features/settings`) that this root creates once, publishes its state into, and hands to the App in
 *   the capabilities; the shared device entry draws it. The disconnected card stays the one actionable notice for a
 *   lost or failed connection. While a switch, connect or disconnect is in flight the connected view shows one
 *   status line above the App (the native bridge has no reconnecting state of its own).
 */

import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from 'react';
import {
  DomainError,
  TransportError,
  type DispatchState,
  type RequestDiagnostics,
} from '../../client';
import { Button, LoadingState } from '../../components/primitives';
import { browserQrCamera, type QrCamera } from '../../components/qr';
import type { PairedAccount } from '../../features/account';
import { createHostLinkStore, type HostLinkActions, type HostLinkPort } from '../../features/settings';
import type { GuiPage, GuiRoute } from '../../state/routes';
import { ThemeProvider } from '../theme';
import { createBackendConnection, onCatalogChange, superviseStream } from './connection';
import { PhoneSession, phoneStatusUnavailable } from './phone-session';
import { lostBinding, MacRemoteSession, validRemoteSnapshot } from './mac-remote-session';
import { isTerminalPairingError, pairingOutcome, type PhonePairingRound, usePhonePairingWait } from './phone-pairing-wait';
import { MacPairingLink, MobileScanPairing, defaultInstallationName, type ScannedPairing } from './mobile-pairing';
import type { BackendMethod, ManagedBackendConnection } from './types';

export interface MobileVersionMismatchInfo {
  readonly clientVersion: number;
  readonly daemonVersion: number;
  readonly upgradeSide: 'mobile' | 'daemon';
}

export interface MobileBridgeError {
  readonly code: string;
  readonly dispatch: DispatchState;
  readonly message: string;
  readonly data?: unknown;
  readonly revoked?: boolean;
  readonly versionMismatch?: MobileVersionMismatchInfo;
}

export interface MobileHostSummary {
  readonly targetHost: string;
  readonly label: string;
  readonly port: number;
  readonly active: boolean;
  readonly paired: boolean;
  readonly lastConnectedMs?: number;
}

export interface MobileBackendMethod extends BackendMethod {
  readonly mode?: 'server-stream';
}

export interface MobilePublicDescriptor {
  readonly interfaceVersion: 1;
  readonly driver: 'daemon';
  readonly phase: 'ready';
  readonly generation: string;
  readonly catalogDigest: string;
  readonly ownerScope: string;
  readonly ownerName?: string;
  readonly daemonVersion: string;
  readonly methods: readonly MobileBackendMethod[];
  readonly verifiedWrites: readonly string[];
  readonly capabilities?: readonly string[];
}

export interface MobileSkewNotice {
  readonly kind: string;
  readonly disabledMethods: readonly string[];
  readonly message: string;
}

export interface MobileReconcileSummary {
  readonly settledCount: number;
  readonly stillUnknownCount: number;
  readonly skippedUnsupportedCount: number;
}

export type MobileShellState =
  | {
    readonly status: 'unpaired';
    readonly hosts: readonly MobileHostSummary[];
    readonly notice?: string;
    readonly lastError?: MobileBridgeError;
  }
  | {
    readonly status: 'pairing_pending';
    readonly targetHost: string;
    readonly installationName: string;
    readonly expiresAtMs: number;
    readonly daemonVersion: string;
    readonly hosts: readonly MobileHostSummary[];
  }
  | {
    readonly status: 'connected';
    readonly targetHost: string;
    readonly hosts: readonly MobileHostSummary[];
    readonly descriptor: MobilePublicDescriptor;
    readonly bindingScope?: string;
    readonly skewNotice?: MobileSkewNotice;
    readonly lastReconcile?: MobileReconcileSummary;
  }
  | {
    readonly status: 'disconnected';
    readonly targetHost?: string;
    readonly hosts: readonly MobileHostSummary[];
    readonly error: MobileBridgeError;
    readonly versionMismatch?: MobileVersionMismatchInfo;
  };

function catalogIdentity({ descriptor, bindingScope }: Extract<MobileShellState, { status: 'connected' }>) {
  return JSON.stringify([descriptor.ownerScope, bindingScope, descriptor.generation]);
}

export interface MobileShellBridge {
  shellState(): Promise<MobileShellState>;
  importIntro(rawIntroJson: string, label?: string | null): Promise<MobileShellState>;
  startPairing(
    targetHost: string | null,
    secretOrShortCode: string,
    installationName: string,
  ): Promise<MobileShellState>;
  pollPairing(): Promise<MobileShellState>;
  connectHost(targetHost: string): Promise<MobileShellState>;
  switchHost(targetHost: string): Promise<MobileShellState>;
  disconnectHost(): Promise<MobileShellState>;
  invoke<TResult = unknown>(
    targetHost: string,
    generation: string,
    method: string,
    params: object,
  ): Promise<TResult>;
  streamOpen?(
    targetHost: string,
    generation: string,
    method: string,
    params: object,
  ): Promise<string>;
  streamRead?(streamId: string): Promise<Uint8Array | readonly number[] | null>;
  streamClose?(streamId: string): Promise<void>;
  suspend?(): Promise<void>;
}

export interface MobileTransportOptions {
  readonly bridge: MobileShellBridge;
  readonly macRemote?: boolean;
  readonly targetHost: string;
  readonly descriptor: MobilePublicDescriptor;
  readonly onRetire: (error: MobileBridgeError) => void;
  readonly onRefreshState: () => void;
  readonly isMethodAvailable: (method: string, params?: object) => boolean;
  readonly closePriorStreams?: () => void;
  readonly trackActiveStream?: (close: () => void) => () => void;
}

export interface MobileStreamTransport {
  invoke<TResult>(method: string, params?: object): Promise<TResult>;
  stream(
    method: 'daemon.subscribe',
    params: object,
    signal: AbortSignal,
    receive: (chunk: Uint8Array) => void,
    catalogDigest?: string,
  ): Promise<'disconnected' | 'refused'>;
}

export interface MobileCapabilitiesProjection {
  readonly pairedAccount: PairedAccount;
  readonly hostLink?: HostLinkPort;
}

export interface MobileConnectedRenderProps {
  readonly hostKey: string;
  readonly chatDrafts?: MacRemoteSession['drafts'];
  readonly connection: ManagedBackendConnection;
  readonly capabilities: MobileCapabilitiesProjection;
  readonly initialPage: GuiPage;
  readonly initialRoute?: GuiRoute;
  readonly onRouteChange?: (route: GuiRoute) => void;
  readonly onPageChange: (page: GuiPage) => void;
}

export interface MobileShellRootProps {
  readonly macRemote?: boolean;
  readonly bridge: MobileShellBridge;
  readonly brandMark?: string;
  readonly pollIntervalMs?: number;
  readonly renderConnected: (props: MobileConnectedRenderProps) => ReactNode;
  readonly camera?: QrCamera;
}

/** Return the frozen mobile shell bridge injected by Tauri mobile, or undefined on desktop/web. */
export function getMobileShellBridge(): MobileShellBridge | undefined {
  const host = globalThis as { readonly __MOBE_MOBILE_BRIDGE__?: MobileShellBridge };
  const candidate = host.__MOBE_MOBILE_BRIDGE__;
  if (
    candidate
    && typeof candidate.shellState === 'function'
    && typeof candidate.invoke === 'function'
  ) {
    return candidate;
  }
  return undefined;
}

/** What the phone adds to the shared assembly: the account of the handshake and the host link. */
export function createMobileCapabilities(descriptor: Pick<MobilePublicDescriptor, 'ownerScope' | 'ownerName'>,
  hostLink?: HostLinkPort): MobileCapabilitiesProjection {
  return Object.freeze({
    pairedAccount: Object.freeze({ owner: descriptor.ownerScope, name: descriptor.ownerName }),
    hostLink,
  });
}

function normalizeBridgeError(error: unknown): MobileBridgeError {
  if (error && typeof error === 'object') {
    const record = error as Partial<MobileBridgeError>;
    const dispatch: DispatchState =
      record.dispatch === 'dispatched' || record.dispatch === 'unknown'
        ? record.dispatch
        : 'not-dispatched';
    if (typeof record.code === 'string' && typeof record.message === 'string') {
      return {
        code: record.code,
        dispatch,
        message: record.message,
        ...(record.data === undefined ? {} : { data: record.data }),
        ...(record.revoked === undefined ? {} : { revoked: record.revoked }),
        ...(record.versionMismatch === undefined
          ? {}
          : { versionMismatch: record.versionMismatch }),
      };
    }
  }
  return {
    code: 'BRIDGE_ERROR',
    dispatch: 'not-dispatched',
    message: error instanceof Error ? error.message : '移动桥调用失败，请重试。',
  };
}

function toClientFailure(
  error: MobileBridgeError,
  method: string,
  catalogDigest: string,
  startedAt: number,
): Error {
  const diagnostics: RequestDiagnostics = {
    method,
    requestId: null,
    status: null,
    dispatch: error.dispatch,
    catalogDigest,
    attempts: 1,
    startedAt,
    durationMs: Math.max(0, Date.now() - startedAt),
  };
  if (error.dispatch === 'dispatched') {
    return new DomainError(error.code, error.message, error.data ?? null, diagnostics);
  }
  const kind = error.dispatch === 'unknown'
    ? 'timeout'
    : error.code === 'BACKEND_CONNECTION_RETIRED'
      ? 'configuration'
      : 'network';
  return new TransportError(kind, error.code, error.message, diagnostics);
}

function versionUpgradeHint(info: MobileVersionMismatchInfo): string {
  return info.upgradeSide === 'mobile'
    ? '请升级手机应用后再重新连接。'
    : '请升级目标电脑上的 mobe 服务端后再重新连接。';
}

const STREAM_REFUSED_CODES: ReadonlySet<string> = new Set([
  'VERSION_MISMATCH',
  'CATALOG_MISMATCH',
  'INVALID_ARGUMENT',
  'METHOD_NOT_FOUND',
  'METHOD_NOT_CALLABLE',
  'CONVERSATION_NOT_FOUND',
  'CONVERSATION_NOT_MEMBER',
  'SENDER_NOT_AUTHENTICATED',
  'PAIRING_REQUIRED',
  'INTRO_REQUIRED',
]);

export function normalizeMobileMethods(
  descriptor: MobilePublicDescriptor,
): readonly MobileBackendMethod[] {
  const allowsStream = descriptor.capabilities?.includes('server-stream') === true;
  return descriptor.methods.map((method) => {
    const base: MobileBackendMethod = {
      name: method.name,
      callable: method.callable,
      state: method.state,
      mutates: method.mutates,
    };
    if (allowsStream && !method.mutates && method.mode === 'server-stream') {
      return { ...base, mode: 'server-stream' as const };
    }
    return base;
  });
}

function normalizeShellState(next: MobileShellState): MobileShellState {
  if (next.status !== 'connected') return next;
  return {
    ...next,
    descriptor: {
      ...next.descriptor,
      methods: normalizeMobileMethods(next.descriptor),
    },
  };
}

const phoneVerificationRequest = Object.freeze({});

export function createMobileTransport({
  bridge,
  macRemote = false,
  targetHost,
  descriptor,
  onRetire,
  onRefreshState,
  isMethodAvailable,
  closePriorStreams,
  trackActiveStream,
}: MobileTransportOptions): MobileStreamTransport {
  // A missing bearer can refuse a stream before the controller changes its connected snapshot.
  const mustRetire = (error: MobileBridgeError) => error.code === 'BACKEND_CONNECTION_RETIRED'
    || (macRemote ? lostBinding(error) : error.revoked || error.code === 'CALLER_NOT_AUTHORIZED');
  return {
    async invoke<TResult>(method: string, params: object = {}): Promise<TResult> {
      const startedAt = Date.now();
      try {
        return await bridge.invoke<TResult>(
          targetHost,
          descriptor.generation,
          method,
          params,
        );
      } catch (rawError) {
        const bridgeError = normalizeBridgeError(rawError);
        const bridgeTransportFailure = bridgeError.code === 'HOST_BRIDGE_TRANSPORT_ERROR'
          && bridgeError.dispatch === 'not-dispatched';
        if (params === phoneVerificationRequest
          && (bridgeError.code === 'VERSION_MISMATCH' || bridgeError.code === 'METHOD_INCOMPATIBLE')) {
          onRetire(bridgeError.versionMismatch || lostBinding(bridgeError) ? bridgeError : phoneStatusUnavailable);
        } else if (
          mustRetire(bridgeError)
          || bridgeTransportFailure
          || bridgeError.code === 'IPC_TIMEOUT'
          || bridgeError.dispatch === 'unknown'
        ) {
          onRetire(bridgeError);
          onRefreshState();
        } else if (bridgeError.code === 'VERSION_MISMATCH') {
          onRefreshState();
        }
        throw toClientFailure(bridgeError, method, descriptor.catalogDigest, startedAt);
      }
    },
    async stream(
      method: 'daemon.subscribe',
      params: object,
      signal: AbortSignal,
      receive: (chunk: Uint8Array) => void,
      catalogDigest = descriptor.catalogDigest,
    ): Promise<'disconnected' | 'refused'> {
      if (
        typeof method !== 'string'
        || !method.trim()
        || !catalogDigest
        || catalogDigest !== descriptor.catalogDigest
        || signal.aborted
        || typeof bridge.streamOpen !== 'function'
        || typeof bridge.streamRead !== 'function'
        || typeof bridge.streamClose !== 'function'
      ) {
        return 'refused';
      }
      if (
        descriptor.capabilities !== undefined
        && !descriptor.capabilities.includes('server-stream')
      ) {
        return 'refused';
      }
      if (!isMethodAvailable(method, params)) {
        return 'refused';
      }
      closePriorStreams?.();
      let streamId: string | null = null;
      let locallyClosed = false;
      const closeStream = () => {
        locallyClosed = true;
        if (streamId === null) return;
        const closingId = streamId;
        streamId = null;
        void bridge.streamClose?.(closingId).catch(() => {});
      };
      const untrack = trackActiveStream?.(closeStream);
      signal.addEventListener('abort', closeStream, { once: true });
      try {
        const openedId = await bridge.streamOpen(
          targetHost,
          descriptor.generation,
          method,
          params,
        );
        if (locallyClosed || signal.aborted) {
          void bridge.streamClose(openedId).catch(() => {});
          return 'disconnected';
        }
        streamId = openedId;
        while (!locallyClosed && !signal.aborted && streamId !== null) {
          const chunk = await bridge.streamRead(streamId);
          if (chunk === null || locallyClosed || signal.aborted) break;
          const bytes = chunk instanceof Uint8Array ? chunk : new Uint8Array(chunk);
          if (bytes.length === 0) break;
          receive(bytes);
        }
        return 'disconnected';
      } catch (rawError) {
        const bridgeError = normalizeBridgeError(rawError);
        if (mustRetire(bridgeError)) {
          onRetire(bridgeError);
          onRefreshState();
          return 'refused';
        }
        if (STREAM_REFUSED_CODES.has(bridgeError.code)) {
          if (bridgeError.code === 'VERSION_MISMATCH' || bridgeError.code === 'CATALOG_MISMATCH') {
            onRefreshState();
          }
          return 'refused';
        }
        return 'disconnected';
      } finally {
        signal.removeEventListener('abort', closeStream);
        untrack?.();
        closeStream();
      }
    },
  };
}

export function MobileShellRoot({
  bridge,
  brandMark,
  pollIntervalMs = 1500,
  renderConnected,
  camera,
  macRemote = false,
}: MobileShellRootProps) {
  const remote = useMemo(() => macRemote ? new MacRemoteSession() : undefined, [bridge, macRemote]);
  const phone = useMemo(() => macRemote ? undefined : new PhoneSession(), [bridge, macRemote]);
  const qrCamera = useMemo(() => camera ?? browserQrCamera(), [camera]);
  const [snapshot, setState] = useState<MobileShellState | null>(null);
  const state = remote && remote.current !== snapshot ? null : snapshot;
  const [busy, setBusy] = useState(false);
  const [pendingNotice, setPendingNotice] = useState<string | null>(null);
  const [formError, setFormError] = useState<MobileBridgeError | null>(null);
  const [showPairingForm, setShowPairingForm] = useState(false);
  const [introText, setIntroText] = useState('');
  const [hostLabel, setHostLabel] = useState('');
  const [selectedHost, setSelectedHost] = useState('');
  const [importedLabels, setImportedLabels] = useState<ReadonlyMap<string, string>>(() => new Map());
  const pairingTargets = new Map(state?.hosts.map(host => [host.targetHost, host.label]));
  for (const [target, label] of importedLabels) pairingTargets.set(target, label);
  const pairingTarget = pairingTargets.has(selectedHost) ? selectedHost : pairingTargets.keys().next().value;
  const [pairingCode, setPairingCode] = useState('');
  const defaultName = remote ? 'Mac' : defaultInstallationName(globalThis.navigator?.userAgent ?? '');
  const [installName, setInstallName] = useState(defaultName);
  const lastPageRef = useRef<GuiPage>('chat');
  const activeConnectionRef = useRef<ManagedBackendConnection | null>(null);
  const recoveringRef = useRef<ManagedBackendConnection | null>(null);
  const needsHandshakeRef = useRef(false);
  const retiredCatalogs = useRef(new Map<string, string>());
  const retiringPhoneRef = useRef<ManagedBackendConnection | null>(null);
  const phoneOperationRef = useRef<{
    round?: PhonePairingRound;
    discardedPoll?: boolean;
    refresh?: symbol;
    queuedConnect?: symbol;
  }>({});
  const beginPhoneOperation = () => {
    const operation = {};
    phoneOperationRef.current = operation;
    return () => phoneOperationRef.current === operation;
  };
  const activeStreamsRef = useRef<Set<() => void>>(new Set());
  const hostActionsRef = useRef<HostLinkActions | null>(null);
  const hostState = remote ? state : null;
  const hostLink = useMemo(() => {
    const inactive = { switchTo: () => {}, addComputer: () => {}, disconnect: () => {} };
    return createHostLinkStore(() => remote && remote.current !== hostState
      ? inactive : hostActionsRef.current ?? inactive);
  }, [remote, hostState]);

  const closeActiveStreams = useCallback(() => {
    for (const close of [...activeStreamsRef.current]) {
      close();
    }
    activeStreamsRef.current.clear();
  }, []);

  const retireActiveConnection = useCallback(() => {
    retiringPhoneRef.current = null;
    recoveringRef.current = null;
    closeActiveStreams();
    if (activeConnectionRef.current) {
      activeConnectionRef.current.retire();
      activeConnectionRef.current = null;
    }
  }, [closeActiveStreams]);

  const togglePairingPage = useCallback((open: boolean) => {
    if (open) phoneOperationRef.current.queuedConnect = undefined;
    setFormError(null);
    setShowPairingForm(open);
  }, []);

  const updatePhoneHosts = (next: MobileShellState) => {
    if (phone?.needsVerification && next.status === 'connected' && !phone.matches(next)) {
      phone.drafts?.store.retire(true);
      phone.route = undefined;
    }
    const { hosts } = next;
    setImportedLabels(previous => {
      const labels = new Map(previous);
      for (const host of hosts) labels.set(host.targetHost, host.label);
      return labels;
    });
  };

  const failClosed = useCallback(() => {
    remote?.leave();
    retireActiveConnection();
    lastPageRef.current = 'chat';
    setBusy(false);
    setPendingNotice(null);
    setState(null);
    setFormError({ code: 'REMOTE_UNAVAILABLE', dispatch: 'not-dispatched', message: '无法核实远程连接，请关闭此窗口后重新打开。' });
  }, [remote, retireActiveConnection]);

  const applyShellState = useCallback(
    (rawNext: MobileShellState, keepPairingPage = false, expected?: string) => {
      if (remote && !validRemoteSnapshot(rawNext)) {
        failClosed();
        return false;
      }
      if (rawNext.status === 'connected') {
        if (!expected && (needsHandshakeRef.current || recoveringRef.current)) return false;
        if (retiredCatalogs.current.get(rawNext.targetHost) === catalogIdentity(rawNext)) return false;
        if (expected && (rawNext.targetHost !== expected || !rawNext.descriptor.generation?.trim()
          || !Array.isArray(rawNext.descriptor.verifiedWrites)
          || !rawNext.hosts.some(host => host.targetHost === expected && host.active && host.paired))) {
          if (remote) failClosed();
          return false;
        }
      }
      const next = phone && rawNext.status === 'disconnected' ? { ...rawNext } : normalizeShellState(rawNext);
      if (remote) {
        if (!expected && next.status === 'connected' && JSON.stringify(next) === JSON.stringify(remote.current)) return true;
        const result = remote.accept(next, expected);
        if (result === 'invalid') {
          failClosed();
          return false;
        }
        if (result === 'reset') lastPageRef.current = 'chat';
      } else if (next.status === 'pairing_pending') {
        const operation = phoneOperationRef.current;
        if (expected && expected !== next.targetHost) return false;
        const { targetHost } = next;
        if (operation.round && operation.round.targetHost !== targetHost) return false;
        operation.round ??= {
          targetHost,
          current: () => {
            const waiting = phone?.current;
            if (operation === phoneOperationRef.current && waiting?.status === 'pairing_pending'
              && waiting.targetHost === targetHost) return waiting;
          },
          beginRescan: discardingPoll => {
            operation.refresh = undefined;
            if (discardingPoll) operation.discardedPoll = true;
          },
        };
        operation.refresh = undefined;
      } else if (phoneOperationRef.current.round) {
        phoneOperationRef.current = {};
        setBusy(false);
        if (next.status === 'unpaired' && isTerminalPairingError(next.lastError)) togglePairingPage(true);
      }
      phone?.accept(next);
      if (remote || recoveringRef.current || next.status !== 'connected') retireActiveConnection();
      if (next.status === 'connected') {
        retiredCatalogs.current.delete(next.targetHost);
        needsHandshakeRef.current = false;
      }
      setState(next);
      if (next.status === 'pairing_pending') {
        setPendingNotice(null);
        setShowPairingForm(false);
      }
      if (next.status === 'connected' && !keepPairingPage) togglePairingPage(false);
      return true;
    }, [failClosed, phone, remote, retireActiveConnection, togglePairingPage],
  );

  const refreshState = useCallback(async (wake = false, expected?: string, retired?: ManagedBackendConnection) => {
    if (recoveringRef.current || (wake && (needsHandshakeRef.current || !remote?.canWake()))) return;
    const owner = activeConnectionRef.current;
    const source = phone?.current;
    const ticket = remote?.begin(!wake);
    if (remote && !ticket) return;
    const operation = phoneOperationRef.current;
    const refresh = Symbol();
    if (!retired) operation.refresh = refresh;
    const current = () => ticket ? ticket.current()
      : retired ? retiringPhoneRef.current === retired
      : owner === activeConnectionRef.current && operation === phoneOperationRef.current && operation.refresh === refresh
        && (source?.status !== 'connected' || phone?.current === source);
    let request: Promise<MobileShellState> | undefined;
    try {
      request = bridge.shellState();
      if (phone?.current?.status === 'disconnected') phone.refreshing = request;
      const next = await request;
      if (!current()) return;
      if (phone && next.status === 'connected') {
        if (operation.discardedPoll) return;
        if (phone.needsVerification && !phone.matches(next)) {
          applyShellState({ status: 'unpaired', hosts: next.hosts });
          return;
        }
        if (retired || needsHandshakeRef.current || phone.current?.status === 'disconnected') return;
      }
      if (retired && next.status !== 'unpaired' && next.status !== 'disconnected') return;
      if (phone && expected && next.status === 'disconnected' && next.targetHost && next.targetHost !== expected) return;
      if (phone?.needsVerification && next.status === 'disconnected' && next.targetHost === expected
        && next.hosts.some(host => host.targetHost === expected && host.paired)
        && !next.versionMismatch && !next.error.versionMismatch && !lostBinding(next.error)
        && ['IPC_TIMEOUT', 'HOST_BRIDGE_TRANSPORT_ERROR', 'BACKEND_CONNECTION_RETIRED'].includes(next.error.code)) {
        applyShellState({ ...next, error: phoneStatusUnavailable });
        return;
      }
      if (!applyShellState(next, false, phone ? expected : undefined)) return;
      if (wake && remote?.canReconnect(next)) {
        setBusy(true);
        try {
          const connected = await bridge.connectHost(next.targetHost);
          if (ticket?.current()) applyShellState(connected, false, next.targetHost);
        } catch (error) {
          if (!ticket?.current()) return;
          if (lostBinding(normalizeBridgeError(error))) remote.stop(true);
          const latest = await bridge.shellState();
          if (ticket.current()) applyShellState(latest);
        } finally {
          if (ticket?.current()) setBusy(false);
        }
      }
    } catch (error) {
      if (!current()) return;
      if (remote) failClosed();
      else if (!retired) setFormError(normalizeBridgeError(error));
    } finally {
      if (phone && phone.refreshing === request) phone.refreshing = undefined;
      if (retired && retiringPhoneRef.current === retired) retiringPhoneRef.current = null;
      ticket?.finish();
    }
  }, [applyShellState, bridge, failClosed, phone, remote]);

  const catalogFailure = useCallback((previous: { targetHost: string; hosts: readonly MobileHostSummary[] }, error: MobileBridgeError) => {
    needsHandshakeRef.current = true;
    const { targetHost } = previous;
    const revoked = lostBinding(error);
    const hosts = previous.hosts.map(host => ({
      ...host, active: false, paired: host.paired && !(host.targetHost === targetHost && revoked),
    }));
    if (revoked) remote?.leave();
    setPendingNotice(null);
    applyShellState(revoked ? { status: 'unpaired', hosts, lastError: error }
      : { status: 'disconnected', targetHost, hosts, error });
  }, [applyShellState, remote]);

  useLayoutEffect(() => {
    needsHandshakeRef.current = false;
    retiredCatalogs.current.clear();
    setImportedLabels(new Map());
    setSelectedHost('');
    void refreshState();
    return () => {
      phoneOperationRef.current = {};
      hostActionsRef.current = null;
      remote?.leave();
      phone?.leave();
      retireActiveConnection();
    };
  }, [phone, refreshState, remote, retireActiveConnection]);

  useEffect(() => {
    const onHide = () => {
      closeActiveStreams();
      void bridge.suspend?.().catch(() => {});
    };
    const onWake = () => { if (remote) void refreshState(true); };
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') onHide();
      else onWake();
    };
    document.addEventListener('visibilitychange', onVisibility);
    globalThis.addEventListener('pagehide', onHide);
    globalThis.addEventListener('pageshow', onWake);
    return () => {
      document.removeEventListener('visibilitychange', onVisibility);
      globalThis.removeEventListener('pagehide', onHide);
      globalThis.removeEventListener('pageshow', onWake);
    };
  }, [bridge, closeActiveStreams, refreshState, remote]);

  // One check per loss. Further attempts require a foreground event or an explicit reconnect.
  const retryTarget = remote && state && !showPairingForm && remote.canReconnect(state) ? state.targetHost : null;
  useEffect(() => {
    if (!retryTarget) return;
    const timer = globalThis.setTimeout(() => {
      if (document.visibilityState !== 'hidden') void refreshState(true);
    }, 3000);
    return () => globalThis.clearTimeout(timer);
  }, [refreshState, retryTarget]);

  const waiting = phone && state?.status === 'pairing_pending' ? state : undefined;
  const phoneWait = usePhonePairingWait(
    bridge, waiting && phoneOperationRef.current.round, waiting?.expiresAtMs, pollIntervalMs,
    applyShellState, refreshState, togglePairingPage, setFormError, normalizeBridgeError,
  );

  const pollPairing = useCallback(async (manual: boolean, cancelled: () => boolean) => {
    const ticket = remote?.begin();
    if (remote && !ticket) return;
    const stale = () => cancelled() || (ticket && !ticket.current());
    if (manual) { setBusy(true); setFormError(null); }
    try {
      const next = await bridge.pollPairing();
      if (!stale()) applyShellState(next);
    } catch (error) {
      if (!stale()) {
        setFormError(normalizeBridgeError(error));
        if (manual) setBusy(false);
        void refreshState();
      }
    } finally {
      if (manual && !stale()) setBusy(false);
      ticket?.finish();
    }
  }, [applyShellState, bridge, refreshState, remote]);

  useEffect(() => {
    if (!remote || state?.status !== 'pairing_pending') return;
    let cancelled = false;
    const timer = globalThis.setInterval(() => {
      void pollPairing(false, () => cancelled);
    }, pollIntervalMs);
    return () => {
      cancelled = true;
      globalThis.clearInterval(timer);
    };
  }, [pollIntervalMs, pollPairing, remote, state?.status]);

  const connectedBinding = useMemo(() => {
    if (state?.status !== 'connected') return null;
    const { targetHost, descriptor } = state;
    const connection = createBackendConnection(
      createMobileTransport({
        bridge,
        macRemote,
        targetHost,
        descriptor,
        onRetire: error => {
          if (recoveringRef.current === connection && lostBinding(error)) return catalogFailure(state, error);
          if (activeConnectionRef.current !== connection || (remote && remote.current !== state)) return;
          if (phone) {
            if (phone.current !== state) return;
            needsHandshakeRef.current = true;
            applyShellState({ status: 'disconnected', targetHost, hosts: state.hosts, error });
            retiringPhoneRef.current = connection;
            void refreshState(false, targetHost, connection);
            return;
          }
          if (remote) {
            remote.retire(error);
            setState(null);
            void refreshState();
          }
          closeActiveStreams();
          connection.retire();
        },
        onRefreshState: () => {
          if ((phone?.current === state || remote?.current === state) && activeConnectionRef.current === connection) {
            void refreshState(false, targetHost);
          }
        },
        isMethodAvailable: (method, params) => connection.methodAccess(method, params).available,
        closePriorStreams: closeActiveStreams,
        trackActiveStream: (close) => {
          activeStreamsRef.current.add(close);
          return () => {
            activeStreamsRef.current.delete(close);
          };
        },
      }),
      {
        interfaceVersion: descriptor.interfaceVersion,
        driver: descriptor.driver,
        phase: descriptor.phase,
        generation: remote?.viewKey ?? descriptor.generation,
        catalogDigest: descriptor.catalogDigest,
        principalActor: descriptor.ownerScope,
        methods: descriptor.methods,
        verifiedWrites: descriptor.verifiedWrites,
      },
    );
    const capabilities = createMobileCapabilities(descriptor, hostLink);
    return {
      hostKey: remote?.viewKey ?? `${targetHost}:${descriptor.generation}`,
      connection,
      capabilities,
    };
  }, [applyShellState, bridge, catalogFailure, closeActiveStreams, hostLink, macRemote, phone, refreshState, remote, state]);

  useLayoutEffect(() => {
    const previous = activeConnectionRef.current;
    const connection = connectedBinding?.connection ?? null;
    if (previous && previous !== connection) previous.retire();
    activeConnectionRef.current = connection;
    if (!connection || state?.status !== 'connected') return;
    const { targetHost, descriptor, bindingScope } = state;
    return onCatalogChange(connection, async () => {
      const ownsSnapshot = () => phone ? phone.current === state : remote?.current === state;
      if (activeConnectionRef.current !== connection || !ownsSnapshot()) return;
      const ticket = remote?.begin(true);
      const current = () => recoveringRef.current === connection && ownsSnapshot() && (!ticket || ticket.current());
      retireActiveConnection();
      recoveringRef.current = connection;
      retiredCatalogs.current.set(targetHost, catalogIdentity(state));
      phone?.drafts?.store.suspend();
      needsHandshakeRef.current = true;
      setPendingNotice('正在重新连接…');
      try {
        const next = await bridge.connectHost(targetHost);
        if (!current()) return;
        setPendingNotice(null);
        if (remote && !validRemoteSnapshot(next)) return failClosed();
        if (next.status === 'disconnected' && next.targetHost === targetHost) {
          return catalogFailure({ targetHost, hosts: next.hosts }, {
            ...next.error, versionMismatch: next.versionMismatch ?? next.error.versionMismatch,
          });
        }
        if (next.status === 'unpaired') return catalogFailure({ targetHost, hosts: next.hosts }, {
          code: 'PAIRING_REQUIRED', dispatch: 'not-dispatched', message: '请重新配对目标电脑。', ...next.lastError, revoked: true,
        });
        if (next.status === 'connected' && next.bindingScope === bindingScope
          && next.descriptor.ownerScope === descriptor.ownerScope && applyShellState(next, true, targetHost)) return;
        if (remote) return failClosed();
        if (bindingScope && !phone?.matches(next)) phone?.leave();
        return catalogFailure(state, {
          code: 'BACKEND_CONNECTION_RETIRED', dispatch: 'not-dispatched', message: '无法核实连接，请重新连接。',
        });
      } catch (error) {
        if (current()) catalogFailure(state, normalizeBridgeError(error));
      } finally {
        ticket?.finish();
      }
    });
  }, [applyShellState, bridge, catalogFailure, connectedBinding, failClosed, phone, remote, retireActiveConnection, state]);

  const rememberPage = useCallback((page: GuiPage) => {
    if (!remote || remote.current === state) lastPageRef.current = page;
  }, [remote, state]);

  const handleImportIntro = async (event: FormEvent) => {
    event.preventDefault();
    const current = beginPhoneOperation();
    setBusy(true);
    setFormError(null);
    try {
      const next = await bridge.importIntro(introText.trim(), hostLabel.trim() || null);
      if (!current()) return;
      setIntroText('');
      setHostLabel('');
      updatePhoneHosts(next);
    } catch (error) {
      if (current()) setFormError(normalizeBridgeError(error));
    } finally {
      if (current()) setBusy(false);
    }
  };

  const showPairingFailure = (error: unknown, expected?: string) => {
    const normalized = normalizeBridgeError(error);
    if (phone && expected && normalized.versionMismatch && needsHandshakeRef.current
      && !recoveringRef.current && !retiringPhoneRef.current) {
      togglePairingPage(false);
      applyShellState({ status: 'disconnected', targetHost: expected, hosts: state?.hosts ?? [], error: normalized });
      return;
    }
    setFormError(normalized);
    if (normalized.versionMismatch && !needsHandshakeRef.current) {
      setShowPairingForm(false);
      void refreshState(false, expected);
    }
  };

  const acceptPairingStart = (next: MobileShellState, expected?: string) => {
    if (remote && next.status !== 'pairing_pending') return failClosed();
    if (next.status !== 'connected' && applyShellState(next, false, expected)) return;
    if (remote) return;
    const error = { code: 'BACKEND_CONNECTION_RETIRED', dispatch: 'not-dispatched', message: '无法核实配对目标，请重新配对。' } as const;
    if (expected) catalogFailure({ targetHost: expected, hosts: state?.hosts ?? [] }, error);
    setFormError(error);
  };

  const handleStartPairing = async (event: FormEvent) => {
    event.preventDefault();
    const current = beginPhoneOperation();
    setBusy(true);
    setFormError(null);
    try {
      const next = await bridge.startPairing(
        pairingTarget || null,
        pairingCode.trim(),
        installName.trim() || defaultName,
      );
      if (!current()) return;
      setPairingCode('');
      acceptPairingStart(next, pairingTarget);
    } catch (error) {
      if (current()) showPairingFailure(error, pairingTarget);
    } finally {
      if (current()) setBusy(false);
    }
  };

  const handleScanned = async (scanned: ScannedPairing) => {
    const ticket = remote?.begin();
    if (remote && !ticket) return;
    const current = ticket?.current ?? beginPhoneOperation();
    setBusy(true);
    setFormError(null);
    try {
      if (remote && !remote.startPairing(scanned.targetHost)) {
        setFormError({ code: 'REMOTE_HOST_CONFLICT', dispatch: 'not-dispatched', message: '目标电脑不一致。' });
        return;
      }
      const imported = await bridge.importIntro(scanned.introCode, null);
      if (!current()) return;
      if (remote) {
        if (imported.status !== 'unpaired' && imported.status !== 'disconnected') return failClosed();
        if (!applyShellState(imported, true, scanned.targetHost)) return;
      } else updatePhoneHosts(imported);
      if (!current()) return;
      const next = await bridge.startPairing(scanned.targetHost, scanned.pairingCode, installName.trim() || defaultName);
      if (!current()) return;
      acceptPairingStart(next, scanned.targetHost);
    } catch (error) {
      if (current()) {
        setBusy(false);
        showPairingFailure(error, scanned.targetHost);
      }
    } finally {
      if (current()) setBusy(false);
      ticket?.finish();
    }
  };

  const handleConnectOrSwitch = useCallback(async (targetHost: string, isSwitch: boolean, automatic = false) => {
    if (remote && (isSwitch || !state?.hosts.some(host => host.targetHost === targetHost && host.paired))) return;
    if (recoveringRef.current && state?.status === 'connected' && state.targetHost === targetHost) return;
    if (!isSwitch && phone?.refreshing && state?.status === 'disconnected') {
      const operation = phoneOperationRef.current;
      if (automatic && operation.queuedConnect) return;
      const intent = operation.queuedConnect = Symbol();
      await phone.refreshing.catch(() => {});
      if (operation !== phoneOperationRef.current || operation.queuedConnect !== intent) return;
      operation.queuedConnect = undefined;
      if (phone.current?.status !== 'disconnected' || phone.current.targetHost !== state.targetHost
        || !phone.current.hosts.some(host => host.targetHost === targetHost && host.paired)
        || document.visibilityState === 'hidden') return;
    }
    if (automatic && (phone?.retry?.target !== targetHost || document.visibilityState === 'hidden')) return;
    const ticket = remote?.begin() ?? phone?.begin();
    if (!ticket) return;
    if (phone) {
      beginPhoneOperation();
      phone.refreshing = undefined;
      if (isSwitch) phone.drafts?.store.retire(true);
    }
    const hosts = phone?.current?.hosts ?? state?.hosts ?? [];
    const label = hosts.find(host => host.targetHost === targetHost)?.label || targetHost;
    const showConnectionError = (error: MobileBridgeError) => {
      if (phone && showPairingForm) setFormError({ ...error, message: `${label}：${error.message}` });
    };
    setBusy(true);
    setPendingNotice(isSwitch ? `正在切换到 ${label}…` : `正在连接 ${label}…`);
    setFormError(null);
    retireActiveConnection();
    try {
      const next = isSwitch ? await bridge.switchHost(targetHost) : await bridge.connectHost(targetHost);
      if (!ticket.current()) return;
      if (phone && next.status === 'connected' && ((!isSwitch && next.targetHost !== targetHost)
        || (automatic && !phone.matches(next)))) {
        applyShellState({ status: 'unpaired', hosts: next.hosts });
        togglePairingPage(true);
        setFormError({ code: 'PAIRING_REQUIRED', dispatch: 'not-dispatched', message: '电脑或账号已变化，请重新核对配对。' });
        await bridge.disconnectHost().catch(() => {});
        return;
      }
      if (next.status === 'disconnected') {
        phone?.backoff();
        if (!next.targetHost || next.targetHost === targetHost) showConnectionError(next.error);
      }
      if ((phone && next.status === 'disconnected' && next.targetHost && next.targetHost !== targetHost)
        || !applyShellState(next, false, targetHost)) {
        if (phone) {
          if (automatic && next.status === 'connected') phone.backoff();
          const failure = { code: 'BACKEND_CONNECTION_RETIRED', dispatch: 'not-dispatched', message: '无法核实目标电脑，请重新连接。' } as const;
          showConnectionError(failure);
          catalogFailure({ targetHost, hosts }, failure);
        }
      }
    } catch (error) {
      if (ticket.current()) {
        const failure = normalizeBridgeError(error);
        if (lostBinding(failure)) remote?.stop(true);
        if (phone) {
          showConnectionError(failure);
          if (lostBinding(failure)) {
            applyShellState({ status: 'disconnected', targetHost, hosts, error: failure });
            return;
          }
          phone.backoff();
          applyShellState({ status: 'disconnected', targetHost, hosts, error: failure });
          if (!needsHandshakeRef.current) void refreshState(false, targetHost);
          return;
        }
        setFormError(failure);
        setBusy(false);
        setPendingNotice(null);
        void refreshState();
      }
    } finally {
      if (ticket.current()) {
        setBusy(false);
        setPendingNotice(null);
      }
      ticket.finish();
    }
  }, [applyShellState, bridge, catalogFailure, phone, refreshState, remote, retireActiveConnection, showPairingForm, state, togglePairingPage]);

  useLayoutEffect(() => {
    if (!phone || busy || showPairingForm || phone.current !== state) return;
    const connection = connectedBinding?.connection;
    let reading: Promise<boolean> | undefined;
    const check = () => {
      const current = () => activeConnectionRef.current === connection && phone.current === state;
      if (!connection || state?.status !== 'connected' || !current() || document.visibilityState === 'hidden') {
        return Promise.resolve(false);
      }
      if (!reading) {
        const unavailable = (error: MobileBridgeError) => {
          if (current() && state.bindingScope) {
            applyShellState({ status: 'disconnected', targetHost: state.targetHost, hosts: state.hosts, error });
          }
          return false;
        };
        if (state.bindingScope && !connection.methodAccess('daemon.status', {}).available) {
          unavailable(phoneStatusUnavailable);
          retiringPhoneRef.current = connection;
          void refreshState(false, state.targetHost, connection);
          return Promise.resolve(false);
        }
        const request = state.bindingScope ? phoneVerificationRequest : {};
        reading = connection.client.daemon.status(request).then(async status => {
          if (!current() || typeof status.running !== 'boolean') return false;
          if (!status.running) return unavailable({
            code: 'HOST_BRIDGE_TRANSPORT_ERROR', dispatch: 'not-dispatched', message: '未能核实电脑状态，请重新连接。',
          });
          const latest = await bridge.shellState();
          if (!current()) return false;
          if (latest.status === 'connected') {
            const legacy = !state.bindingScope && !latest.bindingScope && latest.targetHost === state.targetHost
              && latest.descriptor.ownerScope === state.descriptor.ownerScope;
            if (!legacy && !phone.matches(latest)) {
              applyShellState({ status: 'unpaired', hosts: latest.hosts });
              return false;
            }
            const descriptor = { ...latest.descriptor, methods: normalizeMobileMethods(latest.descriptor) };
            if (JSON.stringify(descriptor) === JSON.stringify(state.descriptor)) return true;
          }
          applyShellState(latest);
          return false;
        }).catch(error => unavailable(normalizeBridgeError(error))).finally(() => { reading = undefined; });
      }
      return reading;
    };
    const wake = () => {
      if (document.visibilityState === 'hidden' || phone.current !== state) return;
      const retry = phone.retry;
      if (retry) void handleConnectOrSwitch(retry.target, false, true);
      else if (connection) void check();
    };
    const retry = phone.retry;
    const timer = retry ? globalThis.setTimeout(wake, retry.delay) : undefined;
    const stop = connection && superviseStream(connection, check);
    globalThis.addEventListener('pageshow', wake);
    document.addEventListener('visibilitychange', wake);
    return () => {
      stop?.();
      globalThis.clearTimeout(timer);
      globalThis.removeEventListener('pageshow', wake);
      document.removeEventListener('visibilitychange', wake);
    };
  }, [applyShellState, bridge, busy, connectedBinding, handleConnectOrSwitch, phone, refreshState, showPairingForm, state]);

  const handleDisconnect = async () => {
    if (remote && (remote.current !== state || state?.status !== 'connected')) return;
    remote?.leave();
    remote?.stop(false);
    phone?.leave();
    if (phone) {
      beginPhoneOperation();
      needsHandshakeRef.current = true;
      setState({ status: 'unpaired', hosts: state?.hosts ?? [] });
      togglePairingPage(true);
    }
    const ticket = remote?.begin() ?? phone?.begin();
    setBusy(true);
    setPendingNotice('正在断开连接…');
    setFormError(null);
    retireActiveConnection();
    try {
      const next = await bridge.disconnectHost();
      if (ticket && !ticket.current()) return;
      if (next.status === 'connected' || next.status === 'pairing_pending') {
        if (remote) failClosed();
        else setFormError({ code: 'DISCONNECT_UNKNOWN', dispatch: 'unknown', message: '未能核实断开状态，请重新连接后检查。' });
        return;
      }
      applyShellState(next, !!phone);
      if (phone) togglePairingPage(true);
    } catch (error) {
      if (ticket && !ticket.current()) return;
      if (remote) failClosed();
      else setFormError(normalizeBridgeError(error));
    } finally {
      if (!ticket || ticket.current()) {
        setBusy(false);
        setPendingNotice(null);
      }
      ticket?.finish();
    }
  };

  useEffect(() => {
    hostActionsRef.current = {
      switchTo: (targetHost) => { void handleConnectOrSwitch(targetHost, true); },
      addComputer: () => { if (!remote) togglePairingPage(true); },
      disconnect: () => { void handleDisconnect(); },
    };
  });

  useEffect(() => {
    if (state?.status !== 'connected') {
      hostLink.publish(null);
      return;
    }
    const label = (host: MobileHostSummary) => host.label || host.targetHost;
    const current = state.hosts.find((host) => host.targetHost === state.targetHost);
    hostLink.publish({
      current: { targetHost: state.targetHost, label: current ? label(current) : state.targetHost },
      ...(remote ? { singleTarget: true } : {}),
      others: state.hosts
        .filter((host) => host.paired && host.targetHost !== state.targetHost)
        .map((host) => ({ targetHost: host.targetHost, label: label(host) })),
      busy,
    });
  }, [busy, hostLink, remote, state]);

  if (remote && !state && formError) {
    return <main role="alert" className="app app-first-run bootstrap-page">无法核实远程连接，请关闭此窗口后重新打开。</main>;
  }
  if (state === null || (remote && state !== remote.current)) {
    return (
      <main className="app app-first-run bootstrap-page bootstrap-transition">
        <section className="bootstrap-card bootstrap-transition__card" data-page="mobile-loading">
          {brandMark && <img className="bootstrap-card__mark" src={brandMark} alt="mobe" />}
          <LoadingState title={remote ? pendingNotice ?? '正在读取远程连接状态' : '正在读取移动连接状态'} className="bootstrap-transition__status" />
        </section>
      </main>
    );
  }

  if (state.status === 'connected' && connectedBinding && !showPairingForm) {
    return (
      <div className="mobile-shell" data-mobile-shell="connected">
        {remote && (
          <div className="mobile-shell__pending" role="status" aria-label="远程电脑">
            远程电脑 · <bdi>{state.targetHost}</bdi>
            {state.lastReconcile && (
              <> · 已核实 {state.lastReconcile.settledCount} 项，{state.lastReconcile.stillUnknownCount} 项结果未知，
                {state.lastReconcile.skippedUnsupportedCount} 项已跳过核对</>
            )}
          </div>
        )}
        {pendingNotice && (
          <div className="mobile-shell__pending" role="status" aria-label="电脑连接">{pendingNotice}</div>
        )}
        {state.skewNotice && (
          <div className="mobile-shell__skew" role="status" data-mobile-skew="true">
            {state.skewNotice.message}
          </div>
        )}
        <div className="mobile-shell__content">
          {(!phone || !pendingNotice) && renderConnected({
            hostKey: connectedBinding.hostKey,
            connection: connectedBinding.connection,
            capabilities: connectedBinding.capabilities,
            chatDrafts: remote?.drafts ?? phone?.drafts,
            initialRoute: phone?.route,
            onRouteChange: route => { if (!recoveringRef.current) phone?.remember(state, route); },
            initialPage: lastPageRef.current,
            onPageChange: rememberPage,
          })}
        </div>
      </div>
    );
  }

  if (state.status === 'pairing_pending') {
    return (
      <main className="app app-first-run bootstrap-page">
        <section className="bootstrap-card mobile-shell__card" data-page="mobile-pairing-pending">
          {brandMark && <img className="bootstrap-card__mark" src={brandMark} alt="mobe" />}
          <h1 className="bootstrap-card__title">等待目标电脑确认</h1>
          <p className="bootstrap-card__body">
            请在{remote ? '远程' : '目标'}电脑 <code>{state.targetHost}</code> 上确认设备“{state.installationName}”的配对请求。
          </p>
          {!remote && phoneWait.expired
            ? <p className="mobile-shell__error" role="alert">配对码已过期。请在电脑上重新生成二维码，再扫码。</p>
            : <LoadingState title="正在轮询配对确认状态" />}
          <p className="bootstrap-card__code">
            目标电脑服务端版本：{state.daemonVersion} · 截止时间戳：{state.expiresAtMs}
          </p>
          {formError && (remote || !phoneWait.expired) && (
            <p className="mobile-shell__error" role="alert">
              {remote ? '远程连接失败，请重试。' : pairingOutcome(formError) ?? `暂时无法确认配对结果。${formError.message}`}
            </p>
          )}
          <div className="mobile-shell__form-actions">
            {(remote || !phoneWait.expired) && (
              <Button variant="primary" disabled={busy || phoneWait.leaving || phoneWait.checking}
                onClick={() => void (remote ? pollPairing(true, () => false) : phoneWait.check(true))}>
                立即检查状态
              </Button>
            )}
            {!remote && (
              <Button variant="secondary" disabled={phoneWait.leaving} onClick={() => void phoneWait.rescan()}>
                重新扫码
              </Button>
            )}
          </div>
        </section>
      </main>
    );
  }

  if (state.status === 'disconnected' && !showPairingForm) {
    const mismatch = state.versionMismatch ?? state.error.versionMismatch;
    const targetRecord = state.hosts.find((host) => host.targetHost === state.targetHost);
    return (
      <main className="app app-first-run bootstrap-page mobile-shell__offline">
        <section className="bootstrap-card mobile-shell__card" data-page="mobile-disconnected">
          {brandMark && <img className="bootstrap-card__mark" src={brandMark} alt="mobe" />}
          <h1 className="bootstrap-card__title">
            {mismatch ? '协议主版本不兼容' : phone?.needsVerification ? '需要重新核实配对' : '尚未连接到目标电脑'}
          </h1>
          <p className="bootstrap-card__body" role="alert">
            {phone && targetRecord && <span>电脑 <bdi>{targetRecord.label || targetRecord.targetHost}</bdi>
              {phone.ownerName && <> · 账号 <bdi>{phone.ownerName}</bdi></>}<br /></span>}
            {remote && <>远程电脑 <bdi>{state.targetHost ?? targetRecord?.targetHost}</bdi> · </>}
            {mismatch ? (remote && mismatch.upgradeSide === 'mobile' ? '请升级 Mac 应用。' : versionUpgradeHint(mismatch))
              : remote ? (state.error.code === 'DISCONNECTED' ? '连接已断开。' : '连接中断，请重新连接。') : state.error.message}
            {remote && state.error.dispatch === 'unknown' && '上次操作结果未知，不会自动重发。'}
          </p>
          {mismatch && (
            <div className="mobile-shell__version-box" data-version-mismatch="true">
              <p>{remote ? 'Mac' : '手机'}端协议版本：v{mismatch.clientVersion}</p>
              <p>目标电脑 daemon 协议版本：v{mismatch.daemonVersion}</p>
            </div>
          )}
          {formError && (
            <p className="mobile-shell__error" role="alert">
              {remote ? '远程连接失败，请重试。' : `${formError.message}（${formError.code}）`}
            </p>
          )}
          <div className="mobile-shell__form-actions">
            {targetRecord?.paired && state.targetHost && !mismatch && (
              <Button
                variant="primary"
                disabled={busy}
                onClick={() => void handleConnectOrSwitch(state.targetHost!, false)}
              >
                重新连接
              </Button>
            )}
            <Button
              variant="secondary"
              disabled={busy}
              onClick={() => { remote?.openPairing(); togglePairingPage(true); }}
            >
              {remote ? '重新配对' : '管理或配对电脑'}
            </Button>
          </div>
          {!remote && <p className="bootstrap-card__code">问题编号：<code>{state.error.code}</code></p>}
        </section>
      </main>
    );
  }

  const lastError = formError ?? (state.status === 'unpaired' ? state.lastError : undefined);
  const outcome = pairingOutcome(lastError);
  const noticeText = state.status === 'unpaired' && !outcome ? state.notice : undefined;
  const pairedHosts = state.hosts.filter((host) => host.paired);

  const pairingPage = (
    <main className="app app-first-run bootstrap-page">
      <section className="bootstrap-card mobile-shell__card" data-page="mobile-unpaired">
        {brandMark && <img className="bootstrap-card__mark" src={brandMark} alt="mobe" />}
        <h1 className="bootstrap-card__title">配对并连接目标电脑</h1>
        <p className="bootstrap-card__body">
          {remote ? <>在远程电脑上运行 <code>mobe mobile pair --json</code>，复制 <code>pairingLink</code>。
            在这里粘贴链接，发起配对后回到远程电脑确认。请勿分享链接。</>
            : <>在电脑上点左下角的设备图标，选「连接手机」，再点「配对手机」（或运行 <code>mobe mobile pair</code>）。扫描二维码后，在电脑上点「允许」。</>}
        </p>

        {!remote && noticeText && (
          <p className="mobile-shell__notice" role="status">
            {noticeText}
          </p>
        )}
        {!remote && lastError && (
          <p className="mobile-shell__error" role="alert">
            {outcome ?? `${lastError.message}（${lastError.code}）`}
          </p>
        )}

        {pairedHosts.length > 0 && (
          <div className="mobile-shell__known-hosts">
            <h2 className="mobile-shell__section-title">已配对的目标电脑</h2>
            <ul className="mobile-shell__host-list">
              {pairedHosts.map((host) => (
                <li key={host.targetHost} className="mobile-shell__host-item">
                  <span>
                    <strong>{host.label}</strong> <code>{host.targetHost}</code>
                  </span>
                  <Button
                    variant="primary"
                    disabled={busy}
                    onClick={() => void handleConnectOrSwitch(host.targetHost, false)}
                  >
                    连接
                  </Button>
                </li>
              ))}
            </ul>
            {state.status === 'connected' && !pendingNotice && (
              <Button variant="ghost" onClick={() => {
                if (!needsHandshakeRef.current && activeConnectionRef.current === connectedBinding?.connection) togglePairingPage(false);
              }}>
                返回当前会话
              </Button>
            )}
          </div>
        )}

        {remote ? (
          <MacPairingLink busy={busy} installName={installName} defaultName={defaultName}
            onInstallNameChange={setInstallName} onScanned={scanned => void handleScanned(scanned)}
            error={lastError ? (lostBinding(lastError) ? '远程配对已失效，请重新配对。' : '配对失败，请核对目标电脑和链接。') : undefined} />
        ) : <MobileScanPairing
          camera={qrCamera}
          busy={busy}
          installName={installName}
          defaultName={defaultName}
          onInstallNameChange={setInstallName}
          onScanned={(scanned) => void handleScanned(scanned)}
        />}

        {!remote && <details className="mobile-shell__manual">
          <summary>手动配对</summary>
          <form className="mobile-shell__form" onSubmit={(event) => void handleImportIntro(event)}>
            <h2 className="mobile-shell__section-title">1. 导入目标电脑引介码</h2>
            <label className="mobile-shell__field">
              <span>引介码 JSON</span>
              <textarea
                rows={3}
                value={introText}
                onChange={(event) => setIntroText(event.target.value)}
                placeholder='{"v":1,"kind":"mobe-mobile-intro",...}'
                required
              />
            </label>
            <label className="mobile-shell__field">
              <span>电脑备注名（可选）</span>
              <input
                type="text"
                value={hostLabel}
                onChange={(event) => setHostLabel(event.target.value)}
                placeholder="例如：办公电脑"
              />
            </label>
            <Button type="submit" variant="secondary" disabled={busy || !introText.trim()}>
              导入引介码
            </Button>
          </form>

          <form className="mobile-shell__form" onSubmit={(event) => void handleStartPairing(event)}>
            <h2 className="mobile-shell__section-title">2. 输入配对短码或配对码</h2>
            {pairingTargets.size > 0 && (
              <label className="mobile-shell__field">
                <span>目标电脑</span>
                <select
                  aria-label="选择配对目标电脑"
                  value={pairingTarget}
                  onChange={(event) => setSelectedHost(event.target.value)}
                >
                  {Array.from(pairingTargets, ([target, label]) => (
                    <option key={target} value={target}>
                      {label} ({target})
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label className="mobile-shell__field">
              <span>8 位配对短码或配对码 JSON</span>
              <input
                type="text"
                value={pairingCode}
                onChange={(event) => setPairingCode(event.target.value)}
                placeholder="4821 3057"
                required
              />
            </label>
            <Button type="submit" variant="primary" disabled={busy || !pairingCode.trim()}>
              发起配对
            </Button>
          </form>
        </details>}
      </section>
    </main>
  );
  return <ThemeProvider>{pairingPage}</ThemeProvider>;
}
