import assert from 'node:assert/strict';
import { join } from 'node:path';
import { ipcCall } from '../../support/daemon.mjs';
import { waitFor } from '../../support/home.mjs';
import { admitted, rosterMatches } from './evidence.mjs';

export const socket = root => join(root, 'state', 'daemon.sock');

export function participants(fixture) {
  const { root, writer, source, target, owner, original, marker } = fixture;
  const { conversationId, from } = source;
  const ipc = (method, params = {}) => ipcCall(socket(root), method, params);
  const group = { from, conversationId };
  const seat = async () => {
    const { items } = await ipc('conversations.members.leave.status', group);
    return admitted(items, source);
  };
  const history = async (home, account) => {
    const { entries } = await ipcCall(socket(home), 'conversations.history', {
      from: account, conversationId, mode: 'tail', limit: 50,
    });
    return entries.filter(row => row.messageClass !== 'system');
  };
  const both = () => Promise.all([history(root, from), history(writer, owner)]);
  const exactly = (entries, sender, message, messageId) => {
    const matches = entries.filter(row => row.message === message || row.messageId === messageId);
    return matches.length === 1 && matches[0].message === message && matches[0].messageId === messageId &&
      matches[0].conversationId === conversationId && matches[0].from === sender;
  };
  async function verify() {
    const login = await ipc('onboarding.status');
    assert.ok(login.authenticated && login.deviceReady && !login.loginExpired && 'user:' + login.owner === from);
    const { orgs } = await ipc('org.list');
    for (const [org, role] of [[source, 'member'], [target, 'owner']]) {
      const listed = orgs.filter(item => item.org === org.org && item.spaceId === org.spaceId);
      assert.equal(listed.length, 1);
      assert.ok(listed[0].name && listed[0].role === role);
      org.name = listed[0].name;
      const network = await ipc('org.network', { org: org.org });
      assert.ok(network.self?.owner === login.owner && network.self.deviceId);
      const roster = await ipc('orgfs.members', { spaceId: org.spaceId });
      if (org === target) assert.ok(rosterMatches(roster, target, [from]));
      else {
        assert.ok(!roster.identityError && roster.members.every(row => row.space_id === source.spaceId));
        for (const account of [owner, from]) assert.equal(roster.members.filter(row => row.user === account).length, 1);
      }
    }
    assert.ok(await seat());
    const view = await ipc('conversations.get', group);
    assert.ok(view.kind === 'group' && view.conversationId === conversationId && view.self === from &&
      view.createdBy === owner && view.canManageMembers === false);
    assert.deepEqual(view.members.filter(m => m.kind === 'user').map(m => m.memberId).sort(), [owner, from].sort());
    assert.ok((await both()).every(rows => exactly(rows, owner, marker, original)));
  }
  return {
    verify,
    async ready() {
      assert.ok(root !== writer && owner !== from && marker && original && conversationId && source.joinId);
      assert.ok(source.org !== target.org && source.spaceId !== target.spaceId);
      assert.deepEqual((await ipc('org.list')).orgs.filter(row => row.current).map(row => row.org), [source.org]);
      await waitFor(seat, 'verified original group admission', 60_000);
      await waitFor(async () => exactly(await history(root, from), owner, marker, original), 'original post', 50_000);
      await verify();
    },
    async unsent(draft) {
      assert.ok((await both()).every(rows => !rows.some(row => row.message === draft)));
    },
    async delivered(draft, id) {
      assert.ok(id && id !== original);
      await waitFor(async () => (await both()).every(rows => exactly(rows, from, draft, id)), 'one matching post', 50_000);
      await verify();
    },
  };
}
