/*
 * Decision record (WP2 store, gui-dev-product-parity-2026-11-09; dev tools
 * seam, PR 4a, 2026-11-14):
 * - The development preview store (scenario snapshot + linked session) is
 *   fixture composition state. It moved out of DevPreviewApp unchanged so the
 *   floating tool layer no longer owns or imports it; the fixture composition
 *   root and the fixture tool contributions are its only consumers.
 * - Retired dimensions (GUI rework F-d1, 2026-12-08): the first-run (j1),
 *   organization (j5), machine (j6), topology (j7) and organization-data
 *   dimensions were deleted with their pages and scenario modules. The two
 *   account/initialisation presets previewed the deleted start page and are
 *   gone with it. They were the only caller of the preset switch that reset
 *   the linked session and mirrored the scenario id into the current URL
 *   (#2727), so that function is deleted too: the scenario id is now only
 *   encoded into the archive link and read back by the entries, and the
 *   preview starts from the plain defaults.
 */
import type { J3Scenario } from '../../chat-scenarios';
import type { J2Scenario } from '../../j2-scenarios';
import { createInitialSession } from '../../session/initial-session';
import {
  applyJ10Scenario,
  applyJ4Scenario,
  type J10Scenario,
  type J4Scenario,
} from '../../remaining-scenarios';
import { sessionReducer } from '../../session/session-reducer';
import type { LinkedSession, SessionAction } from '../../session/session-types';

export interface DevScenarioState {
  readonly j2: J2Scenario;
  readonly j3: J3Scenario;
  readonly j4: J4Scenario;
  readonly j10: J10Scenario;
}

export interface DevPreviewStore {
  getScenario(): DevScenarioState;
  setScenario(patch: Partial<DevScenarioState>): void;
  subscribeScenario(listener: () => void): () => void;
  getSession(): LinkedSession;
  dispatchSession(action: SessionAction): void;
  resetSession(): void;
  subscribeSession(listener: () => void): () => void;
}

const ARCHIVED_DEFAULTS = {
  j2: 'baseline',
  j3: 'baseline',
} as const satisfies Partial<DevScenarioState>;

type ArchivedScenarioKey = keyof typeof ARCHIVED_DEFAULTS;

const INITIAL_SCENARIO: DevScenarioState = {
  ...ARCHIVED_DEFAULTS,
  j4: 'ready',
  j10: 'ready',
};

export function encodeFixtureId(state: DevScenarioState): string {
  const pairs: string[] = [];
  for (const key of Object.keys(ARCHIVED_DEFAULTS) as ArchivedScenarioKey[]) {
    if (state[key] !== ARCHIVED_DEFAULTS[key]) {
      pairs.push(`${key}=${state[key]}`);
    }
  }
  return pairs.length === 0 ? 'default' : pairs.join(';');
}

function createDevPreviewStore(): DevPreviewStore {
  const initial: DevScenarioState = INITIAL_SCENARIO;
  let scenario = initial;
  const initialSession = () => applyJ4Scenario(
    applyJ10Scenario(createInitialSession(), initial.j10),
    initial.j4,
  );
  let session = initialSession();
  const scenarioListeners = new Set<() => void>();
  const sessionListeners = new Set<() => void>();
  return {
    getScenario: () => scenario,
    setScenario: (patch) => {
      scenario = { ...scenario, ...patch };
      scenarioListeners.forEach((listener) => listener());
    },
    subscribeScenario: (listener) => {
      scenarioListeners.add(listener);
      return () => {
        scenarioListeners.delete(listener);
      };
    },
    getSession: () => session,
    dispatchSession: (action) => {
      session = sessionReducer(session, action);
      sessionListeners.forEach((listener) => listener());
    },
    resetSession: () => {
      session = initialSession();
      sessionListeners.forEach((listener) => listener());
    },
    subscribeSession: (listener) => {
      sessionListeners.add(listener);
      return () => {
        sessionListeners.delete(listener);
      };
    },
  };
}

let store: DevPreviewStore | null = null;

export function getDevPreviewStore(): DevPreviewStore {
  store ??= createDevPreviewStore();
  return store;
}

export function resetDevPreviewStore(): void {
  store = null;
}
