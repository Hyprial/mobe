import type { AppState, ChatSeed } from '../../src/state/types';
import type { GuiCapabilities } from '../../src/app/capabilities';
import type { StateBaseline } from '../../src/state/appReducer';
import type { AccountActions } from '../../src/features/account';
import { createFixtureState } from '../../src/dev/fixtures/fixture-state';
import { createDiagnosticApiFromClient, createSettingsReadApis } from '../../src/features/settings';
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
  const client = {
    daemon: { status: async () => ({ phase: 'serving', running: true, version: 'test' }) },
    autoupdate: { status: async () => ({
      active: false, autoUpgradeEnabled: null, environmentPathDigest: 'digest', lastExitCode: null, lastRun: null,
      lastSkipReason: null, lastTrigger: null, lastTriggeredAt: null, nextRunAt: null, ok: true, pending: false,
      running: false, schedule: [], trigger: 'daemon',
    }) },
    upgrade: { steps: { status: async () => ({ steps: [], legacyArgvFiles: [], legacyProcesses: [], pending: [] }) } },
    log: { page: async () => ({ entries: [], nextCursor: null, order: 'file-offset', partial: false, partialReasons: [], skippedLines: 0, snapshotExpiresInSeconds: 60 }) },
    top: { snapshot: async () => ({ daemon: {}, quota: {}, actors: [], stranded: [] }) },
  };
  const reads = createSettingsReadApis(client as unknown as Parameters<typeof createSettingsReadApis>[0]);
  return {
    account: authenticatedTestActions(),
    localManagement: reads.localManagement,
    upgradeStatus: reads.upgradeStatus,
    logs: reads.logs,
    diagnostic: createDiagnosticApiFromClient(client as unknown as Parameters<typeof createDiagnosticApiFromClient>[0]),
  };
}
