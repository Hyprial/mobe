/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.5, §2.7):
 * - A route without a device id, or with the current device's id, is the current device. Its page does not wait
 *   for the device list: the daemon reads drive it, and the list only adds the system and uptime facts.
 * - Another device needs the list. While it loads the page loads; a failed read is an error with a retry; a list
 *   without that id, or no list port at all, is 「找不到这台设备」 with a way back to the devices.
 * - Remote devices show presence, version and system from the list, the agent count only, and every section as
 *   「到该设备上管理」. There is no restart and no 「移除设备」 on any device (owner rulings 26 and 31).
 * - The daemon not-ready copy is rewritten so that it reads without the unavailable-copy vocabulary; unknown and
 *   failed keep their wording. A read failure never says the daemon stopped.
 * - Restart is offered only for the current device and only when the caller can observe its outcome
 *   (`canRestart`: the restart port and the shell's beginTransition both exist).
 */
import type { DaemonStatusResult } from '../../../../client/generated/types';
import type { DeviceAgent, DeviceRecord } from '../api/read-validators';
import { THIS_DEVICE, type DevicesSource, type Presence } from '../devices/devices-view-model';
import { formatDuration, formatWhen, platformLabel } from '../shared/format';

export type DeviceSectionLink = 'provider-keys' | 'platforms' | 'diagnostics' | 'updates';

export const SECTION_LABELS: Record<DeviceSectionLink, string> = {
  'provider-keys': '本机模型账号',
  platforms: '平台接入',
  diagnostics: '运行诊断',
  updates: '服务更新与迁移记录',
};

const SECTION_ORDER: readonly DeviceSectionLink[] = ['provider-keys', 'platforms', 'diagnostics', 'updates'];

export type DaemonState =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly status: DaemonStatusResult }
  | { readonly kind: 'not-ready' | 'unknown' | 'failed'; readonly message: string };

export type AgentsState =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly agents: readonly DeviceAgent[] }
  | { readonly kind: 'failed' };

export interface DevicePageInput {
  readonly deviceId: string | null;
  readonly devices: DevicesSource;
  readonly daemon: DaemonState | null;
  readonly agents: AgentsState | null;
  readonly sections: Readonly<Record<DeviceSectionLink, boolean>>;
  readonly canRestart: boolean;
  readonly restart: { readonly confirming: boolean; readonly busy: boolean };
  readonly nowMs: number;
}

export interface DeviceFact {
  readonly label: '系统' | '版本' | '已运行';
  readonly value: string;
}

export type DaemonModel =
  | { readonly kind: 'loading' }
  | { readonly kind: 'ready'; readonly label: string }
  | { readonly kind: 'not-ready' | 'unknown' | 'failed'; readonly message: string };

export type AgentsModel =
  | { readonly kind: 'loading' }
  | { readonly kind: 'list'; readonly rows: readonly DeviceAgent[] }
  | { readonly kind: 'count'; readonly count: number }
  | { readonly kind: 'failed' };

export interface DevicePageViewModel {
  readonly status: 'loading' | 'ready' | 'not-found' | 'error';
  readonly scope: 'current' | 'remote';
  readonly title: string;
  readonly presence: Presence;
  readonly presenceText: string | null;
  readonly offlineBanner: string | null;
  readonly daemon: DaemonModel | null;
  readonly facts: readonly DeviceFact[];
  readonly agents: AgentsModel | null;
  readonly sections: readonly { readonly id: DeviceSectionLink; readonly label: string; readonly manageHere: boolean }[];
  readonly restart: { readonly confirming: boolean; readonly busy: boolean } | null;
}

export interface DevicePageActions {
  readonly onRefresh: () => void;
  readonly onRetryDevices: () => void;
  readonly onBackToDevices: () => void;
  readonly onOpenSection: (section: DeviceSectionLink) => void;
  readonly onOpenAgent: (agentId: string) => void;
  readonly onAskRestart?: () => void;
  readonly onConfirmRestart?: () => void;
  readonly onCancelRestart: () => void;
}

