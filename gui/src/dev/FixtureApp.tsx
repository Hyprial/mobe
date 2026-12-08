/**
 * Decision record (GUI deep modules C3, 2026-11-08): development composition
 * root. The fixture state, contract mocks, legacy scenario seeds and the
 * linked development session that used to be composed inside the formal `App`
 * are concentrated here; `DevPreviewApp` and tests that need fixture data
 * render this component. Non-fixture branches (live runtime, plain
 * unavailable) delegate to the formal `App`, so preview and product share one
 * shell and one set of pages and no presentation is duplicated. Composition
 * props are fixed per mount: entries remount through React keys when the
 * scenario changes, and the branch decision itself uses no hooks.
- Retired surfaces (GUI rework F-d1, 2026-12-08): the first-run wizard, its
  actions and chat contract, the provider login-file mock, the development
  settings APIs and the organization/machine/topology injections were deleted
  with their pages. A fixture composition supplies only the fixture account
  actions (so the retained pages preview as signed in) unless the caller
  injects capabilities; business actions stay session actions.
 */
import type { AgentChatScenario } from './mock/agent-chat';
import { useChatContractRuntime } from './mock/use-contract-runtime';
import { GuiCapabilitiesProvider, type GuiCapabilities } from '../app/capabilities';
import { useMemo, useReducer, useRef } from 'react';
import { AppShell } from '../app/AppShell';
import { BackendProvider } from '../app/backend';
import type { LivePort } from '../adapters/live';
import { App } from '../App';
import { useChatSimulation } from '../features/chat';
import { appReducer, createEmptyState } from '../state/appReducer';
import { createFixtureAccountActions, createFixtureState, fixtureAppReducer } from './fixtures/fixture-state';
import type { ChatSeed } from '../state/types';
import type { AgentSeed } from '../state/agent-selectors';
import type { AgentMutationGateway } from '../features/agents';
import type { LinkedSession, SessionAction } from './session/session-types';
import { createSessionAgentGateway } from './session/linked-gateways';
import {
  selectAgentSeed,
  selectChatSeed,
  selectConnections,
  selectChatTargets,
} from './session/session-selectors';

export interface FixtureAppProps {
  readonly capabilities?: GuiCapabilities;
  readonly liveClient?: LivePort;
  readonly agentChatScenario?: AgentChatScenario;
  /** Explicit fixture composition suppresses the live backend. */
  readonly dataMode?: 'fixture';
  /** Test/development chat data. */
  readonly chatSeed?: ChatSeed;
  /** Test/development Agent data. */
  readonly agentSeed?: AgentSeed;
  /** Test/development write gateway. */
  readonly agentGateway?: AgentMutationGateway;
  /** Continuous development session. */
  readonly session?: LinkedSession;
  readonly onSessionAction?: (action: SessionAction) => void;
}

export function FixtureApp(props: FixtureAppProps = {}) {
  const { capabilities, liveClient, dataMode, session } = props;
  // A live runtime or an explicitly non-fixture composition keeps the formal
  // behaviour: no session, no seeds, no fallback data. The development
  // session and write gateways are never evidence about the trusted host.
  const fixture = import.meta.env.DEV && dataMode === 'fixture';
  const liveComposition = dataMode === undefined && liveClient !== undefined;
  if (liveComposition || (!fixture && session === undefined)) {
    return <App capabilities={capabilities} liveClient={liveClient} />;
  }
  return <SessionFixtureComposition {...props} fixture={fixture} />;
}

function SessionFixtureComposition({
  capabilities,
  agentChatScenario,
  fixture,
  chatSeed,
  agentSeed,
  agentGateway,
  session,
  onSessionAction,
}: FixtureAppProps & { readonly fixture: boolean }) {
  const chatContract = useChatContractRuntime(fixture ? agentChatScenario : undefined);
  const fixtureCapabilities = useMemo<GuiCapabilities>(
    () => Object.freeze({ account: createFixtureAccountActions() }),
    [],
  );
  const [state, dispatch] = useReducer(
    fixture ? fixtureAppReducer : appReducer,
    undefined,
    () => (fixture ? createFixtureState(undefined, chatSeed) : createEmptyState()),
  );

  useChatSimulation(state, dispatch, fixture && !chatContract);

  const sessionRef = useRef(session);
  sessionRef.current = session;
  const sessionGateway = useRef(
    session && onSessionAction
      ? createSessionAgentGateway(() => sessionRef.current as LinkedSession, onSessionAction)
      : undefined,
  ).current;

  const linkedChat = session ? selectChatSeed(session) : chatSeed;
  const effectiveState = session
    ? {
        ...state,
        threads: linkedChat?.threads ?? state.threads,
        connections: selectConnections(session),
        targets: selectChatTargets(session),
      }
    : state;

  return (
    <BackendProvider value={{ status: 'unavailable' }}>
    <GuiCapabilitiesProvider value={capabilities ?? fixtureCapabilities}>
    <AppShell
      chatContract={chatContract}
      state={effectiveState}
      dispatch={dispatch}
      agentSeed={session ? selectAgentSeed(session) : agentSeed}
      agentGateway={sessionGateway ?? agentGateway}
    />
    </GuiCapabilitiesProvider>
    </BackendProvider>
  );
}
