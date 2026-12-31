export function canExercise(origin) {
  if (typeof origin !== 'string' || !URL.canParse(origin)) return false;
  const url = new URL(origin);
  return url.protocol === 'http:' && url.hostname === '127.0.0.1' && Number(url.port) > 0 && url.origin === origin;
}

export function matchesSetup(receipt, name, status, appId) {
  if (receipt?.adapter !== name || receipt.provider !== 'lark' || receipt.kind !== 'add' ||
      typeof receipt.operationId !== 'string' || !receipt.operationId || receipt.status !== status) return false;
  if (status === 'succeeded') {
    return Boolean(appId) && receipt.appId === appId && receipt.configured === true && receipt.reloaded === true;
  }
  return ['denied', 'cancelled'].includes(status) && receipt.configured === false && !receipt.appId;
}

export function matchesAuthorization(operation, name, appId, status) {
  const observed = operation?.authorization;
  if (!appId || observed?.appId !== appId || observed.adapter !== name ||
      operation.status !== status || operation.kind !== 'authorization' || operation.provider !== 'lark' ||
      operation.adapter !== name || typeof operation.operationId !== 'string' || !operation.operationId) return false;
  if (status === 'denied') return observed.state === 'unauthorized';
  return status === 'succeeded' && observed.state === 'authorized' && observed.missingCapabilities?.length === 0;
}

export function readPermissions(status, name, appId, before, sample) {
  const required = ['message-send', 'receive-p2p', 'receive-group-mention'];
  const expected = ['im:message', 'im:message.group_at_msg:readonly'];
  return Boolean(appId && status?.adapter === name && status.appId === appId && status.state === 'authorized' &&
    Array.isArray(status.missingCapabilities) && status.missingCapabilities.length === 0 &&
    Array.isArray(status.capabilities) && required.every(id => status.capabilities.includes(id)) &&
    sample?.accepted === 1 && sample.granted === true && Number.isSafeInteger(before) && before >= 0 &&
    Number.isSafeInteger(sample.scopeReads) && sample.scopeReads > before &&
    Array.isArray(sample.tenantScopes) && sample.tenantScopes.length === expected.length &&
    expected.every(scope => sample.tenantScopes.includes(scope)));
}

export function stoppedOnly(adapters, name, sample) {
  const matches = adapters.filter(row => row.name === name);
  const [row] = matches;
  return matches.length === 1 && row.provider === 'lark' && row.configured === true &&
    row.online === false && row.desired === false && row.processRunning === false &&
    sample.closed === true && sample.endpoints === 0 && sample.sent === 0;
}
