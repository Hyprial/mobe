import type { ServiceGrantParams, ServiceGrantResult, ServiceGrantsResult } from '../../../../client/generated/types';
import type { DeviceApisInput } from '../api/device-apis';
import type { GrantRow, ServiceModel, ShareSelection } from './controller';

type Grant = ServiceGrantResult['grant'];

function active(grant: GrantRow) {
  return grant.effective && (grant.expiresAtMs === null || grant.expiresAtMs > Date.now());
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

export function hasReceived(model: ServiceModel, name: string) {
  return !!name && model.received?.some(row => row.serviceName === name && active(row));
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
      model.granted = access.value.granted.map(displayGrant);
      model.received = access.value.received.map(row => ({
        ...displayGrant(row), serviceName: row.serviceName, connected: row.connected,
      }));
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

  async function gatewayPort(signal: AbortSignal) {
    const gateway = await discover(signal);
    if (!gateway.ready || !gateway.port) return null;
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
      || (expiresAtMs !== null && (!Number.isSafeInteger(expiresAtMs) || expiresAtMs <= Date.now()))) return;
    const gateway = ordinaryPort === undefined;
    const port = ordinaryPort ?? await gatewayPort(signal);
    if (!port) return;
    const ports = await exposures(signal);
    if (!ports.exposures.some(row => row.port === port && (gateway
      ? row.kind === 'model-gateway' && row.proxyProtocol === 'none' : row.kind === undefined))) return;
    const params: ServiceGrantParams = {
      org, device, expiresAtMs, port, name: gateway ? 'magpie' : 'service-' + port, protocol: gateway ? 'http' : 'tcp',
    };
    check(signal, 'service.grant', params);
    const { grant, updated } = await service.grant(params, { signal });
    return (after: Snapshot) => after.grantsReady && matches(grant, params, gateway)
      && after.grants?.granted.some(row => row.grantId === grant.grantId && row.grantor === grant.grantor
        && row.service?.deviceId === grant.service?.deviceId && row.updatedAtMs === grant.updatedAtMs
        && matches(row, params, gateway))
      ? updated ? '已更新共享授权。' : '已共享服务。' : undefined;
  }

  async function revoke(signal: AbortSignal, targetOrg: string, grantId: string) {
    const params = { org: targetOrg, grantId };
    check(signal, 'service.revoke', params);
    const result = await service.revoke(params, { signal });
    return (after: Snapshot) => result.grantId === grantId && result.revoked && after.grantsReady
      && !after.model.granted?.some(row => row.org === targetOrg && row.grantId === grantId && active(row))
      ? '已撤销共享。' : undefined;
  }

  async function connect(signal: AbortSignal, name: string) {
    const current = await grants(signal);
    if (!complete(current) || !current.received.some(row => row.serviceName === name && active(row))) return;
    check(signal, 'service.connect', { name });
    const result = await service.connect({ name }, { signal });
    return (after: Snapshot) => result.service.name === name && result.service.state === 'listening'
      && result.service.localPort && after.mappingsReady && after.grantsReady && hasReceived(after.model, name)
      && after.model.mappings?.some(row => row.name === name && row.state === 'listening' && row.localPort === result.service.localPort)
      ? '本地端口已开始监听。' : undefined;
  }

  async function disconnect(signal: AbortSignal, name: string) {
    check(signal, 'service.disconnect', { name });
    const result = await service.disconnect({ name }, { signal });
    return (after: Snapshot) => result.name === name && result.removed && after.mappingsReady
      && !after.model.mappings?.some(row => row.name === name) ? '已断开连接。' : undefined;
  }

  async function guide(signal: AbortSignal, name: string) {
    check(signal, 'service.guide', { name });
    const { entry } = await service.guide({ name }, { signal });
    if (entry.name !== name) return;
    return () => entry.localPort && Number.isSafeInteger(entry.localPort)
      ? '连接服务后，使用分配的本地端口 ' + entry.localPort + '。' : '连接服务后，使用分配的本地端口。';
  }

  return { can, read, share, revoke, connect, disconnect, guide };
}

export type Snapshot = Awaited<ReturnType<ReturnType<typeof createServiceApi>['read']>>;
