import type { ServiceGrantParams, ServiceGrantResult, ServiceGrantsResult } from '../../../../client/generated/types';
import type { DeviceApisInput } from '../api/device-apis';
import type { GrantRow, ServiceModel, ShareSelection } from './controller';
import { inWindow } from './grant-window';

type Grant = ServiceGrantResult['grant'];

type Received = ServiceGrantsResult['received'][number];

function active(grant: Grant) {
  return grant.effective === true && grant.revokedAtMs === null && inWindow(grant.expiresAtMs)
    && !!grant.org && !!grant.grantor && !!grant.grantId && !!grant.service?.deviceId && !!grant.recipient;
}

function sameGrant(original: Grant, current: Grant | undefined) {
  if (!current || !active(original) || !active(current)) return false;
  const a = original.recipient;
  const b = current.recipient;
  const service = original.service;
  const other = current.service;
  return original.org === current.org && original.grantor === current.grantor && original.grantId === current.grantId
    && original.grantedAtMs === current.grantedAtMs && original.updatedAtMs === current.updatedAtMs
    && original.expiresAtMs === current.expiresAtMs
    && (a === '@members' || b === '@members' ? a === b : a?.owner === b?.owner && a?.deviceId === b?.deviceId)
    && service?.deviceId === other?.deviceId && service?.port === other?.port && service?.kind === other?.kind
    && service?.name === other?.name && service?.protocol === other?.protocol;
}

export function receivedSource(page: ServiceGrantsResult | undefined, name: string) {
  if (!name || !page || !complete(page)) return;
  const candidates = page.received.filter(row => row.serviceName === name);
  if (candidates.length === 1 && active(candidates[0])) return candidates[0];
}

export function grantedSource(page: ServiceGrantsResult | undefined, org: string, id: string) {
  if (!page || !complete(page)) return;
  const candidates = page.granted.filter(row => row.org === org && row.grantId === id);
  if (candidates.length === 1 && active(candidates[0])) return candidates[0];
}

function displayGrant(row: Grant): GrantRow {
  const { org, grantId, grantor, expiresAtMs, recipient, service } = row;
  return {
    org, grantId, grantor, expiresAtMs, effective: active(row),
    recipient: recipient && recipient !== '@members' ? { owner: recipient.owner, deviceId: recipient.deviceId } : recipient,
    service: service && { name: service.name, port: service.port, protocol: service.protocol, kind: service.kind },
  };
}

function matches(row: Grant, params: ServiceGrantParams, gateway: boolean) {
  const recipient = row.recipient;
  const device = recipient && recipient !== '@members' ? recipient.owner + '/' + recipient.deviceId : recipient;
  return active(row) && row.revokedAtMs === null && row.org === params.org && device === params.device
    && row.expiresAtMs === params.expiresAtMs && row.service?.port === params.port
    && row.service.name === params.name && row.service.protocol === params.protocol
    && row.service.kind === (gateway ? 'model-gateway' : undefined);
}

function complete(rows: ServiceGrantsResult) {
  return !rows.unreadableOrgs.length && !rows.limitedGrantors.length;
}

