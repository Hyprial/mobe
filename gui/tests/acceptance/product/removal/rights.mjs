import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { ipcCall } from '../../support/daemon.mjs';
import { waitFor } from '../../support/home.mjs';
import { assertAccess, validateLab } from '../roles/membership.mjs';
import { checkedRoster, disambiguated, failure, isDenied, isOriginalSeat } from './evidence.mjs';

export const socket = actor => join(actor.root, 'state', 'daemon.sock');
export const call = (actor, method, params = {}) => ipcCall(socket(actor), method, params);
const from = actor => 'user:' + actor.account;
const chat = (lab, actor) => ({ from: from(actor), conversationId: lab.group });
const status = (lab, actor) => call(actor, 'conversations.members.leave.status', chat(lab, actor));
const members = (lab, actor) => call(actor, 'orgfs.members', { spaceId: lab.spaceId });

async function seat(lab, actor) {
  const { items } = await status(lab, actor);
  return isOriginalSeat(items, { org: lab.org, id: lab.group, join: actor.join }, actor);
}

async function readable(lab, actor, text, id) {
  const { entries } = await call(actor, 'conversations.history', { ...chat(lab, actor), mode: 'tail', limit: 50 });
  const rows = entries.filter(row => row.messageId === id);
  return rows.length === 1 && rows[0].conversationId === lab.group &&
    rows[0].from === from(lab.peers[0]) && rows[0].message === text;
}

async function snapshot(lab) {
  const result = [];
  for (const peer of lab.peers) {
    const login = await call(peer, 'onboarding.status');
    const { orgs } = await call(peer, 'org.list');
    const { self } = await call(peer, 'org.network', { org: lab.org });
    const { spaces } = await call(peer, 'orgfs.spaces');
    const roster = await members(lab, peer);
    result.push(assertAccess(lab, peer, { login, orgs, self, spaces, roster }));
    assert.ok(await readable(lab, peer, lab.marker, lab.original));
    if (peer !== lab.peers[0]) assert.ok(await seat(lab, peer));
  }
  assert.equal(new Set(result.map(row => row.name)).size, 1);
  return result;
}

export async function prepare(lab) {
  validateLab(lab);
  const [owner, kept, target] = lab.peers;
  const alias = '测试同名' + randomUUID().slice(0, 8);
  for (const peer of [kept, target]) {
    const { revision } = await call(peer, 'user.profile.get');
    await call(peer, 'user.profile.set', { displayName: alias, expectedRevision: revision });
    peer.displayName = (await call(peer, 'user.profile.get')).displayName;
    assert.equal(peer.displayName, alias);
    await waitFor(() => seat(lab, peer), 'verified scoped group seat', 55_000);
    await waitFor(() => readable(lab, peer, lab.marker, lab.original), 'replicated original post', 30_000);
  }
  assert.ok(disambiguated(kept, target));
  const view = await call(owner, 'conversations.get', chat(lab, owner));
  assert.equal(view.createdBy, from(owner));
  assert.equal(view.canManageMembers, true);
  assert.deepEqual(view.members.filter(m => m.kind === 'user').map(m => m.memberId).sort(), lab.peers.map(from).sort());
  const before = await snapshot(lab);
  lab.name = before[0].name;
  return async () => assert.deepEqual(await snapshot(lab), before);
}

export async function authoritative(lab, block) {
  const [owner, kept] = lab.peers;
  const roster = await members(lab, owner).catch(failure);
  if (roster.code || roster.identityError) {
    block('outcome', 'authority could not verify the post-removal roster');
    return false;
  }
  checkedRoster(roster, lab.spaceId, [owner.account, kept.account]);
  return true;
}

export async function retained(lab) {
  const [owner, kept] = lab.peers;
  const text = '移除后对照 ' + randomUUID();
  const result = await call(owner, 'conversations.post', {
    ...chat(lab, owner), message: text, summary: text, idempotencyKey: randomUUID(),
  });
  assert.ok(result.ok && result.conversationId === lab.group && result.messageId);
  for (const peer of [owner, kept]) {
    await waitFor(() => readable(lab, peer, text, result.messageId), 'remaining member reads new group post', 40_000);
    const roster = await members(lab, peer);
    checkedRoster(roster, lab.spaceId, [owner.account, kept.account]);
  }
  assert.ok(await seat(lab, kept));
  console.log('F08.02 owner and namesake still read the organization and a fresh group post');
}

export async function lostGroup(lab, block, code = 'F08.02') {
  const target = lab.peers[2];
  const params = chat(lab, target);
  const answer = await call(target, 'conversations.history', { ...params, mode: 'tail', limit: 50 }).catch(failure);
  assert.ok(!Array.isArray(answer.entries));
  if (!isDenied(answer, lab.group)) {
    block('recovery', 'no removal-specific refusal for the original group');
    return;
  }
  assert.ok(!await seat(lab, target));
  console.log(code, 'original member refused group history');
}

export async function lostOrganization(lab, block) {
  const target = lab.peers[2];
  const login = await call(target, 'onboarding.status');
  assert.ok(login.authenticated && login.owner === target.account);
  const { orgs } = await call(target, 'org.list');
  const active = orgs.some(row => row.org === lab.org && row.state === 'active');
  const reply = await members(lab, target).catch(error => ({ identityError: failure(error).code }));
  if (reply.identityError && !['MEMBER_REVOKED', 'ORG_ACTION_NOT_AUTHORIZED'].includes(reply.identityError)) {
    block('recovery', 'target roster read unavailable without a membership decision');
    return;
  }
  assert.ok(!active);
  assert.ok(['MEMBER_REVOKED', 'ORG_ACTION_NOT_AUTHORIZED'].includes(reply.identityError));
  assert.equal(reply.members?.length ?? 0, 0);
  console.log('F08.02 target lost organization read access');
}
