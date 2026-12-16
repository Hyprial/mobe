import { useLayoutEffect, useMemo, useState } from 'react';
import { ClientError, DomainError } from '../../../../client';
import { createServiceApi, hasReceived, type Snapshot } from './service-api';
import { resolveViewedOrgId, useOrgDomain } from '../../../org';
import type { DeviceApisInput } from '../api/device-apis';

export interface ShareSelection {
  org: string;
  device: string;
  expiresAtMs: number | null;
}

export interface GrantRow {
  org: string;
  grantId: string;
  grantor: string;
  effective: boolean;
  expiresAtMs: number | null;
  recipient: '@members' | { owner: string; deviceId: string } | null;
  service: { name: string | null; port: number; kind?: string; protocol: string } | null;
}

export interface ReceivedRow extends GrantRow {
  serviceName: string | null;
  connected: boolean;
}

export interface ServiceModel {
  gateway?: { ready: boolean; port: number | null; exposurePort: number | null };
  exposures?: readonly { port: number; kind?: string }[];
  granted?: readonly GrantRow[];
  received?: readonly ReceivedRow[];
  mappings?: readonly { name: string; state: string; localPort: number | null; errorCode: string | null }[];
  loading?: boolean;
  busy?: boolean;
  partial?: boolean;
  error?: string;
  notice?: string;
}

export interface ServiceActions {
  onRefresh?: () => void;
  onShareGateway?: (selection: ShareSelection) => Promise<boolean>;
  onSharePort?: (port: number, selection: ShareSelection) => Promise<boolean>;
  onRevoke?: (org: string, grantId: string) => Promise<boolean>;
  onConnect?: (name: string) => void;
  onDisconnect?: (name: string) => Promise<boolean>;
  onGuide?: (name: string) => void;
}

export interface ServicesController {
  model?: ServiceModel;
  actions?: ServiceActions;
}

type Operation = (signal: AbortSignal) => Promise<((after: Snapshot) => string | undefined) | undefined>;

function failure(error: unknown) {
  if (error instanceof DomainError && error.code === 'SERVICE_NOT_AUTHORIZED'
    && error.dispatch === 'dispatched' && error.data && typeof error.data === 'object'
    && 'manageFrom' in error.data && error.data.manageFrom === 'cli') {
    return '请通过 CLI 管理此授权。原授权未更改。';
  }
  if (error instanceof ClientError && error.dispatch !== 'unknown' && error.code !== 'SUBMIT_OUTCOME_UNKNOWN'
      && (error.kind === 'domain' || error.dispatch === 'not-dispatched')) return '操作未完成，请刷新后核对。';
  return '操作结果未知，请刷新核对，避免重复提交。';
}

export function useServicesController({ client, methodAccess }: DeviceApisInput, shellOrgId: string | null): ServicesController {
  const { provided, snapshot } = useOrgDomain();
  const currentOrgId = provided ? resolveViewedOrgId(shellOrgId, snapshot) : shellOrgId;
  const scope = useMemo(() => ({
    api: createServiceApi({ client, methodAccess }, currentOrgId),
    running: null as AbortController | null,
    snapshot: undefined as Snapshot | undefined,
    mounted: false,
  }), [client, methodAccess, currentOrgId]);
  const [state, setState] = useState<{ scope: typeof scope; model: ServiceModel }>();
  const { api } = scope;

  async function refresh() {
    if (!scope.mounted || scope.running) return;
    const task = new AbortController();
    scope.running = task;
    const previous = scope.snapshot?.model ?? {};
    setState({ scope, model: { ...previous, loading: true, notice: undefined, error: undefined } });
    try {
      const next = await api.read(task.signal, previous);
      if (task.signal.aborted) return;
      scope.snapshot = next;
      setState({ scope, model: next.model });
    } catch {
      if (task.signal.aborted) return;
      scope.snapshot = undefined;
      setState({ scope, model: { ...previous, loading: false, partial: true, error: '无法读取服务状态，请刷新。' } });
    } finally {
      if (scope.running === task) scope.running = null;
    }
  }

  useLayoutEffect(() => {
    scope.mounted = true;
    void refresh();
    return () => {
      scope.mounted = false;
      scope.running?.abort();
      scope.running = null;
    };
  }, [scope]);

  const model = state?.scope === scope ? state.model : { loading: true };
  const before = scope.snapshot;
  async function run(operation: Operation) {
    if (!scope.mounted || scope.running || !before || before !== scope.snapshot) return false;
    const task = new AbortController();
    scope.running = task;
    setState({ scope, model: { ...before.model, busy: true, notice: undefined, error: undefined } });
    try {
      let verify;
      let error;
      try {
        verify = await operation(task.signal);
      } catch (reason) {
        error = failure(reason);
      }
      if (task.signal.aborted) return false;
      const next = await api.read(task.signal, before.model);
      if (task.signal.aborted) return false;
      const notice = verify?.(next);
      scope.snapshot = next;
      setState({ scope, model: {
        ...next.model, notice, error: notice ? undefined : error ?? '未能确认操作结果，请刷新核对。',
      } });
      return !!notice;
    } catch {
      if (!task.signal.aborted) {
        scope.snapshot = undefined;
        setState({ scope, model: { ...before.model, partial: true, error: '操作结果未知，请刷新核对。' } });
      }
      return false;
    } finally {
      if (scope.running === task) scope.running = null;
    }
  }

  const actions: ServiceActions = {};
  if (model.loading || model.busy) return { model, actions };
  if (['network.modelGateway', 'network.exposures', 'service.grants', 'service.list'].some(name => api.can(name))) {
    actions.onRefresh = () => void refresh();
  }
  if (!before) return { model, actions };
  if (before.grantsReady && currentOrgId && before.portsReady && api.can('service.grant', 'service.grants', 'network.exposures')) {
    actions.onSharePort = (port, selection) => model.exposures?.some(row => row.port === port && !row.kind)
      ? run(signal => api.share(signal, selection, port)) : Promise.resolve(false);
    if (before.gatewayReady && model.gateway?.ready && model.gateway.port && api.can('network.modelGateway')
      && (model.gateway.exposurePort !== null || api.can('network.expose'))) {
      actions.onShareGateway = selection => run(signal => api.share(signal, selection));
    }
  }
  if (before.grantsReady && api.can('service.revoke', 'service.grants')) {
    actions.onRevoke = (org, grantId) => model.granted?.some(row => row.org === org && row.grantId === grantId && row.effective)
      ? run(signal => api.revoke(signal, org, grantId)) : Promise.resolve(false);
  }
  const mapped = (name: string) => before.mappingsReady && model.mappings?.some(row => row.name === name);
  if (before.grantsReady && before.mappingsReady && api.can('service.connect', 'service.grants', 'service.list')) {
    actions.onConnect = name => {
      if (hasReceived(model, name)) void run(signal => api.connect(signal, name));
    };
  }
  if (before.mappingsReady && api.can('service.disconnect', 'service.list')) {
    actions.onDisconnect = name => mapped(name) ? run(signal => api.disconnect(signal, name)) : Promise.resolve(false);
  }
  if (api.can('service.guide') && (before.mappingsReady || before.grantsReady)) {
    actions.onGuide = name => {
      if (mapped(name) || (before.grantsReady && hasReceived(model, name))) void run(signal => api.guide(signal, name));
    };
  }
  return { model, actions };
}
