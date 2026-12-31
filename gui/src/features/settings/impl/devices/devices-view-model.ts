/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.4, §2.7):
 * - The popover lists the device list with the current device first. Counts in the heading are shown only for
 *   a complete list (「我的设备 3 台 · 2 在线」).
 * - Without a device list port the popover falls back to one row for this device: 「这台设备」 with the daemon
 *   version and the agent count when those reads answer. The row is online only when daemon.status answered;
 *   otherwise its presence is unknown (critic-509 m4, 2026-12-09).
 * - A failed device list read is an error with a retry and is never shown as an empty list.
 * - The sidebar label is the current row's name from the list; the fallback row has no name, so it is null.
 */
import type { DeviceRecord } from '../api/read-validators';
import { formatWhen, platformLabel } from '../shared/format';

export type Presence = 'online' | 'offline' | 'unknown';

export const THIS_DEVICE = '这台设备';

export type DevicesSource =
  | { readonly kind: 'loading' }
  | { readonly kind: 'error' }
  | { readonly kind: 'list'; readonly devices: readonly DeviceRecord[] }
  | { readonly kind: 'fallback'; readonly daemonRead: boolean; readonly version: string | null; readonly agentCount: number | null };

export interface DeviceRowModel {
  readonly deviceId: string | null;
  readonly title: string;
  readonly current: boolean;
  readonly presence: Presence;
  readonly subtitle: string;
  readonly settingsLabel: string;
}

export interface DevicesViewModel {
  readonly status: 'loading' | 'ready' | 'error';
  readonly heading: string;
  readonly rows: readonly DeviceRowModel[];
}

export interface DevicesActions {
  readonly onOpenDevice: (deviceId: string | null) => void;
  readonly onRetry: () => void;
}

function agentPart(count: number | null): string | null {
  return count === null ? null : `${count} 个 Agent`;
}

function deviceSubtitle(device: DeviceRecord, nowMs: number): string {
  if (device.presence === 'offline') {
    return device.lastSeenAtMs === null ? '离线' : `离线 · 上次在线 ${formatWhen(device.lastSeenAtMs, nowMs)}`;
  }
  return [platformLabel(device.platform), agentPart(device.agentCount)].filter(Boolean).join(' · ');
}

function deviceRow(device: DeviceRecord, nowMs: number): DeviceRowModel {
  const title = device.name || (device.current ? THIS_DEVICE : device.deviceId);
  return {
    deviceId: device.deviceId,
    title,
    current: device.current,
    presence: device.presence,
    subtitle: deviceSubtitle(device, nowMs),
    settingsLabel: `${title} 的设置`,
  };
}

export function toDevicesViewModel(source: DevicesSource, nowMs: number): DevicesViewModel {
  if (source.kind === 'loading') return { status: 'loading', heading: '我的设备', rows: [] };
  if (source.kind === 'error') return { status: 'error', heading: '我的设备', rows: [] };
  if (source.kind === 'fallback') {
    const subtitle = [source.version === null ? null : `版本 ${source.version}`, agentPart(source.agentCount)]
      .filter(Boolean).join(' · ');
    return {
      status: 'ready',
      heading: '我的设备',
      rows: [{
        deviceId: null,
        title: THIS_DEVICE,
        current: true,
        presence: source.daemonRead ? 'online' : 'unknown',
        subtitle,
        settingsLabel: `${THIS_DEVICE} 的设置`,
      }],
    };
  }
  const ordered = [...source.devices].sort((left, right) => Number(right.current) - Number(left.current));
  const online = ordered.filter((device) => device.presence === 'online').length;
  return {
    status: 'ready',
    heading: `我的设备 ${ordered.length} 台 · ${online} 在线`,
    rows: ordered.map((device) => deviceRow(device, nowMs)),
  };
}

export function deviceLabelFrom(source: DevicesSource, localDeviceId?: string | null): string | null {
  if (source.kind !== 'list') return null;
  const current = source.devices.find((device) => device.current);
  if (localDeviceId !== undefined && current?.deviceId !== localDeviceId) return null;
  return current && current.name ? current.name : null;
}
