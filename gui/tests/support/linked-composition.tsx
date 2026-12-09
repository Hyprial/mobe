/*
 * Decision record: the linked development composition as a unit-test harness. It mirrors the entry's linked mode
 * (session-backed Agent and chat models) without the floating tools or the hash-driven store, so product-flow
 * tests stay deterministic.
 */
import { useMemo, useReducer, useRef } from 'react';
import { App } from '../../src/App';
import { DEMO_BASELINE } from './demo-baseline';
import { createInitialSession } from '../../src/dev/session/initial-session';
import {
  applyJ4Scenario,
  applyJ10Scenario,
  type J4Scenario,
  type J10Scenario,
} from '../../src/dev/remaining-scenarios';
import { createSessionAgentGateway } from '../../src/dev/session/linked-gateways';
import { SessionToolbar } from '../../src/dev/SessionToolbar';
import { createFixtureAccountActions } from '../../src/dev/fixtures/fixture-state';
import { sessionReducer } from '../../src/dev/session/session-reducer';
import type { LinkedSession, SessionAction } from '../../src/dev/session/session-types';
import {
  selectAgentSeed,
  selectChatSeed,
  selectChatTargets,
  selectConnections,
} from '../../src/dev/session/session-selectors';

export function LinkedPreviewComposition({
  j4 = 'ready',
  j10 = 'ready',
}: {
  readonly j4?: J4Scenario;
  readonly j10?: J10Scenario;
} = {}) {
  const [session, dispatch] = useReducer(sessionReducer, undefined, () =>
    applyJ4Scenario(applyJ10Scenario(createInitialSession(), j10), j4),
  );
  const sessionRef = useRef(session);
  sessionRef.current = session;
  const dispatchSession = (action: SessionAction) => dispatch(action);
  const sessionGateway = useMemo(
    () => createSessionAgentGateway(() => sessionRef.current as LinkedSession, dispatchSession),
    [],
  );
  const capabilities = useMemo(
    () => Object.freeze({ account: createFixtureAccountActions() }),
    [],
  );
  return (
    <>
    <App
      baseline={DEMO_BASELINE}
      capabilities={capabilities}
      stateSeed={{
        targets: selectChatTargets(session),
        connections: selectConnections(session),
        threads: selectChatSeed(session)?.threads,
      }}
      agentSeed={selectAgentSeed(session)}
      agentGateway={sessionGateway}
    />
      <SessionToolbar session={session} onAction={dispatchSession} />
    </>
  );
}
