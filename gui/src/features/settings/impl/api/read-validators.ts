/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §2.2, §3.1, §3.3):
 * - The daemon.status, upgrade.steps.status and top.snapshot checks moved here from read-adapters and
 *   diagnostic/api unchanged; a step id the GUI does not name keeps its raw `key` so a later label can use it.
 * - user.device.list, autoupdate.history and daemon.restart are checked to the declared shape and fail with one
 *   `*_RESULT_INVALID` code; nothing is guessed from a malformed result.
 * - agent.list is projected to id, name and whether the agent runs. Running means a run state of idle, in-turn,
 *   starting or stopping; `status` is the configuration state, so an agent without a run state is not running.
 */
import type {
  AgentListResult,
  AutoupdateHistoryResult,
  DaemonRestartResult,
  DaemonStatusResult,
  UpgradeStepsStatusResult,
  UserDeviceListResult,
} from '../../../../client/generated/types';

export type DeviceRecord = UserDeviceListResult['devices'][number];
export type HistoryEntry = AutoupdateHistoryResult['entries'][number];

export interface DeviceAgent {
  readonly agentId: string;
  readonly name: string;
  readonly running: boolean;
}

export interface UpgradeStep {
  readonly id: 'mcp-entry-v1' | 'autoupdate-timer-v1' | 'other';
  readonly key: string;
  readonly state: 'pending' | 'done' | 'failed' | 'unknown';
  readonly attempts: number;
  readonly updatedAt: string | null;
  readonly hasDetail: boolean;
}

export interface UpgradeStepsView {
  readonly steps: readonly UpgradeStep[];
  readonly legacyFileCount: number;
  readonly legacyProcessCount: number;
}

export interface DiagnosticSnapshot {
  readonly observedAtMs: number | null;
  readonly actorCount: number;
  readonly strandedCount: number;
}

export interface RestartReceipt {
  readonly operationId: string;
  readonly replayed: boolean;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function isTime(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 && value <= 8.64e15;
}

function isCount(value: unknown): value is number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

export function checkDaemonStatus(result: unknown): DaemonStatusResult {
  if (!isObject(result) || result.running !== true || typeof result.version !== 'string'
    || (result.phase !== 'serving' && result.phase !== 'reconciled')) {
    throw new Error('DAEMON_STATUS_RESULT_INVALID');
  }
  return result as unknown as DaemonStatusResult;
}

export function checkUpgradeSteps(result: UpgradeStepsStatusResult | null | undefined): UpgradeStepsView {
  if (!result || !Array.isArray(result.steps) || !Array.isArray(result.legacyArgvFiles)
    || !Array.isArray(result.legacyProcesses)) throw new Error('UPGRADE_STEPS_RESULT_INVALID');
  const steps = result.steps.map((step): UpgradeStep => {
    if (!step || typeof step.id !== 'string' || !isCount(step.attempts)
      || (step.updatedAt !== null && typeof step.updatedAt !== 'string')
      || (step.detail !== null && typeof step.detail !== 'string')) {
      throw new Error('UPGRADE_STEPS_RESULT_INVALID');
    }
    return {
      id: step.id === 'mcp-entry-v1' || step.id === 'autoupdate-timer-v1' ? step.id : 'other',
      key: step.id,
      state: step.state === 'pending' || step.state === 'done' || step.state === 'failed' ? step.state : 'unknown',
      attempts: step.attempts,
      updatedAt: step.updatedAt,
      hasDetail: step.detail !== null,
    };
  });
  return { steps, legacyFileCount: result.legacyArgvFiles.length, legacyProcessCount: result.legacyProcesses.length };
}

export function checkSnapshot(result: unknown): DiagnosticSnapshot {
  if (!isObject(result) || !isObject(result.daemon) || !isObject(result.quota)
    || !Array.isArray(result.actors) || !result.actors.every(isObject)
    || !Array.isArray(result.stranded) || !result.stranded.every(isObject)
    || (result.nowMs !== undefined && !isTime(result.nowMs))) {
    throw new Error('DIAGNOSTIC_RESULT_INVALID');
  }
  return {
    observedAtMs: typeof result.nowMs === 'number' ? result.nowMs : null,
    actorCount: result.actors.length,
    strandedCount: result.stranded.length,
  };
}

const PLATFORMS = new Set(['linux', 'macos', 'other', 'windows']);
const PRESENCE = new Set(['offline', 'online', 'unknown']);

export function checkDeviceList(result: unknown): readonly DeviceRecord[] {
  if (!isObject(result) || !Array.isArray(result.devices)) throw new Error('DEVICE_LIST_RESULT_INVALID');
  return result.devices.map((device: unknown): DeviceRecord => {
    if (!isObject(device) || typeof device.deviceId !== 'string' || device.deviceId === ''
      || typeof device.name !== 'string' || typeof device.current !== 'boolean'
      || typeof device.platform !== 'string' || !PLATFORMS.has(device.platform)
      || typeof device.presence !== 'string' || !PRESENCE.has(device.presence)
      || (device.lastSeenAtMs !== null && !isTime(device.lastSeenAtMs))
      || (device.startedAtMs !== null && !isTime(device.startedAtMs))
      || (device.agentCount !== null && !isCount(device.agentCount))
      || (device.version !== null && typeof device.version !== 'string')) {
      throw new Error('DEVICE_LIST_RESULT_INVALID');
    }
    return device as unknown as DeviceRecord;
  });
}

const KINDS = new Set(['auto-update', 'install', 'manual-update', 'migration']);

export function checkHistory(result: unknown): readonly HistoryEntry[] {
  if (!isObject(result) || !Array.isArray(result.entries)) throw new Error('AUTOUPDATE_HISTORY_RESULT_INVALID');
  return result.entries.map((entry: unknown): HistoryEntry => {
    if (!isObject(entry) || typeof entry.version !== 'string' || !isTime(entry.atMs)
      || typeof entry.kind !== 'string' || !KINDS.has(entry.kind)
      || (entry.stepId !== null && typeof entry.stepId !== 'string')) {
      throw new Error('AUTOUPDATE_HISTORY_RESULT_INVALID');
    }
    return entry as unknown as HistoryEntry;
  });
}

const RUNNING = new Set(['idle', 'in-turn', 'starting', 'stopping']);

export function projectAgents(result: AgentListResult | null | undefined): readonly DeviceAgent[] {
  if (!result || !Array.isArray(result.agents)) throw new Error('AGENT_LIST_RESULT_INVALID');
  return result.agents.map((agent): DeviceAgent => {
    if (!agent || typeof agent.actor !== 'string' || agent.actor === '') throw new Error('AGENT_LIST_RESULT_INVALID');
    const agentId = typeof agent.agentId === 'string' && agent.agentId !== '' ? agent.agentId : agent.actor;
    const name = typeof agent.displayName === 'string' && agent.displayName !== '' ? agent.displayName : agent.actor;
    return { agentId, name, running: RUNNING.has(agent.runState?.baseState ?? '') };
  });
}

export function checkRestart(result: DaemonRestartResult | null | undefined): RestartReceipt {
  if (!result || typeof result.operationId !== 'string' || result.operationId === ''
    || typeof result.replayed !== 'boolean' || result.state !== 'accepted') {
    throw new Error('DAEMON_RESTART_RESULT_INVALID');
  }
  return { operationId: result.operationId, replayed: result.replayed };
}
