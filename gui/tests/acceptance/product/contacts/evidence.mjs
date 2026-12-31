import assert from 'node:assert/strict';

export const name = 'shared-desk';
export const sendLabel = /发(?:送)?(?:消息|私信)|私聊/;

export async function contactProfileText(panel, title, account, conflicting, visible) {
  if (conflicting.test(await panel.innerText())) return '';
  if (!await visible(panel.getByText(title, { exact: true }).first())) return '';
  if (conflicting.test(await panel.innerText())) return '';
  if (!await visible(panel.getByText(account).first())) return '';
  const profile = await panel.innerText();
  return conflicting.test(profile) ? '' : profile;
}

export function mentions(text, account) {
  return text.split(/[^\w.@-]+/).some(token => token.replace(/^@/, '') === account);
}

export function assertSendAccess(rows, { left, right, peers }) {
  const seen = new Set();
  const local = peers.find(peer => peer !== left && peer !== right);
  for (const { summary, enabled, localPanel } of rows) {
    if (!enabled) continue;
    assert.equal(enabled, 1);
    const matches = peers.filter(peer => mentions(summary, peer.account));
    if (!matches.length && localPanel) matches.push(local);
    assert.equal(matches.length, 1);
    const [provider] = matches;
    assert.ok(provider === left || provider === local);
    assert.ok(!seen.has(provider));
    seen.add(provider);
  }
  assert.ok(seen.has(left));
}

export function available(rows, provider, org) {
  const matches = rows.filter(item => item.targetUri === provider.uri);
  return matches.length === 1 && matches[0].agentId === provider.id && matches[0].deliverable === true
    && matches[0].displayName === name && matches[0].orgs?.includes(org) === true;
}

export function assertProfile(profile, provider, peers, orgName) {
  assert.ok(mentions(profile, provider.account) && profile.includes(orgName));
  assert.ok(provider.duty && profile.includes(provider.duty));
  for (const peer of peers.filter(item => item.uri !== provider.uri)) {
    assert.ok(!mentions(profile, peer.account) && !(peer.duty && profile.includes(peer.duty)));
  }
  assert.match(profile, /(?:^|[\s:：·，。；（])(?:可使用|允许使用|可发消息|可调用|有权使用)(?=$|[\s，。；）])/);
  assert.doesNotMatch(profile.replace(/\s/g, ''),
    /(?:不|未获?|没(?:有)?|无权|禁止)(?:可|能|允许|有权)?(?:使用|发消息|调用)|已停用|编辑资料|移出清单|放回清单|授予调用/);
}

export function assertUnchanged(methods, initial, current) {
  const writes = new Set(['message.send', 'conversations.post', 'conversations.create', 'agent.cell.update',
    'agent.org.add', 'agent.org.remove', 'service.grant', 'service.revoke', 'network.expose']);
  assert.deepEqual(methods.filter(method => writes.has(method)), []);
  assert.deepEqual(current, initial);
}
