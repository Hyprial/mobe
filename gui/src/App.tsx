/**
 * Decision record (WP1 product composition, 2026-11-09; deep modules
 * 2026-11-10; artifact-neutral composition inputs 2026-11-10):
- `App` is the single product composition for every entry. It reads no build
  mode, imports no dev-only module and keeps the deep-module rule that the
  formal composition renders only connected and unavailable behaviours.
- Composition inputs are named for what they mean, not where they come from:
  `initialState` (a canonical reducer seed), `baseline` (+ `chatSeed`) for
  data-driven state construction, and `capabilities` for the capability set a
  development or parity composition injects. The product entry passes none of
  them; compositions inject their data through these neutral names, so the
  release bundle carries no mock-composition identifiers (the production copy
  gate scans dist content and rejects them). Default/mock data itself stays
  under `src/dev/` only.
- Seeding is presence-driven: a composition that supplies any of the inputs
  above without a backend renders from that input, and connected capabilities
  are merged over injected ones.
- `stateSeed` overlays composition-owned presentation state (the development
  preview's linked session) onto the reducer state. The reducer keeps
  authority over everything the composition did not inject.
- Deterministic agent data is injected per composition.
- Merge integration (2026-11-10): compositions may pin the initial route via
  `initialPage`. It seeds only `state.page`, never business data, so a
  connected backend keeps full data authority.
- Journey integration (2026-11-12): apply injected presentation state before
  reducing an action as well as before rendering.
- Retired surfaces (GUI rework F-d1, 2026-12-08): the start page, the first-run
  wizard and their composition inputs (`firstRunMode`, `firstRunChat`,
  `startSummary`, `onFirstRunAction`, `capabilitiesFactory`, the wizard route
  gate) are deleted, and
  so are the legacy organization/machine/topology model injections
  (`orgModel`, `orgCopy`, `machineModel`, `topologyModel`); the organization
  workspace reads its data from the capabilities' organization source.
- Old chat paths (GUI rework P1 layer G, 2026-12-09; P1-plan §2.5): the live
  runtime (`liveClient`), the chat contract runtime (`chatContract`) and the
  timer-driven chat simulation are deleted with the pages they fed. Chat reads
  only the capabilities, through the one chat view, in every composition.
- Phone (#2429, 2026-12-24): the phone injects its host link and the account of its handshake; the account goes into
  the shared assembly. The assembly follows the connection, not the `backend` wrapper the phone renders anew, so a
  phone state change does not rebuild the account session.
 */
import { useEffect, useMemo, useReducer } from 'react';
import { MotionProvider } from './components/motion';
import { AppShell } from './app/AppShell';
import type { InviteLogin } from './app/shell/invite-login';
import type { LoginLanding } from './features/account';
import { BackendProvider, type BackendState, type MobileCapabilitiesProjection } from './app/backend';
import { createConnectedGuiCapabilities, GuiCapabilitiesProvider, type GuiCapabilities } from './app/capabilities';
import { appReducer, applyStateSeed, createEmptyState, createStateFromBaseline, type StateBaseline } from './state/appReducer';
import type { AppAction, AppState, ChatSeed, StateSeed } from './state/types';
import type { AgentSeed } from './state/agent-selectors';
import { landingRoute, type GuiPage, type GuiRoute } from './state/routes';

export interface AppProps {
  readonly loginLanding?: LoginLanding;
  readonly inviteLogin?: InviteLogin;
  readonly backend?: BackendState;
  readonly capabilities?: GuiCapabilities | MobileCapabilitiesProjection;
  readonly chatDrafts?: GuiCapabilities['chatDrafts'];
  /**
   * Composition-only initial route: seeds `state.page` before any user
   * navigation. It never seeds business data, so a connected backend keeps
   * full data authority.
   */
  readonly initialPage?: GuiPage;
  readonly onPageChange?: (page: GuiPage) => void;
  readonly initialRoute?: GuiRoute;
  readonly onRouteChange?: (route: GuiRoute) => void;
  /**
   * Canonical reducer seed built by the composition root. Tests may instead
   * supply baseline data and a chat seed; the product entry supplies neither.
   */
  readonly initialState?: AppState;
  /** Baseline presentation data for a data-driven composition. */
  readonly baseline?: StateBaseline;
  readonly chatSeed?: ChatSeed;
  /** Deterministic Agent data and gateway supplied by a composition entry. */
  readonly agentSeed?: AgentSeed;
  /** Composition-owned presentation state overlaid onto the reducer state. */
  readonly stateSeed?: StateSeed;
}

export function App({
  backend,
  capabilities,
  chatDrafts,
  loginLanding,
  inviteLogin,
  initialPage,
  onPageChange,
  initialRoute,
  onRouteChange,
  initialState,
  baseline,
  chatSeed,
  agentSeed,
  stateSeed,
}: AppProps = {}) {
  const connected = backend?.status === 'connected';
  const seeded = !connected && (initialState !== undefined || baseline !== undefined);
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
      const route = initialRoute ?? (initialPage === undefined ? undefined : landingRoute(initialPage));
      return route ? appReducer(base, { type: 'navigate', ...route }) : base;
    },
  );
  useEffect(() => { onPageChange?.(state.page); }, [onPageChange, state.page]);
  useEffect(() => { onRouteChange?.(state.route ?? landingRoute(state.page)); }, [onRouteChange, state.page, state.route]);

  const effectiveState = useMemo(() => applyStateSeed(state, stateSeed), [state, stateSeed]);

  const connection = backend?.status === 'connected' ? backend.connection : undefined;
  const pairedAccount = capabilities?.pairedAccount;
  const connectedCapabilities = useMemo(() => {
    if (!connection) return undefined;
    const ports = createConnectedGuiCapabilities(connection, pairedAccount);
    return chatDrafts && ports.chatSession && connection.descriptor.driver === 'daemon'
      ? { ...ports, chatDrafts } : ports;
  }, [connection, chatDrafts, pairedAccount]);
  const effectiveCapabilities = useMemo<GuiCapabilities | undefined>(() => (
    connectedCapabilities === undefined
      ? (capabilities && 'account' in capabilities ? capabilities : undefined)
      : Object.freeze({ ...connectedCapabilities, ...(capabilities ?? {}) })
  ), [capabilities, connectedCapabilities]);
  const backendState: BackendState = backend ?? { status: 'unavailable' };
  return (
    <BackendProvider value={backendState}>
      <MotionProvider>
        <GuiCapabilitiesProvider value={effectiveCapabilities} landing={loginLanding}>
          <AppShell
            state={effectiveState}
            dispatch={dispatch}
            agentSeed={agentSeed}
            {...(inviteLogin ? { inviteLogin } : {})}
          />
        </GuiCapabilitiesProvider>
      </MotionProvider>
    </BackendProvider>
  );
}
