import assert from 'node:assert/strict';

export function membership(result, scope, own, peer) {
  const rows = result?.members;
  if (!Array.isArray(rows) || result.identityError || !rows.every(row => row.space_id === scope.spaceId)) return false;
  if (own.account === peer.account || own.uid === peer.uid) return false;
  return [own, peer].every(({ account, uid }) => {
    const matches = rows.filter(row => row.user === 'user:' + account || row.uidRef === uid);
    return matches.length === 1 && matches[0].user === 'user:' + account && matches[0].uidRef === uid;
  });
}

export function mappedPair(rows, peer, legacy, visible) {
  assert.ok(!rows.some(row => row.selected && row.peer && row.peer !== peer));
  const active = rows.filter(row => row.selected && row.peer === peer);
  assert.ok(active.length <= 1);
  const selected = active[0]?.doc;
  if (visible) assert.ok(!selected || selected === legacy.doc || selected === legacy.send);
  if (visible || selected === legacy.doc || selected === legacy.send) return { doc: legacy.doc, send: legacy.send };
  return selected ? { doc: selected } : null;
}

export function separate(left, right) {
  if ((left?.doc && left.doc === right?.doc) || (left?.send && left.send === right?.send)) return false;
  return left?.doc && right?.doc && left?.send && right?.send ? true : null;
}

export function copiesOld({ rows, preview, visible }, legacy) {
  return visible || preview.includes(legacy.marker) || rows.some(row => row.doc === legacy.doc || row.doc === legacy.send);
}

export function draftState(value, expected) {
  return typeof value === 'string' && value === expected;
}
