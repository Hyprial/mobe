/** F26.04 compares each device with its own original admission and the creator's readback. */
import assert from 'node:assert/strict';

export function refusedAs(error, conversationId, phase) {
  const data = error?.data;
  if (!conversationId || !data || data.conversationId !== conversationId) return false;
  if (phase === 'left') return error.code === 'CONVERSATION_NOT_FOUND' && Object.keys(data).length === 1;
  return phase === 'removed' && error.code === 'CONVERSATION_NOT_MEMBER' &&
    data.reason === 'removed' && Object.keys(data).length === 2;
}

export function membershipRefusal(status, body, method, conversationId, phase) {
  return status === (phase === 'removed' ? 403 : 404) && body?.schemaVersion === 1 && body.ok === false &&
    body.method === method && body.dispatch === 'dispatched' && typeof body.requestId === 'string' &&
    body.requestId.trim().length > 0 && body.result === undefined && refusedAs(body, conversationId, phase);
}

export function admissionStatus(item, before, phase) {
  return Boolean(item && before.joinId && item.joinId === before.joinId && item.account === before.account &&
    item.organization === before.organization && item.conversationId === before.conversationId &&
    item.phase === phase && item.available === false);
}

function memberIds(result) {
  assert.equal(result.ok, true);
  assert.ok(Array.isArray(result.members));
  const ids = result.members.map(row => row.memberId).sort();
  assert.ok(ids.every(id => typeof id === 'string' && id.length));
  assert.equal(new Set(ids).size, ids.length);
  return ids;
}

export function expectedRoster(before, member) {
  const ids = memberIds(before);
  assert.ok(ids.includes(before.createdBy) && ids.includes(member) && before.createdBy !== member);
  return ids.filter(id => id !== member);
}

export function verifyReceipt(receipt, conversationId, remaining) {
  assert.equal(receipt.conversationId, conversationId);
  assert.ok(typeof receipt.entryId === 'string' && receipt.entryId.trim());
  assert.deepEqual(memberIds(receipt), remaining);
}

export function verifyRoster(view, conversationId, creator, remaining) {
  assert.equal(view.conversationId, conversationId);
  assert.equal(view.createdBy, creator);
  assert.deepEqual(memberIds(view), remaining);
}

export async function verifyDenial(call, conversationId, phase) {
  let error;
  try {
    await call();
  } catch (cause) {
    error = JSON.parse(cause.message);
    if (!['CONVERSATION_NOT_FOUND', 'CONVERSATION_NOT_MEMBER', 'BLOCK_NOT_FOUND', 'PERMISSION_DENIED'].includes(error?.code)) {
      throw cause;
    }
  }
  assert.ok(refusedAs(error, conversationId, phase));
}
