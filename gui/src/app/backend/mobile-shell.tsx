/**
 * Decision record (W4b mobile narrow bridge & single-point GUI injection, 2026-12-07):
 * - Reads only `globalThis.__MOBE_MOBILE_BRIDGE__` injected by the mobile Tauri
 *   shell; desktop web and desktop shell never define this global and continue
 *   through `connectBrowserBackend()` untouched.
 * - Never references browser network primitives (`fetch`, `XMLHttpRequest`,
 *   `WebSocket`, `HttpTransport`) or daemon request path literals, and never
 *   switches on daemon method names. Every invocation forwards verbatim to the
 *   pinned `(targetHost, generation)` Rust bridge command.
 * - Switching hosts, disconnecting, or encountering revocation calls
 *   `connection.retire()` on the previous `ManagedBackendConnection` before
 *   mounting the next generation so late responses cannot bleed across PCs.
 * - The read-only account projection comes only from the daemon-verified `HelloOk` (no local login/logout writes).
 *   `ownerScope` is an opaque id and is never the shown name; without `ownerName` the account reads 「我」.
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
import type { AccountActions } from '../../features/account';
import { createHostLinkStore, type HostLinkActions, type HostLinkPort } from '../../features/settings';
import type { GuiPage } from '../../state/gui-view-model';
import { ThemeProvider } from '../theme';
import { createBackendConnection } from './connection';
import { MobileScanPairing, defaultInstallationName, type ScannedPairing } from './mobile-pairing';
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
  readonly targetHost: string;
  readonly descriptor: MobilePublicDescriptor;
  readonly onRetire: () => void;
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
  readonly account: AccountActions;
  readonly hostLink?: HostLinkPort;
}

export interface MobileConnectedRenderProps {
  readonly hostKey: string;
  readonly connection: ManagedBackendConnection;
  readonly capabilities: MobileCapabilitiesProjection;
  readonly initialPage: GuiPage;
  readonly onPageChange: (page: GuiPage) => void;
}

export interface MobileShellRootProps {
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

/** Build the read-only account projection. */
export function createMobileCapabilities(descriptor: Pick<MobilePublicDescriptor, 'ownerScope' | 'ownerName'>,
  hostLink?: HostLinkPort): MobileCapabilitiesProjection {
  const snapshot = Object.freeze({
    account: Object.freeze({ status: 'authenticated' as const, owner: descriptor.ownerScope, username: descriptor.ownerName?.trim() || '我' }),
    device: Object.freeze({ status: 'ready' as const }),
  });
  return Object.freeze({
    account: Object.freeze({
      getAccountState: async () => snapshot,
    }),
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

export function createMobileTransport({
  bridge,
  targetHost,
  descriptor,
  onRetire,
  onRefreshState,
  isMethodAvailable,
  closePriorStreams,
  trackActiveStream,
}: MobileTransportOptions): MobileStreamTransport {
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
        if (
          bridgeError.revoked
          || bridgeError.code === 'CALLER_NOT_AUTHORIZED'
          || bridgeError.code === 'BACKEND_CONNECTION_RETIRED'
          || bridgeTransportFailure
          || bridgeError.code === 'IPC_TIMEOUT'
          || bridgeError.dispatch === 'unknown'
        ) {
          onRetire();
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
        if (
          bridgeError.revoked
          || bridgeError.code === 'CALLER_NOT_AUTHORIZED'
          || bridgeError.code === 'BACKEND_CONNECTION_RETIRED'
        ) {
          onRetire();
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
}: MobileShellRootProps) {
  const qrCamera = useMemo(() => camera ?? browserQrCamera(), [camera]);
  const [state, setState] = useState<MobileShellState | null>(null);
  const [busy, setBusy] = useState(false);
  const [pendingNotice, setPendingNotice] = useState<string | null>(null);
  const [formError, setFormError] = useState<MobileBridgeError | null>(null);
  const [showPairingForm, setShowPairingForm] = useState(false);
  const [introText, setIntroText] = useState('');
  const [hostLabel, setHostLabel] = useState('');
  const [selectedHost, setSelectedHost] = useState('');
  const [pairingCode, setPairingCode] = useState('');
  const defaultName = defaultInstallationName(globalThis.navigator?.userAgent ?? '');
  const [installName, setInstallName] = useState(defaultName);
  const lastPageRef = useRef<GuiPage>('chat');
  const activeConnectionRef = useRef<ManagedBackendConnection | null>(null);
  const activeStreamsRef = useRef<Set<() => void>>(new Set());
  const hostActionsRef = useRef<HostLinkActions | null>(null);
  const hostLink = useMemo(() => createHostLinkStore(() => hostActionsRef.current ?? {
    switchTo: () => {}, addComputer: () => {}, disconnect: () => {},
  }), []);

  const closeActiveStreams = useCallback(() => {
    for (const close of [...activeStreamsRef.current]) {
      close();
    }
    activeStreamsRef.current.clear();
  }, []);

  const retireActiveConnection = useCallback(() => {
    closeActiveStreams();
    if (activeConnectionRef.current) {
      activeConnectionRef.current.retire();
      activeConnectionRef.current = null;
    }
  }, [closeActiveStreams]);

  const togglePairingPage = useCallback((open: boolean) => {
    setFormError(null);
    setShowPairingForm(open);
  }, []);

  const applyShellState = useCallback(
    (rawNext: MobileShellState, keepPairingPage = false) => {
      const next = normalizeShellState(rawNext);
      setState(next);
      if (next.status !== 'connected') {
        retireActiveConnection();
      }
      if (next.status === 'pairing_pending') {
        setShowPairingForm(false);
      }
      if (next.status === 'connected' && !keepPairingPage) {
        togglePairingPage(false);
      }
      if (next.hosts.length > 0) {
        setSelectedHost((prev) =>
          next.hosts.some((host) => host.targetHost === prev)
            ? prev
            : next.hosts[0].targetHost,
        );
      }
    },
    [retireActiveConnection, togglePairingPage],
  );

  const refreshState = useCallback(async () => {
    try {
      const next = await bridge.shellState();
      applyShellState(next);
    } catch (error) {
      setFormError(normalizeBridgeError(error));
    }
  }, [applyShellState, bridge]);

  useEffect(() => {
    void refreshState();
    return () => {
      retireActiveConnection();
    };
  }, [refreshState, retireActiveConnection]);

  useEffect(() => {
    const onHide = () => {
      closeActiveStreams();
      void bridge.suspend?.().catch(() => {});
    };
    const onVisibility = () => {
      if (document.visibilityState === 'hidden') {
        onHide();
      }
    };
    document.addEventListener('visibilitychange', onVisibility);
    globalThis.addEventListener('pagehide', onHide);
    return () => {
      document.removeEventListener('visibilitychange', onVisibility);
      globalThis.removeEventListener('pagehide', onHide);
    };
  }, [bridge, closeActiveStreams]);

  useEffect(() => {
    if (state?.status !== 'pairing_pending') return;
    let cancelled = false;
    const tick = async () => {
      try {
        const next = await bridge.pollPairing();
        if (!cancelled) {
          applyShellState(next);
        }
      } catch (error) {
        if (!cancelled) {
          setFormError(normalizeBridgeError(error));
          void refreshState();
        }
      }
    };
    const timer = globalThis.setInterval(() => {
      void tick();
    }, pollIntervalMs);
    return () => {
      cancelled = true;
      globalThis.clearInterval(timer);
    };
  }, [applyShellState, bridge, pollIntervalMs, refreshState, state?.status]);

  const connectedBinding = useMemo(() => {
    if (state?.status !== 'connected') return null;
    const { targetHost, descriptor } = state;
    const connection = createBackendConnection(
      createMobileTransport({
        bridge,
        targetHost,
        descriptor,
        onRetire: () => {
          closeActiveStreams();
          connection.retire();
        },
        onRefreshState: () => {
          void refreshState();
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
        generation: descriptor.generation,
        catalogDigest: descriptor.catalogDigest,
        principalActor: descriptor.ownerScope,
        methods: descriptor.methods,
        verifiedWrites: descriptor.verifiedWrites,
      },
    );
    const capabilities = createMobileCapabilities(descriptor, hostLink);
    return {
      hostKey: `${targetHost}:${descriptor.generation}`,
      connection,
      capabilities,
    };
  }, [bridge, closeActiveStreams, hostLink, refreshState, state]);

  useEffect(() => {
    const previous = activeConnectionRef.current;
    const next = connectedBinding?.connection ?? null;
    if (previous && previous !== next) {
      previous.retire();
    }
    activeConnectionRef.current = next;
  }, [connectedBinding]);

  const rememberPage = useCallback((page: GuiPage) => {
    lastPageRef.current = page;
  }, []);

  const handleImportIntro = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setFormError(null);
    try {
      const next = await bridge.importIntro(introText.trim(), hostLabel.trim() || null);
      setIntroText('');
      setHostLabel('');
      applyShellState(next, true);
    } catch (error) {
      setFormError(normalizeBridgeError(error));
    } finally {
      setBusy(false);
    }
  };

  const showPairingFailure = (error: unknown) => {
    const normalized = normalizeBridgeError(error);
    setFormError(normalized);
    if (normalized.versionMismatch) {
      setShowPairingForm(false);
      void refreshState();
    }
  };

  const handleStartPairing = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setFormError(null);
    try {
      const next = await bridge.startPairing(
        selectedHost || null,
        pairingCode.trim(),
        installName.trim() || defaultName,
      );
      setPairingCode('');
      applyShellState(next);
    } catch (error) {
      showPairingFailure(error);
    } finally {
      setBusy(false);
    }
  };

  const handleScanned = async (scanned: ScannedPairing) => {
    setBusy(true);
    setFormError(null);
    try {
      applyShellState(await bridge.importIntro(scanned.introCode, null), true);
      applyShellState(
        await bridge.startPairing(scanned.targetHost, scanned.pairingCode, installName.trim() || defaultName),
      );
    } catch (error) {
      showPairingFailure(error);
    } finally {
      setBusy(false);
    }
  };

  const handlePollNow = async () => {
    setBusy(true);
    setFormError(null);
    try {
      const next = await bridge.pollPairing();
      applyShellState(next);
    } catch (error) {
      setFormError(normalizeBridgeError(error));
      void refreshState();
    } finally {
      setBusy(false);
    }
  };

  const handleConnectOrSwitch = async (targetHost: string, isSwitch: boolean) => {
    const label = state?.hosts.find((host) => host.targetHost === targetHost)?.label || targetHost;
    setBusy(true);
    setPendingNotice(isSwitch ? `正在切换到 ${label}…` : `正在连接 ${label}…`);
    setFormError(null);
    retireActiveConnection();
    try {
      const next = isSwitch
        ? await bridge.switchHost(targetHost)
        : await bridge.connectHost(targetHost);
      applyShellState(next);
    } catch (error) {
      setFormError(normalizeBridgeError(error));
      void refreshState();
    } finally {
      setBusy(false);
      setPendingNotice(null);
    }
  };

  const handleDisconnect = async () => {
    setBusy(true);
    setPendingNotice('正在断开连接…');
    setFormError(null);
    retireActiveConnection();
    try {
      const next = await bridge.disconnectHost();
      applyShellState(next);
    } catch (error) {
      setFormError(normalizeBridgeError(error));
    } finally {
      setBusy(false);
      setPendingNotice(null);
    }
  };

  useEffect(() => {
    hostActionsRef.current = {
      switchTo: (targetHost) => { void handleConnectOrSwitch(targetHost, true); },
      addComputer: () => togglePairingPage(true),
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
      others: state.hosts
        .filter((host) => host.paired && host.targetHost !== state.targetHost)
        .map((host) => ({ targetHost: host.targetHost, label: label(host) })),
      busy,
    });
  }, [busy, hostLink, state]);

  if (state === null) {
    return (
      <main className="app app-first-run bootstrap-page bootstrap-transition">
        <section className="bootstrap-card bootstrap-transition__card" data-page="mobile-loading">
          {brandMark && <img className="bootstrap-card__mark" src={brandMark} alt="mobe" />}
          <LoadingState title="正在读取移动连接状态" className="bootstrap-transition__status" />
        </section>
      </main>
    );
  }

  if (state.status === 'connected' && connectedBinding && !showPairingForm) {
    return (
      <div className="mobile-shell" data-mobile-shell="connected">
        {pendingNotice && (
          <div className="mobile-shell__pending" role="status" aria-label="电脑连接">{pendingNotice}</div>
        )}
        {state.skewNotice && (
          <div className="mobile-shell__skew" role="status" data-mobile-skew="true">
            {state.skewNotice.message}
          </div>
        )}
        <div className="mobile-shell__content">
          {renderConnected({
            hostKey: connectedBinding.hostKey,
            connection: connectedBinding.connection,
            capabilities: connectedBinding.capabilities,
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
            请在目标电脑 <code>{state.targetHost}</code> 上确认设备“{state.installationName}”的配对请求。
          </p>
          <LoadingState title="正在轮询配对确认状态" />
          <p className="bootstrap-card__code">
            目标电脑服务端版本：{state.daemonVersion} · 截止时间戳：{state.expiresAtMs}
          </p>
          {formError && (
            <p className="mobile-shell__error" role="alert">
              {formError.message}（{formError.code}）
            </p>
          )}
          <div className="mobile-shell__form-actions">
            <Button variant="primary" disabled={busy} onClick={() => void handlePollNow()}>
              立即检查状态
            </Button>
          </div>
        </section>
      </main>
    );
  }

  if (state.status === 'disconnected' && !showPairingForm) {
    const mismatch = state.versionMismatch ?? state.error.versionMismatch;
    const targetRecord = state.hosts.find((host) => host.targetHost === state.targetHost);
    return (
      <main className="app app-first-run bootstrap-page">
        <section className="bootstrap-card mobile-shell__card" data-page="mobile-disconnected">
          {brandMark && <img className="bootstrap-card__mark" src={brandMark} alt="mobe" />}
          <h1 className="bootstrap-card__title">
            {mismatch ? '协议主版本不兼容' : '尚未连接到目标电脑'}
          </h1>
          <p className="bootstrap-card__body" role="alert">
            {mismatch ? versionUpgradeHint(mismatch) : state.error.message}
          </p>
          {mismatch && (
            <div className="mobile-shell__version-box" data-version-mismatch="true">
              <p>手机端协议版本：v{mismatch.clientVersion}</p>
              <p>目标电脑 daemon 协议版本：v{mismatch.daemonVersion}</p>
            </div>
          )}
          {formError && (
            <p className="mobile-shell__error" role="alert">
              {formError.message}（{formError.code}）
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
              onClick={() => togglePairingPage(true)}
            >
              管理或配对电脑
            </Button>
          </div>
          <p className="bootstrap-card__code">
            问题编号：<code>{state.error.code}</code>
          </p>
        </section>
      </main>
    );
  }

  const noticeText = state.status === 'unpaired' ? state.notice : undefined;
  const lastError = formError ?? (state.status === 'unpaired' ? state.lastError : undefined);
  const pairedHosts = state.hosts.filter((host) => host.paired);

  const pairingPage = (
    <main className="app app-first-run bootstrap-page">
      <section className="bootstrap-card mobile-shell__card" data-page="mobile-unpaired">
        {brandMark && <img className="bootstrap-card__mark" src={brandMark} alt="mobe" />}
        <h1 className="bootstrap-card__title">配对并连接目标电脑</h1>
        <p className="bootstrap-card__body">
          在电脑上点左下角的设备图标，选「连接手机」，再点「配对手机」（或运行 <code>mobe mobile pair</code>）。扫描二维码后，在电脑上点「允许」。
        </p>

        {noticeText && (
          <p className="mobile-shell__notice" role="status">
            {noticeText}
          </p>
        )}
        {lastError && (
          <p className="mobile-shell__error" role="alert">
            {lastError.message}（{lastError.code}）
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
            {state.status === 'connected' && (
              <Button variant="ghost" onClick={() => togglePairingPage(false)}>
                返回当前会话
              </Button>
            )}
          </div>
        )}

        <MobileScanPairing
          camera={qrCamera}
          busy={busy}
          installName={installName}
          defaultName={defaultName}
          onInstallNameChange={setInstallName}
          onScanned={(scanned) => void handleScanned(scanned)}
        />

        <details className="mobile-shell__manual">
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
            {state.hosts.length > 0 && (
              <label className="mobile-shell__field">
                <span>目标电脑</span>
                <select
                  aria-label="选择配对目标电脑"
                  value={selectedHost}
                  onChange={(event) => setSelectedHost(event.target.value)}
                >
                  {state.hosts.map((host) => (
                    <option key={host.targetHost} value={host.targetHost}>
                      {host.label} ({host.targetHost})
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
        </details>
      </section>
    </main>
  );
  return <ThemeProvider>{pairingPage}</ThemeProvider>;
}
