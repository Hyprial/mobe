/**
 * Decision record (GUI deep modules C2, 2026-11-08): default fixture data lives
 * in this development module. The formal state module provides only the
 * data-driven state builder; development compositions install
 * `fixtureAppReducer` to keep the historical fixture reset on logout.
- Retired input (GUI rework F-d1, 2026-12-08): the builder no longer takes a
  first-run mode. The first-run page and its state were deleted, so a fixture
  state is always the post-setup state. The account snapshot that the deleted
  first-run fixture actions used to project for the retained pages lives here:
  a development composition without it reads as signed out and the shell shows
  the login-required page instead of the chat and Agent previews. Setup, model
  key and reply-confirmation actions were wizard-only and are not replaced.
 */
import { FIXTURE_AGENTS, FIXTURE_CONNECTIONS, FIXTURE_THREADS } from './demo';
import {
  appReducer,
  createStateFromBaseline,
  type StateBaseline,
  LOGOUT_NOTICE,
} from '../../state/appReducer';
import type { AppAction, AppState, ChatSeed } from '../../state/types';
import type { AccountActions, AccountSnapshot } from '../../features/account';

export const DEFAULT_TARGET_ID = 'agent-squire';

const FIXTURE_BASELINE: StateBaseline = {
  targets: FIXTURE_AGENTS,
  connections: FIXTURE_CONNECTIONS,
  threads: FIXTURE_THREADS,
};

export function createFixtureState(
  baseline: StateBaseline = FIXTURE_BASELINE,
  chatSeed?: ChatSeed,
): AppState {
  const state = createStateFromBaseline(baseline, chatSeed);
  return { ...state, notice: null };
}

export function createFixtureAccountActions(): AccountActions {
  let account = true;
  const snapshot = (): AccountSnapshot => ({
    account: account ? { status: 'authenticated', owner: 'preview@example.invalid' } : { status: 'unauthenticated' },
    device: { status: 'ready' },
  });
  return {
    getAccountState: async () => snapshot(),
    authenticateAccount: async () => {
      account = true;
      return snapshot().account;
    },
    logoutAccount: async () => {
      if (!account) return { status: 'logged-out', message: '模拟：当前没有本机登录。', snapshot: snapshot() };
      account = false;
      return { status: 'logged-out', message: '模拟：已退出本机登录。', snapshot: snapshot() };
    },
    cancelAccount: async () => ({ ok: true, cancelled: true }),
  };
}

/**
 * Development reducer wrapper for fixture/live fallback compositions: logout
 * keeps resetting to the fixture baseline, exactly as before C2. Notice ids
 * keep coming from the formal allocator through the synthetic push-notice.
 */
export function fixtureAppReducer(state: AppState, action: AppAction): AppState {
  if (action.type === 'confirm-logout') {
    const fresh = appReducer(
      createFixtureState(),
      { type: 'push-notice', tone: 'info', text: LOGOUT_NOTICE },
    );
    return { ...fresh, notice: LOGOUT_NOTICE };
  }
  return appReducer(state, action);
}
