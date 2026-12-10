/**
 * Decision record (GUI rework P4 layer B, 2026-12-09; P4-plan §1.5, §3.1):
 * - The daemon.status state machine and its failure mapping come from useLocalManagement: not-dispatched
 *   DAEMON_RESTORING / HTTP_NOT_READY are not-ready, an unknown dispatch is unknown, everything else failed.
 *   The not-ready sentences are reworded so they read without the unavailable-copy vocabulary.
 * - daemon.status and agent.list are this machine's reads; they are read whenever their ports exist and are
 *   shown only for the current device. The device list comes from the same reader the popover uses.
 * - Restart: confirm first, one request per confirmation (the port resends once with the same key when the
 *   outcome is unknown). Accepted → toast and beginTransition. A catalog refusal notifies through
 *   useNotifyUnavailable; an unknown outcome says so and is not resent; anything else reports its code.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { ClientError, DomainError, HttpError, methodRefusal } from '../../../../client';
import { useNotify, useNotifyUnavailable } from '../../../../components/notifications';
import type { DeviceApis } from '../api/device-apis';
import { useDevicesSource } from '../devices/use-devices-controller';
import {
  toDevicePageViewModel,
  type AgentsState,
  type DaemonState,
  type DevicePageActions,
  type DevicePageViewModel,
  type DeviceSectionLink,
} from './device-page-view-model';

export const DAEMON_COPY = {
  restoring: '服务正在恢复，这次没有查询状态。请稍后手动刷新。',
  notReady: '服务状态查询还没准备好，这次没有执行。请稍后手动刷新。',
  unknown: '查询结果未知，不能判断服务是否正在运行。可手动刷新重新查询。',
  failed: '未能读取服务状态。请确认本机服务与访问权限后重试；这不表示服务已停止。',
} as const;

export const RESTART_COPY = {
  subject: '重启 daemon',
  accepted: '已请求重启 daemon，正在重新连接。',
  unknown: '重启结果未知，请稍后刷新核对；不会再次发送。',
  failed: (code: string) => `重启没有完成（${code}）。`,
} as const;

export function daemonFailure(error: unknown): DaemonState {
  if ((error instanceof DomainError || error instanceof HttpError) && error.dispatch === 'not-dispatched') {
    if (error.code === 'DAEMON_RESTORING') return { kind: 'not-ready', message: DAEMON_COPY.restoring };
    if (error.code === 'HTTP_NOT_READY') return { kind: 'not-ready', message: DAEMON_COPY.notReady };
  }
  if (error instanceof ClientError && error.dispatch === 'unknown') return { kind: 'unknown', message: DAEMON_COPY.unknown };
  return { kind: 'failed', message: DAEMON_COPY.failed };
}

function outcomeUnknown(error: unknown): boolean {
  return error instanceof ClientError && (error.dispatch === 'unknown' || error.code === 'SUBMIT_OUTCOME_UNKNOWN');
}

export interface DevicePageControllerInput {
  readonly apis: DeviceApis;
  readonly deviceId: string | null;
  readonly sections: Readonly<Record<DeviceSectionLink, boolean>>;
  readonly beginTransition?: () => void;
  readonly onOpenSection: (section: DeviceSectionLink) => void;
  readonly onOpenAgent: (agentId: string) => void;
  readonly onBackToDevices: () => void;
}

function useLocalReads(apis: DeviceApis) {
  const [state, setState] = useState<{ daemon: DaemonState | null; agents: AgentsState | null }>({
    daemon: apis.status ? { kind: 'loading' } : null,
    agents: apis.agents ? { kind: 'loading' } : null,
  });
  const generation = useRef(0);
  const pending = useRef<AbortController | null>(null);
  const refresh = useCallback(async () => {
    const current = ++generation.current;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    setState({ daemon: apis.status ? { kind: 'loading' } : null, agents: apis.agents ? { kind: 'loading' } : null });
    const live = () => current === generation.current && !controller.signal.aborted;
    const daemon = apis.status?.(controller.signal).then(
      (status) => { if (live()) setState((prev) => ({ ...prev, daemon: { kind: 'ready', status } })); },
      (error: unknown) => { if (live()) setState((prev) => ({ ...prev, daemon: daemonFailure(error) })); },
    );
    const agents = apis.agents?.(controller.signal).then(
      (list) => { if (live()) setState((prev) => ({ ...prev, agents: { kind: 'ready', agents: list } })); },
      () => { if (live()) setState((prev) => ({ ...prev, agents: { kind: 'failed' } })); },
    );
    await Promise.all([daemon, agents]);
  }, [apis]);
  useEffect(() => {
    void refresh();
    return () => {
      ++generation.current;
      pending.current?.abort();
    };
  }, [refresh]);
  return { ...state, refresh };
}

export function useDevicePageController(
  input: DevicePageControllerInput,
): { readonly model: DevicePageViewModel; readonly actions: DevicePageActions } {
  const { apis, beginTransition } = input;
  const notify = useNotify();
  const notifyUnavailable = useNotifyUnavailable();
  const devices = useDevicesSource(apis);
  const local = useLocalReads(apis);
  const [restart, setRestart] = useState({ confirming: false, busy: false });
  const restartPort = apis.restart;
  const canRestart = Boolean(restartPort && beginTransition);

  const confirmRestart = useCallback(async () => {
    if (!restartPort || !beginTransition || restart.busy) return;
    setRestart({ confirming: true, busy: true });
    try {
      await restartPort();
      setRestart({ confirming: false, busy: false });
      notify({ tone: 'info', text: RESTART_COPY.accepted });
      beginTransition();
    } catch (error) {
      setRestart({ confirming: false, busy: false });
      const refusal = methodRefusal(error);
      if (refusal) notifyUnavailable(RESTART_COPY.subject, refusal);
      else if (outcomeUnknown(error)) notify({ tone: 'warning', text: RESTART_COPY.unknown });
      else notify({ tone: 'error', text: RESTART_COPY.failed(error instanceof ClientError ? error.code : 'UNKNOWN') });
    }
  }, [restartPort, beginTransition, restart.busy, notify, notifyUnavailable]);

  const model = toDevicePageViewModel({
    deviceId: input.deviceId,
    devices: devices.source,
    daemon: local.daemon,
    agents: local.agents,
    sections: input.sections,
    canRestart,
    restart,
    nowMs: devices.nowMs || Date.now(),
  });

  const actions: DevicePageActions = {
    onRefresh: () => {
      void local.refresh();
      void devices.retry();
    },
    onRetryDevices: () => void devices.retry(),
    onBackToDevices: input.onBackToDevices,
    onOpenSection: input.onOpenSection,
    onOpenAgent: input.onOpenAgent,
    ...(canRestart ? {
      onAskRestart: () => setRestart({ confirming: true, busy: false }),
      onConfirmRestart: () => void confirmRestart(),
    } : {}),
    onCancelRestart: () => {
      if (!restart.busy) setRestart({ confirming: false, busy: false });
    },
  };
  return { model, actions };
}
