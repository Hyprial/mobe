/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.4, §2.2):
 * - One read per mount and per retry, aborted on unmount or a newer read; a stale answer never lands.
 * - With a device list port only that list is read. Without it the fallback reads daemon.status and agent.list
 *   side by side; each one that fails or is absent leaves its part of the subtitle out.
 * - The clock is read when the list arrives, so relative times are stable for one render of the popover.
 * - A route may name this machine by its id (a P5 deep link does). useCurrentDeviceMatch reads the device list
 *   only for such a route and says whether the id is the current device (critic-509 M1, 2026-12-09); without a
 *   list, or when the list fails, the id is another device.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { DeviceApis } from '../api/device-apis';
import {
  deviceLabelFrom,
  toDevicesViewModel,
  type DevicesActions,
  type DevicesSource,
  type DevicesViewModel,
} from './devices-view-model';

async function readSource(apis: DeviceApis, signal: AbortSignal): Promise<DevicesSource> {
  if (apis.devices) {
    try {
      return { kind: 'list', devices: await apis.devices(signal) };
    } catch {
      return { kind: 'error' };
    }
  }
  const [status, agents] = await Promise.allSettled([
    apis.status ? apis.status(signal) : Promise.reject(new Error('absent')),
    apis.agents ? apis.agents(signal) : Promise.reject(new Error('absent')),
  ]);
  return {
    kind: 'fallback',
    daemonRead: status.status === 'fulfilled',
    version: status.status === 'fulfilled' ? status.value.version : null,
    agentCount: agents.status === 'fulfilled' ? agents.value.length : null,
  };
}

export function useDevicesSource(apis: DeviceApis | undefined) {
  const [state, setState] = useState<{ source: DevicesSource; nowMs: number }>({ source: { kind: 'loading' }, nowMs: 0 });
  const generation = useRef(0);
  const pending = useRef<AbortController | null>(null);
  const read = useCallback(async () => {
    if (!apis) return;
    const current = ++generation.current;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setState({ source: { kind: 'loading' }, nowMs: 0 });
    const source = await readSource(apis, controller.signal);
    if (current === generation.current && !controller.signal.aborted) setState({ source, nowMs: Date.now() });
  }, [apis]);
  useEffect(() => {
    void read();
    return () => {
      ++generation.current;
      pending.current?.abort();
    };
  }, [read]);
  return { ...state, retry: read };
}

export function useDevicesController(
  apis: DeviceApis,
  onOpenDevice: (deviceId: string | null) => void,
): { readonly model: DevicesViewModel; readonly actions: DevicesActions } {
  const { source, nowMs, retry } = useDevicesSource(apis);
  return {
    model: toDevicesViewModel(source, nowMs),
    actions: { onOpenDevice, onRetry: () => void retry() },
  };
}

export type CurrentDeviceMatch = 'current' | 'other' | 'reading';

export function useCurrentDeviceMatch(apis: DeviceApis | undefined, deviceId: string | null): CurrentDeviceMatch {
  const { source } = useDevicesSource(deviceId === null ? undefined : apis);
  if (deviceId === null) return 'current';
  if (source.kind === 'loading') return 'reading';
  return source.kind === 'list' && source.devices.some((device) => device.current && device.deviceId === deviceId)
    ? 'current'
    : 'other';
}

export function useDeviceLabel(apis: DeviceApis | undefined, localDeviceId?: string | null): string | null {
  const { source } = useDevicesSource(apis);
  return apis ? deviceLabelFrom(source, localDeviceId) : null;
}
