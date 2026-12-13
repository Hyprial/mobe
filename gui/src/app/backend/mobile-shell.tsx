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
 * - Constructs a minimal read-only `account.getAccountState` projection solely
 *   from the daemon-verified `HelloOk.ownerScope` (no local login/logout write
 *   actions) so unmodified `gui/dist` pages render chat/history/send/status
 *   without touching `gui/src/features/**`.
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
import type { AccountActions } from '../../features/account';
import type { GuiPage } from '../../state/gui-view-model';
import { createBackendConnection } from './connection';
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

export interface MobilePublicDescriptor {
  readonly interfaceVersion: 1;
  readonly driver: 'daemon';
  readonly phase: 'ready';
  readonly generation: string;
  readonly catalogDigest: string;
  readonly ownerScope: string;
  readonly daemonVersion: string;
  readonly methods: readonly BackendMethod[];
  readonly verifiedWrites: readonly string[];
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
}

export interface MobileCapabilitiesProjection {
  readonly account: AccountActions;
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

/** Build a read-only account state projection from the daemon-verified `HelloOk.ownerScope`. */
export function createMobileCapabilities(ownerScope: string): MobileCapabilitiesProjection {
  const snapshot = Object.freeze({
    account: Object.freeze({ status: 'authenticated' as const, owner: ownerScope }),
    device: Object.freeze({ status: 'ready' as const }),
  });
  return Object.freeze({
    account: Object.freeze({
      getAccountState: async () => snapshot,
    }),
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

export function MobileShellRoot({
  bridge,
  brandMark,
  pollIntervalMs = 1500,
  renderConnected,
}: MobileShellRootProps) {
  const [state, setState] = useState<MobileShellState | null>(null);
  const [busy, setBusy] = useState(false);
  const [formError, setFormError] = useState<MobileBridgeError | null>(null);
  const [showPairingForm, setShowPairingForm] = useState(false);
  const [introText, setIntroText] = useState('');
  const [hostLabel, setHostLabel] = useState('');
  const [selectedHost, setSelectedHost] = useState('');
  const [pairingCode, setPairingCode] = useState('');
  const [installName, setInstallName] = useState('My Phone');
  const lastPageRef = useRef<GuiPage>('chat');
  const activeConnectionRef = useRef<ManagedBackendConnection | null>(null);

  const retireActiveConnection = useCallback(() => {
    if (activeConnectionRef.current) {
      activeConnectionRef.current.retire();
      activeConnectionRef.current = null;
    }
  }, []);

  const applyShellState = useCallback(
    (next: MobileShellState) => {
      setState(next);
      if (next.status !== 'connected') {
        retireActiveConnection();
      }
      if (next.status === 'connected') {
        setShowPairingForm(false);
        setFormError(null);
      }
      if (next.hosts.length > 0) {
        setSelectedHost((prev) =>
          next.hosts.some((host) => host.targetHost === prev)
            ? prev
            : next.hosts[0].targetHost,
        );
      }
    },
    [retireActiveConnection],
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
      {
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
              || bridgeError.code === 'TRANSPORT_ERROR'
              || bridgeTransportFailure
              || bridgeError.code === 'IPC_TIMEOUT'
              || bridgeError.dispatch === 'unknown'
            ) {
              connection.retire();
              void refreshState();
            } else if (bridgeError.code === 'VERSION_MISMATCH') {
              void refreshState();
            }
            throw toClientFailure(bridgeError, method, descriptor.catalogDigest, startedAt);
          }
        },
      },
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
    const capabilities = createMobileCapabilities(descriptor.ownerScope);
    return {
      hostKey: `${targetHost}:${descriptor.generation}`,
      connection,
      capabilities,
    };
  }, [bridge, refreshState, state]);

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
      applyShellState(next);
    } catch (error) {
      setFormError(normalizeBridgeError(error));
    } finally {
      setBusy(false);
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
        installName.trim() || 'My Phone',
      );
      setPairingCode('');
      applyShellState(next);
    } catch (error) {
      const normalized = normalizeBridgeError(error);
      setFormError(normalized);
      if (normalized.versionMismatch) {
        void refreshState();
      }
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
    setBusy(true);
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
    }
  };

  const handleDisconnect = async () => {
    setBusy(true);
    setFormError(null);
    retireActiveConnection();
    try {
      const next = await bridge.disconnectHost();
      applyShellState(next);
    } catch (error) {
      setFormError(normalizeBridgeError(error));
    } finally {
      setBusy(false);
    }
  };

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
    const pairedHosts = state.hosts.filter((host) => host.paired);
    const activeSummary = state.hosts.find((host) => host.targetHost === state.targetHost);
    return (
      <div className="mobile-shell" data-mobile-shell="connected">
        <header className="mobile-shell__bar" role="region" aria-label="目标电脑切换栏">
          <div className="mobile-shell__host">
            <span className="mobile-shell__badge">已连接</span>
            <strong className="mobile-shell__host-name">
              {activeSummary?.label ?? state.targetHost}
            </strong>
            <code className="mobile-shell__host-id">{state.targetHost}</code>
          </div>
          <div className="mobile-shell__actions">
            {pairedHosts.length > 1 && (
              <label className="mobile-shell__switcher">
                <span className="mobile-shell__sr-label">切换目标电脑</span>
                <select
                  aria-label="切换目标电脑"
                  value={state.targetHost}
                  disabled={busy}
                  onChange={(event) => {
                    const nextHost = event.target.value;
                    if (nextHost && nextHost !== state.targetHost) {
                      void handleConnectOrSwitch(nextHost, true);
                    }
                  }}
                >
                  {pairedHosts.map((host) => (
                    <option key={host.targetHost} value={host.targetHost}>
                      {host.label} ({host.targetHost})
                    </option>
                  ))}
                </select>
              </label>
            )}
            <Button
              variant="secondary"
              disabled={busy}
              onClick={() => setShowPairingForm(true)}
            >
              添加电脑
            </Button>
            <Button
              variant="ghost"
              disabled={busy}
              onClick={() => void handleDisconnect()}
            >
              断开连接
            </Button>
          </div>
        </header>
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
              onClick={() => setShowPairingForm(true)}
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

  return (
    <main className="app app-first-run bootstrap-page">
      <section className="bootstrap-card mobile-shell__card" data-page="mobile-unpaired">
        {brandMark && <img className="bootstrap-card__mark" src={brandMark} alt="mobe" />}
        <h1 className="bootstrap-card__title">配对并连接目标电脑</h1>
        <p className="bootstrap-card__body">
          第一步导入目标电脑的引介码，第二步输入 8 位配对短码或粘贴配对码并在电脑端确认。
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
              <Button variant="ghost" onClick={() => setShowPairingForm(false)}>
                返回当前会话
              </Button>
            )}
          </div>
        )}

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
          <label className="mobile-shell__field">
            <span>本机设备名称</span>
            <input
              type="text"
              value={installName}
              onChange={(event) => setInstallName(event.target.value)}
              placeholder="My Phone"
              required
            />
          </label>
          <Button type="submit" variant="primary" disabled={busy || !pairingCode.trim()}>
            发起配对
          </Button>
        </form>
      </section>
    </main>
  );
}
