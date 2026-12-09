/**
 * Decision record (WP1 parity/dev composition module, 2026-11-09; deep modules
 * 2026-11-10):
- This module holds the mock composition: the scenario URL contract
  (`mobeScenario`), the scenario id codec, the fixture kit and both mock entry
  renderers. It lives under `src/dev` because it statically consumes the
  development scenario/mock modules; it is only reachable through dynamic
  imports inside the `__MOBE_DEV_PREVIEW__` and `__MOBE_PARITY__` branches of
  the entry, so the formal `dist` DCEs the module (and every scenario string
  with it) while `dist-parity` keeps it.
- The parity artifact is a test product, never a release artifact: the formal
  artifact gate scans only the formal `dist`. Neither entry registers a chat
  mock port any more: the chat contract runtime and its j3 `contract-*`
  scenarios are deleted with the old chat page (GUI rework P1 layer G,
  2026-12-09); chat reads the capabilities only.
- The development entry consumes the preview store from `./fixture-tools`
  (fixture state, not part of the floating tool layer); a present scenario id selects the pure URL
  derivation on both entries (identical ids render identical trees), while the
  parameterless development preview keeps the linked-session workflow.
- Both entries inject the same `createFixtureState` result into the single
  product `App`; no fixture branch exists inside the product composition and
  the floating tools layer renders outside the product `#root`.
- Scenario id codec: `default` or `key=value;…` over the parity dimensions
  (j2/j3); j3 seeds are development-only and have no parity effect; j4/j10 stay
  session-tool dimensions.
- The fixture composition supplies account actions so the retained pages
  preview as signed in. The m04 archive reads Agents and offers creation
  through the existing Contract Mock connection used by both entries.
- Retired surfaces (GUI rework F-d1, 2026-12-08): the first-run dimension (j1)
  and the `mobeFirstRun` gate query, the organization/machine/topology
  dimensions (j5/j6/j7/orgData), the two account/initialisation presets, the
  start-page summary, the provider login-file mock and the development settings
  APIs were deleted with their pages.
- Dev tools seam (PR 4a, 2026-11-14): the development entry no longer renders
  the floating tools itself. It loads `./tools` through a dynamic import and
  calls `mountDevTools` with the fixture context from `./fixture-tools`; the
  same call with a backend context is how a real-backend entry will mount the
  layer. The tools are mounted before the product root is rendered so the
  layer is present by the time the product root has children. This module
  must not import `./index`, `./DevPreviewApp` or `./tools` statically.
 */
import { StrictMode, useMemo, useRef, useSyncExternalStore } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from '../App';
import type { GuiCapabilities } from '../app/capabilities';
import type { MethodAccess } from '../client';
import { createAgentsApi } from '../features/agents';
import { connectContractMock } from './contract-mock';
import type { ChatSeed, StateSeed } from '../state/types';
import { buildManagedAgent } from '../state/agent-selectors';
import { createFixtureAccountActions, createFixtureState } from './fixtures/fixture-state';
import { buildAgentScenario, isJ2Scenario, type J2Scenario } from './j2-scenarios';
import { buildChatSeed, isJ3Scenario } from './chat-scenarios';
import { createSessionAgentGateway } from './session/linked-gateways';
import { selectAgentSeed, selectChatSeed, selectConnections, selectChatTargets } from './session/session-selectors';
import type { LinkedSession, SessionAction } from './session/session-types';
import { createFixtureDevToolsContext, getDevPreviewStore, type DevScenarioState } from './fixture-tools';

const SCENARIO_PARAM = 'mobeScenario';
const DEFAULT_SCENARIO_ID = 'default';

interface ScenarioSnapshot {
  readonly j2: string;
  readonly j3: string;
}

const DEFAULT_SCENARIO: ScenarioSnapshot = {
  j2: 'baseline',
  j3: 'baseline',
};

interface ScenarioGuards {
  readonly isJ2Scenario: (value: string) => value is J2Scenario;
}

const SCENARIO_GUARDS: ScenarioGuards = { isJ2Scenario };

export function scenarioFromId(id: string, guards: ScenarioGuards): ScenarioSnapshot {
  if (id === DEFAULT_SCENARIO_ID || id.trim() === '') {
    return DEFAULT_SCENARIO;
  }
  const scenario = { ...DEFAULT_SCENARIO };
  for (const pair of id.split(';')) {
    const separator = pair.indexOf('=');
    if (separator <= 0) {
      continue;
    }
    const key = pair.slice(0, separator);
    const value = pair.slice(separator + 1);
    switch (key) {
      case 'j2':
        if (guards.isJ2Scenario(value)) {
          scenario.j2 = value;
        }
        break;
      case 'j3':
        scenario.j3 = value;
        break;
    }
  }
  return scenario;
}

type DirectoryCapabilities = Pick<GuiCapabilities, 'client' | 'methodAccess' | 'agents'>;
const DIRECTORY_METHODS = new Set(['agent.list', 'agent.create', 'agent.cell.get']);

async function connectArchiveDirectory(scenario: ScenarioSnapshot): Promise<DirectoryCapabilities | undefined> {
  if (scenario.j2 !== 'm04') return undefined;
  const { connection } = await connectContractMock({ scenario: 'success' });
  const { client } = connection;
  const methodAccess: MethodAccess = (method, params) => DIRECTORY_METHODS.has(method)
    ? connection.methodAccess(method, params)
    : { available: false };
  return { client, methodAccess, agents: createAgentsApi(client, methodAccess) };
}