export function daemonLabel(status: DaemonStatusResult): string {
  if (status.network === 'waiting') return '运行中 · 正在等网络';
  if (status.network === 'untrusted') return '运行中 · 网络需要登录，或本机时间不准';
  return status.phase === 'reconciled' ? '运行中 · 恢复完成' : '运行中';
}

function findRecord(input: DevicePageInput): DeviceRecord | null {
  if (input.devices.kind !== 'list') return null;
  return input.devices.devices.find((device) => (input.deviceId === null ? device.current : device.deviceId === input.deviceId)) ?? null;
}

function isCurrent(input: DevicePageInput, record: DeviceRecord | null): boolean {
  if (input.deviceId === null) return true;
  return record?.current === true;
}

function lastSeen(record: DeviceRecord, nowMs: number): string {
  return record.lastSeenAtMs === null ? '离线' : `离线 · 上次在线 ${formatWhen(record.lastSeenAtMs, nowMs)}`;
}

function recordFacts(record: DeviceRecord | null, version: string | null, nowMs: number): DeviceFact[] {
  const facts: DeviceFact[] = [];
  if (record) facts.push({ label: '系统', value: platformLabel(record.platform) });
  const shown = version ?? record?.version ?? null;
  if (shown !== null) facts.push({ label: '版本', value: shown });
  if (record && record.presence !== 'offline' && record.startedAtMs !== null) {
    facts.push({ label: '已运行', value: formatDuration(nowMs - record.startedAtMs) });
  }
  return facts;
}

function daemonModel(daemon: DaemonState | null): DaemonModel | null {
  if (daemon === null) return null;
  if (daemon.kind === 'ready') return { kind: 'ready', label: daemonLabel(daemon.status) };
  return daemon;
}

function agentsModel(agents: AgentsState | null): AgentsModel | null {
  if (agents === null) return null;
  if (agents.kind === 'ready') return { kind: 'list', rows: agents.agents };
  return agents;
}

const EMPTY: Omit<DevicePageViewModel, 'status' | 'title'> = {
  scope: 'remote', presence: 'unknown', presenceText: null, offlineBanner: null,
  daemon: null, facts: [], agents: null, sections: [], restart: null,
};

export function toDevicePageViewModel(input: DevicePageInput): DevicePageViewModel {
  const record = findRecord(input);
  if (isCurrent(input, record)) {
    const version = input.daemon?.kind === 'ready' ? input.daemon.status.version : null;
    return {
      status: 'ready',
      scope: 'current',
      title: record?.name || THIS_DEVICE,
      presence: 'online',
      presenceText: null,
      offlineBanner: null,
      daemon: daemonModel(input.daemon),
      facts: recordFacts(record, version, input.nowMs),
      agents: agentsModel(input.agents),
      sections: SECTION_ORDER.filter((id) => input.sections[id]).map((id) => ({ id, label: SECTION_LABELS[id], manageHere: true })),
      restart: input.canRestart ? input.restart : null,
    };
  }
  if (input.devices.kind === 'loading') return { ...EMPTY, status: 'loading', title: '设备' };
  if (input.devices.kind === 'error') return { ...EMPTY, status: 'error', title: '设备' };
  if (!record) return { ...EMPTY, status: 'not-found', title: '找不到这台设备' };
  const offline = record.presence === 'offline';
  return {
    status: 'ready',
    scope: 'remote',
    title: record.name || record.deviceId,
    presence: record.presence,
    presenceText: offline ? lastSeen(record, input.nowMs) : record.presence === 'online' ? '在线' : '在线状态未知',
    offlineBanner: offline
      ? `设备离线：${record.lastSeenAtMs === null ? '还没有上次在线的记录' : `上次在线 ${formatWhen(record.lastSeenAtMs, input.nowMs)}`}。`
      : null,
    daemon: null,
    facts: recordFacts(record, null, input.nowMs),
    agents: record.agentCount === null ? null : { kind: 'count', count: record.agentCount },
    sections: SECTION_ORDER.map((id) => ({ id, label: SECTION_LABELS[id], manageHere: false })),
    restart: null,
  };
}
