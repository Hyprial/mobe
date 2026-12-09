/**
 * Decision record (GUI deep modules C3, 2026-11-08): development composition
 * root. The fixture state, contract mocks, legacy scenario seeds and the
 * linked development session that used to be composed inside the formal `App`
 * are concentrated here; `DevPreviewApp` and tests that need fixture data
 * render this component. The non-fixture branch (plain unavailable)
 * delegates to the formal `App`, so preview and product share one
 * shell and one set of pages and no presentation is duplicated. Composition
 * props are fixed per mount: entries remount through React keys when the
 * scenario changes, and the branch decision itself uses no hooks.
- Retired surfaces (GUI rework F-d1, 2026-12-08): the first-run wizard, its
  actions and chat contract, the provider login-file mock, the development
  settings APIs and the organization/machine/topology injections were deleted
  with their pages. A fixture composition supplies only the fixture account
  actions (so the retained pages preview as signed in) unless the caller
  injects capabilities; business actions stay session actions.
- Old chat paths (GUI rework P1 layer G, 2026-12-09): the live runtime
  (`liveClient`), the chat contract runtime (`agentChatScenario`) and the
  timer-driven chat simulation are deleted with the old chat pages; a fixture
  composition chats only through capabilities it is given.
 */
import { GuiCapabilitiesProvider, type GuiCapabilities } from '../app/capabilities';
import { useMemo, useReducer, useRef } from 'react';
import { AppShell } from '../app/AppShell';
import { BackendProvider } from '../app/backend';
import { App } from '../App';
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
  /** Explicit fixture composition: development builds render the fixtures instead of the given capabilities. */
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
  const { capabilities, dataMode, session } = props;
  const fixture = import.meta.env.DEV && dataMode === 'fixture';
  if (!fixture && session === undefined) {
    return <App capabilities={capabilities} />;
  }
  return <SessionFixtureComposition {...props} fixture={fixture} />;
}

function SessionFixtureComposition({
  capabilities,
  fixture,
  chatSeed,
  agentSeed,
  agentGateway,
  session,
  onSessionAction,
}: FixtureAppProps & { readonly fixture: boolean }) {
  const fixtureCapabilities = useMemo<GuiCapabilities>(
    () => Object.freeze({ account: createFixtureAccountActions() }),
    [],
  );
  const [state, dispatch] = useReducer(
    fixture ? fixtureAppReducer : appReducer,
    undefined,
    () => (fixture ? createFixtureState(undefined, chatSeed) : createEmptyState()),
  );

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
      state={effectiveState}
      dispatch={dispatch}
      agentSeed={session ? selectAgentSeed(session) : agentSeed}
      agentGateway={sessionGateway ?? agentGateway}
    />
    </GuiCapabilitiesProvider>
    </BackendProvider>
  );
}