export function createServiceApi({ client, methodAccess }: DeviceApisInput, org: string | null) {
  const { service, network } = client;
  const allows = (name: string, params?: object) => methodAccess?.(name, params)?.available === true;
  const can = (...names: string[]) => names.every(name => allows(name));

  function check(signal: AbortSignal, name: string, params: object) {
    signal.throwIfAborted();
    if (!allows(name, params)) throw new Error('Service request denied');
  }

  async function discover(signal: AbortSignal) {
    check(signal, 'network.modelGateway', {});
    const { ready, port, exposurePort } = await network.modelGateway({}, { signal });
    return { ready, port, exposurePort };
  }

  async function exposures(signal: AbortSignal) {
    check(signal, 'network.exposures', {});
    return network.exposures({}, { signal });
  }

  async function grants(signal: AbortSignal) {
    const params = org ? { org } : {};
    check(signal, 'service.grants', params);
    const rows = await service.grants(params, { signal });
    if (org && [...rows.granted, ...rows.received].some(row => row.org !== org)) throw new Error('Wrong organization');
    return rows;
  }

  async function list(signal: AbortSignal) {
    check(signal, 'service.list', {});
    return service.list({}, { signal });
  }

  async function read(signal: AbortSignal, previous: ServiceModel) {
    const [gateway, ports, mappings] = await Promise.allSettled([discover(signal), exposures(signal), list(signal)]);
    const [access] = await Promise.allSettled([grants(signal)]);
    const model: ServiceModel = { ...previous, loading: false, busy: false, error: undefined, notice: undefined };
    if (gateway.status === 'fulfilled') model.gateway = gateway.value;
    if (ports.status === 'fulfilled') model.exposures = ports.value.exposures.map(({ port, kind }) => ({ port, kind }));
    if (mappings.status === 'fulfilled') {
      model.mappings = mappings.value.services.map(({ name, state, localPort, errorCode }) => ({ name, state, localPort, errorCode }));
    }
    if (access.status === 'fulfilled') {
      model.grantsUnavailable = !complete(access.value);
      const receivedNames = new Set(previous.receivedNames);
      access.value.received.forEach(row => {
        if (row.serviceName) receivedNames.add(row.serviceName);
      });
      model.receivedNames = receivedNames;
      model.granted = access.value.granted.map(displayGrant);
      const nameCounts = new Map<string, number>();
      access.value.received.forEach(row => {
        if (row.serviceName) nameCounts.set(row.serviceName, (nameCounts.get(row.serviceName) ?? 0) + 1);
      });
      model.received = access.value.received.map(row => ({
        ...displayGrant(row), serviceName: row.serviceName, connected: row.connected,
        ...(model.grantsUnavailable
          ? { actionReason: '授权列表未完整核实，不能连接或查看说明。' }
          : row.serviceName === null
          ? { actionReason: '服务名称未确认，不能连接或查看说明。' }
          : nameCounts.get(row.serviceName) !== 1
            ? { actionReason: '同名服务无法区分，不能连接或查看说明。' }
            : !active(row)
              ? { actionReason: '授权已失效，不能连接或查看说明。' }
              : {}),
      }));
    } else {
      model.grantsUnavailable = true;
    }
    if (access.status === 'fulfilled' && model.received?.some(row => row.effective && !row.serviceName)) {
      model.notice = '部分服务尚未分配连接名称，请稍后刷新。';
    }
    const grantsReady = access.status === 'fulfilled' && complete(access.value);
    const mappingsReady = mappings.status === 'fulfilled' && !mappings.value.registry.failed;
    model.partial = !grantsReady || !mappingsReady || gateway.status === 'rejected'
      || ports.status === 'rejected' || ports.value.rejected.length > 0;
    return {
      model, grantsReady, mappingsReady, gatewayReady: gateway.status === 'fulfilled',
      portsReady: ports.status === 'fulfilled',
      grants: access.status === 'fulfilled' ? access.value : undefined,
    };
  }

  async function gatewayPort(signal: AbortSignal, expiresAtMs: number | null) {
    const gateway = await discover(signal);
    if (!gateway.ready || !gateway.port || !inWindow(expiresAtMs)) return null;
    if (gateway.exposurePort !== null) return gateway.exposurePort;
    const params = { port: gateway.port };
    check(signal, 'network.expose', params);
    const { exposure } = await network.expose(params, { signal });
    const linked = await discover(signal);
    if (!linked.ready || linked.port !== gateway.port || linked.exposurePort !== gateway.port
      || exposure.port !== gateway.port || exposure.kind !== 'model-gateway' || exposure.proxyProtocol !== 'none') return null;
    return linked.exposurePort;
  }

  async function share(signal: AbortSignal, selection: ShareSelection, ordinaryPort?: number) {
    const { device, expiresAtMs } = selection;
    if (!org || selection.org !== org || (device !== '@members' && !/^[^/\s]+\/[^/\s]+$/.test(device))
      || !inWindow(expiresAtMs)) return;
    const gateway = ordinaryPort === undefined;
    const port = ordinaryPort ?? await gatewayPort(signal, expiresAtMs);
    if (!port) return;
    const ports = await exposures(signal);
    if (!ports.exposures.some(row => row.port === port && (gateway
      ? row.kind === 'model-gateway' && row.proxyProtocol === 'none' : row.kind === undefined))) return;
    const params: ServiceGrantParams = {
      org, device, expiresAtMs, port, name: gateway ? 'magpie' : 'service-' + port, protocol: gateway ? 'http' : 'tcp',
    };
    check(signal, 'service.grant', params);
    if (!inWindow(expiresAtMs)) return;
    const { grant, updated } = await service.grant(params, { signal });
    return (after: Snapshot) => after.grantsReady && matches(grant, params, gateway)
      && after.grants?.granted.some(row => row.grantId === grant.grantId && row.grantor === grant.grantor
        && row.service?.deviceId === grant.service?.deviceId && row.updatedAtMs === grant.updatedAtMs
        && matches(row, params, gateway))
      ? updated ? '已更新共享授权。' : '已共享服务。' : undefined;
  }

  async function reviewRevoke(signal: AbortSignal, original: Grant) {
    return sameGrant(original, grantedSource(await grants(signal), original.org, original.grantId));
  }

  async function revoke(signal: AbortSignal, original: Grant) {
    if (!active(original) || !(await reviewRevoke(signal, original))) return;
    const { org: targetOrg, grantId } = original;
    const params = { org: targetOrg, grantId };
    check(signal, 'service.revoke', params);
    const result = await service.revoke(params, { signal });
    return (after: Snapshot) => result.grantId === grantId && result.revoked && after.grantsReady
      && inWindow(original.expiresAtMs)
      && !after.grants?.granted.some(row => row.org === targetOrg && row.grantId === grantId && row.revokedAtMs === null)
      ? '已撤销共享。' : undefined;
  }

  async function connect(signal: AbortSignal, original: Received) {
    const name = original.serviceName;
    if (!name || !sameGrant(original, receivedSource(await grants(signal), name))) return;
    check(signal, 'service.connect', { name });
    const result = await service.connect({ name }, { signal });
    return (after: Snapshot) => {
      const bound = receivedSource(after.grants, name);
      return bound?.connected && sameGrant(original, bound) && after.mappingsReady
        && result.service.name === name && result.service.state === 'listening' && result.service.localPort
        && after.model.mappings?.some(row => row.name === name && row.state === 'listening' && row.localPort === result.service.localPort)
        ? '本地端口已开始监听。' : undefined;
    };
  }

  async function disconnect(signal: AbortSignal, name: string) {
    check(signal, 'service.disconnect', { name });
    const result = await service.disconnect({ name }, { signal });
    return (after: Snapshot) => result.name === name && result.removed && after.mappingsReady
      && !after.model.mappings?.some(row => row.name === name) ? '已断开连接。' : undefined;
  }

  async function guide(signal: AbortSignal, original: Received | string) {
    const received = typeof original !== 'string';
    const name = received ? original.serviceName : original;
    if (!name || (received && !sameGrant(original, receivedSource(await grants(signal), name)))) return;
    check(signal, 'service.guide', { name });
    const { entry } = await service.guide({ name }, { signal });
    if (entry.name !== name) return;
    return (after: Snapshot) => {
      if (received && !sameGrant(original, receivedSource(after.grants, name))) return;
      if (!received && !after.mappingsReady) return;
      if (!received && !after.model.mappings?.some(row => row.name === name)) return;
      return entry.localPort && Number.isSafeInteger(entry.localPort)
        ? '连接服务后，使用分配的本地端口 ' + entry.localPort + '。' : '连接服务后，使用分配的本地端口。';
    };
  }

  return { can, read, share, reviewRevoke, revoke, connect, disconnect, guide };
}

export type Snapshot = Awaited<ReturnType<ReturnType<typeof createServiceApi>['read']>>;
