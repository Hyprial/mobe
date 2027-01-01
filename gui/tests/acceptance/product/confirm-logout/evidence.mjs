export function freshReceipt(previous, key, next) {
  return [key, next?.operationId, next?.receiptId].every(value => typeof value === 'string' && value.trim())
    && key !== previous.key && next.operationId !== previous.operation && next.receiptId !== previous.receipt;
}

export function confirmed(reply, terminal) {
  if (reply?.ok !== true || !reply.operationId || !reply.receiptId) return false;
  if (reply.state === 'completed') return reply.loggedOut === true && !reply.failure;
  return reply.state === 'accepted' && reply.loggedOut === false && terminal?.kind === 'logout'
    && terminal.operationId === reply.operationId && terminal.receiptId === reply.receiptId
    && terminal.state === 'completed' && terminal.loggedOut === true && terminal.failure === null;
}

export function signedOut(status) {
  return status?.ok === true && status.authenticated === false && status.owner === null && status.phase === 'bootstrap';
}

export function historyRefused(error) {
  return error?.code === 'ACCOUNT_REQUIRED' && error.data?.reason === 'ACCOUNT_REQUIRED'
    && error.data.phase === 'bootstrap' && error.data.method === 'conversations.history';
}

export function reconciled(proof) {
  return ['committed', 'lost', 'held', 'checked', 'protected', 'welcome', 'refreshed', 'noDuplicate', 'noWrites']
    .every(key => proof[key] === true);
}
