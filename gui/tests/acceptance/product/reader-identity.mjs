/** Resolve an installed caller and a single source in the selected organization. */
import assert from 'node:assert/strict';
import { join } from 'node:path';
import { ipcCall } from '../support/daemon.mjs';

export async function operator(root) {
  const ipc = (method, params = {}) => ipcCall(join(root, 'state', 'daemon.sock'), method, params);
  const login = await ipc('onboarding.status');
  assert.ok(login.authenticated && login.deviceReady && !login.loginExpired && login.owner);
  const from = 'user:' + login.owner;
  return { root, socket: join(root, 'state', 'daemon.sock'), from, ipc, call: (method, params) => ipc(method, { ...params, from }) };
}

export async function source(actor, target, org) {
  const { conversationId, blockId } = target;
  const { ipc, call, from } = actor;
  const [status, orgs, view, listing, detail] = await Promise.all([
    ipc('onboarding.status'), ipc('org.list'), call('conversations.get', { conversationId }),
    call('feed.blocks.list', { list: 'all', org }), call('feed.blocks.get', target),
  ]);
  const current = orgs.orgs.filter(row => row.current === true);
  const matching = row => row?.conversationId === conversationId && row.blockId === blockId && row.org === org;
  if (!status.authenticated || !status.deviceReady || status.loginExpired || 'user:' + status.owner !== from ||
      current.length !== 1 || current[0].org !== org || view.self !== from || view.conversationId !== conversationId ||
      listing.items.filter(matching).length !== 1 || !matching(detail.item)) return null;
  return detail.item;
}
