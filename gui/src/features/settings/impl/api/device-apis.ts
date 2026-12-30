/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §2.2, §1.5, §3.1, §3.3):
 * - createDeviceApis is built in the route's createPorts from the connection. Each port exists only when the
 *   served catalog admits its method; a refused method leaves the port undefined so its control is not drawn.
 * - restart makes a fresh idempotency key for each confirmation (16 random bytes, base64url, 22 characters).
 *   When the outcome is unknown it resends once with the same key; the daemon answers the replay with
 *   `replayed: true`. A dispatched refusal is never resent.
 * - A restart answer that fails the shape check may still have been accepted, so it is reported as
 *   DAEMON_RESTART_RESULT_INVALID with dispatch `unknown` and not resent; the page says the outcome is unknown
 *   rather than that the restart failed (critic-509 m1, 2026-12-09).
 * - Reads pass their AbortSignal through; log.page sends a cursor only when there is one.
 */
import { ClientError, EnvelopeError, accessRefusal, type MethodAccess } from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';
import type { AutoupdateCheckResult, AutoupdateConfigureParams, AutoupdateConfigureResult, AutoupdateStatusResult, DaemonRestartResult, DaemonStatusResult, LogPageResult } from '../../../../client/generated/types';
import {
  checkDaemonStatus,
  checkDeviceList,
  checkHistory,
  checkRestart,
  checkSnapshot,
  checkUpgradeSteps,
  projectAgents,
  type DeviceAgent,
  type DeviceRecord,
  type DiagnosticSnapshot,
  type HistoryEntry,
  type RestartReceipt,
  type UpgradeStepsView,
} from './read-validators';

export type UpdateChange = { enabled: boolean } | { track: NonNullable<AutoupdateConfigureParams['track']> };

export interface DeviceApis {
  readonly devices?: (signal?: AbortSignal) => Promise<readonly DeviceRecord[]>;
  readonly status?: (signal?: AbortSignal) => Promise<DaemonStatusResult>;
  readonly agents?: (signal?: AbortSignal) => Promise<readonly DeviceAgent[]>;
  readonly autoupdate?: (signal?: AbortSignal) => Promise<AutoupdateStatusResult>;
  readonly checkUpdate?: (signal?: AbortSignal) => Promise<AutoupdateCheckResult>;
  readonly configureUpdate?: (change: UpdateChange) => Promise<AutoupdateConfigureResult>;
  readonly steps?: (signal?: AbortSignal) => Promise<UpgradeStepsView>;
  readonly history?: (signal?: AbortSignal) => Promise<readonly HistoryEntry[]>;
  readonly diagnostic?: (signal?: AbortSignal) => Promise<DiagnosticSnapshot>;
  readonly logs?: (cursor?: string, signal?: AbortSignal) => Promise<LogPageResult>;
  readonly restart?: () => Promise<RestartReceipt>;
}

export interface DeviceApisInput {
  readonly client: GeneratedClient;
  readonly methodAccess?: MethodAccess;
}

function restartKey(): string {
  const bytes = new Uint8Array(16);
  globalThis.crypto.getRandomValues(bytes);
  let text = '';
  for (const byte of bytes) text += String.fromCharCode(byte);
  return btoa(text).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

function restartResultInvalid(): EnvelopeError {
  return new EnvelopeError('DAEMON_RESTART_RESULT_INVALID', 'daemon.restart answered with a malformed result', {
    method: 'daemon.restart',
    requestId: null,
    status: null,
    dispatch: 'unknown',
    catalogDigest: null,
    attempts: 1,
    startedAt: Date.now(),
    durationMs: 0,
  });
}

function outcomeUnknown(error: unknown): boolean {
  return error instanceof ClientError && (error.dispatch === 'unknown' || error.code === 'SUBMIT_OUTCOME_UNKNOWN');
}

export function createDeviceApis({ client, methodAccess }: DeviceApisInput): DeviceApis {
  const admits = (method: string) => accessRefusal(methodAccess, method) === null;
  const restart = async (): Promise<RestartReceipt> => {
    const params = { idempotencyKey: restartKey() };
    let result: DaemonRestartResult;
    try {
      result = await client.daemon.restart(params);
    } catch (error) {
      if (!outcomeUnknown(error)) throw error;
      result = await client.daemon.restart(params);
    }
    try {
      return checkRestart(result);
    } catch {
      throw restartResultInvalid();
    }
  };
  return {
    ...(admits('user.device.list') ? {
      devices: async (signal?: AbortSignal) => checkDeviceList(await client.user.device.list({}, { signal })),
    } : {}),
    ...(admits('daemon.status') ? {
      status: async (signal?: AbortSignal) => checkDaemonStatus(await client.daemon.status({}, { signal })),
    } : {}),
    ...(admits('agent.list') ? {
      agents: async (signal?: AbortSignal) => projectAgents(await client.agent.list({}, { signal })),
    } : {}),
    ...(admits('autoupdate.status') ? {
      autoupdate: (signal?: AbortSignal) => client.autoupdate.status({}, { signal }),
    } : {}),
    ...(admits('autoupdate.check') ? {
      checkUpdate: (signal?: AbortSignal) => client.autoupdate.check({}, { signal }),
    } : {}),
    ...(admits('autoupdate.configure') ? {
      configureUpdate: (change: UpdateChange) => client.autoupdate.configure(change),
    } : {}),
    ...(admits('upgrade.steps.status') ? {
      steps: async (signal?: AbortSignal) => checkUpgradeSteps(await client.upgrade.steps.status({}, { signal })),
    } : {}),
    ...(admits('autoupdate.history') ? {
      history: async (signal?: AbortSignal) => checkHistory(await client.autoupdate.history({}, { signal })),
    } : {}),
    ...(admits('top.snapshot') ? {
      diagnostic: async (signal?: AbortSignal) => checkSnapshot(await client.top.snapshot({}, { signal })),
    } : {}),
    ...(admits('log.page') ? {
      logs: (cursor?: string, signal?: AbortSignal) =>
        client.log.page({ limit: 20, ...(cursor === undefined ? {} : { cursor }) }, { signal }),
    } : {}),
    ...(admits('daemon.restart') ? { restart } : {}),
  };
}
