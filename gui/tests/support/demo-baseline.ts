import type { AppState, ChatSeed } from '../../src/state/types';
import type { GuiCapabilities } from '../../src/app/capabilities';
import type { StateBaseline } from '../../src/state/appReducer';
import type { AccountActions } from '../../src/features/account';
import { createFixtureState } from '../../src/dev/fixtures/fixture-state';
import { createGeneratedClient } from '../../src/client/generated';
import {
  FIXTURE_AGENTS,
  FIXTURE_CONNECTIONS,
  FIXTURE_THREADS,
} from '../../src/dev/fixtures/demo';
import { stubAccountActions } from './account-actions';

export const DEMO_BASELINE: StateBaseline = {
  targets: FIXTURE_AGENTS,
  connections: FIXTURE_CONNECTIONS,
  threads: FIXTURE_THREADS,
};

export function authenticatedTestActions(): AccountActions {
  return {
    ...stubAccountActions(),
    getAccountState: async () => ({
      account: { status: 'authenticated', owner: 'test@example.invalid' },
      device: { status: 'ready' },
    }),
  };
}

export const AUTHENTICATED_TEST_CAPABILITIES: GuiCapabilities = { account: authenticatedTestActions() };

export function demoFixtureState(chatSeed: ChatSeed = {}): AppState {
  return createFixtureState(undefined, chatSeed);
}

export function signedInDeviceCapabilities(): GuiCapabilities {
  const answers: Readonly<Record<string, unknown>> = {
    'daemon.status': { phase: 'serving', running: true, version: 'test' },
    'top.snapshot': { daemon: {}, quota: {}, actors: [], stranded: [] },
  };
  const client = createGeneratedClient({
    invoke: async <TResult>(method: string): Promise<TResult> => {
      if (!(method in answers)) throw new Error(`unexpected method ${method}`);
      return answers[method] as TResult;
    },
  });
  return {
    account: authenticatedTestActions(),
    client,
    methodAccess: (method) => (method in answers
      ? { available: true } : { available: false, code: 'METHOD_NOT_FOUND' }),
  };
}
