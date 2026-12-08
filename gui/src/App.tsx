/**
 * Decision record (WP1 product composition, 2026-11-09; deep modules
 * 2026-11-10; artifact-neutral composition inputs 2026-11-10):
- `App` is the single product composition for every entry. It reads no build
  mode, imports no dev-only module and keeps the deep-module rule that the
  formal composition renders only connected, live and unavailable behaviours.
- Composition inputs are named for what they mean, not where they come from:
  `initialState` (a canonical reducer seed), `baseline` (+ `chatSeed`) for
  data-driven state construction, and `capabilities` for the capability set a
  development or parity composition injects. The product entry passes none of
  them; compositions inject their data through these neutral names, so the
  release bundle carries no mock-composition identifiers (the production copy
  gate scans dist content and rejects them). Default/mock data itself stays
  under `src/dev/` only.
- Seeding is presence-driven: a composition that supplies any of the inputs
  above without a backend and without a `liveClient` renders from that input.
  A `liveClient` takes priority over injected seeds — the trusted live
  runtime is never mixed with composition data — and connected capabilities
  are merged over injected ones.
- Chat contract runtimes (`chatContract`) are composition inputs; the
  composition root creates them with its own scenario data.
- `stateSeed` overlays composition-owned presentation state (the development
  preview's linked session) onto the reducer state. It is ignored inside a
  live composition: development session state is never evidence about the
  trusted host. The reducer keeps authority over everything the composition
  did not inject.
- Deterministic agent/message data is injected per composition; a live
  runtime suppresses every injected seed.
- Merge integration (2026-11-10): compositions may pin the initial route via
  `initialPage`. It seeds only `state.page`, never business data, so a
  connected backend or a trusted live runtime keeps full data authority.
- Journey integration (2026-11-12): apply injected presentation state before
  reducing an action as well as before rendering. A newly created target must
  exist when the reducer handles its first draft/send action. Live runtimes
  still ignore all injected presentation state.
- Retired surfaces (GUI rework F-d1, 2026-12-08): the start page, the first-run
  wizard and their composition inputs (`firstRunMode`, `firstRunChat`,
  `startSummary`, `onFirstRunAction`, `capabilitiesFactory`, the wizard route
  gate) are deleted, and
  so are the legacy organization/machine/topology model injections
  (`orgModel`, `orgCopy`, `machineModel`, `topologyModel`); the organization
  workspace reads its data from the capabilities' organization source.
 */
import { useEffect, useMemo, useReducer } from 'react';
import { AppShell } from './app/AppShell';
import { BackendProvider, type BackendState } from './app/backend';
import { createConnectedGuiCapabilities, GuiCapabilitiesProvider, type GuiCapabilities } from './app/capabilities';
import type { LivePort } from './adapters/live';
import { useLiveRuntime } from './pages/live';
import type { ChatPageRuntime } from './pages/live/LiveChatPage';
import { useChatSimulation } from './features/chat';
import { appReducer, applyStateSeed, createEmptyState, createStateFromBaseline, type StateBaseline } from './state/appReducer';
import type { AppAction, AppState, ChatSeed, StateSeed } from './state/types';
import type { AgentSeed } from './state/agent-selectors';
import type { AgentMutationGateway } from './features/agents';
import { landingRoute, type GuiPage } from './state/routes';

export interface AppProps {
  readonly backend?: BackendState;
  readonly capabilities?: GuiCapabilities;
  readonly liveClient?: LivePort;
  /**
   * Composition-only initial route: seeds `state.page` before any user
   * navigation. It never seeds business data, so a connected backend or a
   * trusted live runtime keeps full data authority.
   */
  readonly initialPage?: GuiPage;
  readonly onPageChange?: (page: GuiPage) => void;
  /**
   * Canonical reducer seed built by the composition root. Tests may instead
   * supply baseline data and a chat seed; the product entry supplies neither.
   */
  readonly initialState?: AppState;
  /** Baseline presentation data for a data-driven composition. */
  readonly baseline?: StateBaseline;
  readonly chatSeed?: ChatSeed;
  /** Chat page runtime supplied by the composition root. */
  readonly chatContract?: ChatPageRuntime | null;
  /** Deterministic Agent data and gateway supplied by a composition entry. */
  readonly agentSeed?: AgentSeed;
  readonly agentGateway?: AgentMutationGateway;
  /** Composition-owned presentation state overlaid onto the reducer state. */
  readonly stateSeed?: StateSeed;
}

export function App({
  backend,
  capabilities,
  liveClient,
  initialPage,
  onPageChange,
  initialState,
  baseline,
  chatSeed,
  chatContract: chatContractProp,
  agentSeed,
  agentGateway,
  stateSeed,
}: AppProps = {}) {
  const connected = backend?.status === 'connected';
  const liveRequested = !connected && liveClient !== undefined;
  const live = useLiveRuntime(liveRequested, liveClient);
  const seeded = !connected && !liveRequested
    && (initialState !== undefined || baseline !== undefined);
  const chatContract = chatContractProp ?? null;
  const [state, dispatch] = useReducer(
    (current: AppState, action: AppAction) => appReducer(
      applyStateSeed(current, seeded ? stateSeed : undefined), action,
    ),
    undefined,
    () => {
      const base = connected || seeded
        ? (initialState ?? (baseline
          ? createStateFromBaseline(baseline, chatSeed)
          : createEmptyState()))
        : createEmptyState();
      return initialPage === undefined ? base : appReducer(base, { type: 'navigate', ...landingRoute(initialPage) });
    },
  );
  useEffect(() => { onPageChange?.(state.page); }, [onPageChange, state.page]);

  useChatSimulation(state, dispatch, seeded && live === null && chatContract === null);

  const effectiveState = useMemo(
    () => applyStateSeed(state, live ? undefined : stateSeed),
    [state, stateSeed, live],
  );

  const connectedCapabilities = useMemo(
    () => backend?.status === 'connected' ? createConnectedGuiCapabilities(backend.connection) : undefined,
    [backend],
  );
  const effectiveCapabilities = useMemo<GuiCapabilities | undefined>(() => (
    connectedCapabilities === undefined
      ? capabilities
      : Object.freeze({ ...connectedCapabilities, ...(capabilities ?? {}) })
  ), [capabilities, connectedCapabilities]);
  const backendState: BackendState = backend ?? { status: 'unavailable' };
  return (
    <BackendProvider value={backendState}>
    <GuiCapabilitiesProvider value={effectiveCapabilities}>
    <AppShell
      connected={connected}
      live={live}
      chatContract={chatContract}
      state={effectiveState}
      dispatch={dispatch}
      agentSeed={live ? undefined : agentSeed}
      agentGateway={live ? undefined : agentGateway}
    />
    </GuiCapabilitiesProvider>
    </BackendProvider>
  );
}