interface LinkedComposition {
  readonly session: LinkedSession;
  readonly dispatchSession: (action: SessionAction) => void;
}

function FixtureProductRoot({
  scenario,
  chatSeed,
  linked,
  directory,
}: {
  readonly scenario: ScenarioSnapshot;
  readonly chatSeed?: ChatSeed;
  readonly linked: LinkedComposition | null;
  readonly directory?: DirectoryCapabilities;
}) {
  const capabilities = useMemo<GuiCapabilities>(
    () => Object.freeze({ account: createFixtureAccountActions(), ...directory }),
    [directory],
  );
  const agentScenario = useMemo(
    () => (!directory && isJ2Scenario(scenario.j2) ? buildAgentScenario(scenario.j2) : undefined),
    [directory, scenario.j2],
  );
  const sessionRef = useRef<LinkedSession | null>(null);
  sessionRef.current = linked?.session ?? null;
  const dispatchSession = linked?.dispatchSession;
  const sessionGateway = useMemo(
    () => (dispatchSession
      ? createSessionAgentGateway(() => sessionRef.current as LinkedSession, dispatchSession)
      : undefined),
    [dispatchSession],
  );
  const stateSeed = useMemo<StateSeed | undefined>(() => {
    if (linked) {
      return {
        targets: selectChatTargets(linked.session),
        connections: selectConnections(linked.session),
        threads: selectChatSeed(linked.session)?.threads,
      };
    }
    if (!agentScenario) return undefined;
    return {
      connections: agentScenario.seed.connections,
      targets: agentScenario.seed.agents.map((record) => {
        const view = buildManagedAgent(
          record,
          agentScenario.seed.connections,
          agentScenario.seed.organizations ?? [],
        );
        return {
          id: view.id,
          kind: 'agent' as const,
          displayName: view.displayName,
          role: view.role,
          availability: view.availability === 'unknown' ? ('needs-connection' as const) : view.availability,
          avatarTone: view.avatarTone,
          modelServiceId: view.modelServiceId ?? undefined,
          modelLabel: view.modelLabel,
          capabilities: view.capabilities,
        };
      }),
    };
  }, [linked, agentScenario]);
  const initialState = useMemo(() => createFixtureState(undefined, chatSeed), [chatSeed]);
  return (
    <App
      key={JSON.stringify(scenario)}
      capabilities={capabilities}
      initialState={initialState}
      agentSeed={linked ? selectAgentSeed(linked.session) : agentScenario?.seed}
      agentGateway={linked ? sessionGateway : agentScenario?.gateway}
      stateSeed={stateSeed}
    />
  );
}

export async function renderParityEntry(root: HTMLElement): Promise<void> {
  const params = new URLSearchParams(window.location.search);
  const scenario = scenarioFromId(params.get(SCENARIO_PARAM) ?? DEFAULT_SCENARIO_ID, SCENARIO_GUARDS);
  const directory = await connectArchiveDirectory(scenario);
  function ParityRoot() {
    const chatSeed = useMemo(
      () => (isJ3Scenario(scenario.j3) ? buildChatSeed(scenario.j3) : undefined),
      [scenario.j3],
    );
    return <FixtureProductRoot scenario={scenario} chatSeed={chatSeed} linked={null} directory={directory} />;
  }
  createRoot(root).render(
    <StrictMode>
      <ParityRoot />
    </StrictMode>,
  );
}

export async function renderDevEntry(root: HTMLElement): Promise<void> {
  const store = getDevPreviewStore();
  const scenarioId = new URLSearchParams(window.location.search).get(SCENARIO_PARAM);
  const archived = scenarioId === null ? null : scenarioFromId(scenarioId, SCENARIO_GUARDS);
  if (archived !== null) store.setScenario(archived as Partial<DevScenarioState>);
  const directory = archived === null ? undefined : await connectArchiveDirectory(archived);
  function DevRoot() {
    const storeScenario = useSyncExternalStore(store.subscribeScenario, store.getScenario);
    const storeSession = useSyncExternalStore(store.subscribeSession, store.getSession);
    const scenario = useMemo<ScenarioSnapshot>(
      () => ({ j2: storeScenario.j2, j3: storeScenario.j3 }),
      [storeScenario.j2, storeScenario.j3],
    );
    const linked = useMemo<LinkedComposition | null>(
      () => (new URLSearchParams(window.location.search).get(SCENARIO_PARAM) !== null
        ? null
        : { session: storeSession, dispatchSession: store.dispatchSession }),
      [storeSession],
    );
    const chatSeed = useMemo(
      () => (linked === null && isJ3Scenario(scenario.j3) ? buildChatSeed(scenario.j3) : undefined),
      [linked, scenario.j3],
    );
    return <FixtureProductRoot scenario={scenario} chatSeed={chatSeed} linked={linked} directory={directory} />;
  }
  const { ensureDevToolsContainer, mountDevTools } = await import('./tools');
  mountDevTools(ensureDevToolsContainer(root), createFixtureDevToolsContext());
  createRoot(root).render(
    <StrictMode>
      <DevRoot />
    </StrictMode>,
  );
}
