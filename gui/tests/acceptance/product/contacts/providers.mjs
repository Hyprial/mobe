import assert from 'node:assert/strict';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { openContacts } from '../../support/browser.mjs';
import { ipcCall } from '../../support/daemon.mjs';
import { CONNECTED_READY, waitFor } from '../../support/home.mjs';
import { button } from '../journey.mjs';
import { verifyProvider } from '../service-contacts.mjs';
import { assertProfile, assertSendAccess, assertUnchanged, available, mentions, name, sendLabel } from './evidence.mjs';

const directory = page => page.locator('[data-page="contacts"]');
const agents = page => directory(page).locator('[data-contacts-group="agents"]').getByRole('listitem');
const namesakes = page => agents(page).filter({ has: page.getByText(name, { exact: true }) });
const currentTargets = async ipc => (await ipc('targets', { kind: 'agent' })).targets;
const bare = owner => owner.replace(/^user:/, '');

async function directRows(ipc, from) {
  const entries = [];
  const seen = new Set();
  let cursor;
  do {
    const result = await ipc('conversations.list', { from, kinds: ['direct'], cursor });
    assert.equal(result.recordAvailable, true);
    for (const row of result.conversations) {
      entries.push([row.conversationId, row.peer, row.lastMessageId, row.messages]);
    }
    cursor = result.nextCursor;
    assert.ok(!seen.has(cursor));
    seen.add(cursor);
  } while (cursor);
  return entries.sort(([a], [b]) => a.localeCompare(b));
}

async function prepare(session, fixture) {
  const { ipc } = session;
  const { org, others, people } = fixture;
  assert.equal(people.length, 3);
  assert.equal(new Set([fixture.root, ...others]).size, 3);
  const [left, local, right] = people.map(person => ({ ...person, account: bare(person.owner) }));
  const peers = [left, local, right];
  for (const field of ['account', 'uri', 'id']) {
    assert.ok(peers.every(peer => peer[field]));
    assert.equal(new Set(peers.map(peer => peer[field])).size, 3);
  }
  const current = (await ipc('org.list')).orgs.filter(row => row.current);
  assert.equal(current.length, 1);
  const [{ name: orgName, spaceId }] = current;
  assert.ok(orgName && spaceId && current[0].org === org && org === 'group-' + spaceId);
  const targets = await currentTargets(ipc);
  assert.ok([left, right].every(person => available(targets, person, org)));
  console.log('two distinct provider targets in current organization');
  const inbox = (await ipc('targets', { kind: 'user' })).targets.filter(row => row.status === 'local-inbox');
  assert.equal(inbox.length, 1);
  const snapshot = () => directRows(ipc, inbox[0].targetUri);
  const before = await snapshot();
  const unchanged = async () => assertUnchanged(session.methods, before, await snapshot());
  const roster = async () => {
    const { members } = await ipc('orgfs.members', { spaceId });
    assert.ok(members.every(row => row.space_id === spaceId));
    return new Set(members.map(row => bare(row.user)));
  };
  await waitFor(async () => {
    const accounts = await roster();
    return peers.every(peer => accounts.has(peer.account));
  }, 'three independent roster entries', 20_000);
  console.log('provider accounts and direct conversation baseline confirmed');
  for (const [i, peer] of [left, right].entries()) {
    const endpoint = join(others[i], 'state', 'daemon.sock');
    peer.call = (method, params) => ipcCall(endpoint, method, params);
    const owned = (await peer.call('agent.list', {})).agents.filter(agent => agent.uri === peer.uri);
    assert.equal(owned.length, 1);
    assert.ok(owned[0].agentId === peer.id && owned[0].owner === peer.owner);
    peer.duty = i === 0 ? '整理测试目录' : '核对测试日程';
  }
  return { org, orgName, left, right, peers, roster, unchanged };
}

async function setDuty(person) {
  const read = async () => (await person.call('agent.cell.get', { name: person.uri })).cell;
  const cell = await read();
  await person.call('agent.cell.update', {
    name: person.uri, expectedRevision: cell.revision, params: { ...cell.params, responsibility: person.duty },
  });
  assert.equal((await read()).params.responsibility, person.duty);
}

async function filter(page) {
  const view = directory(page);
  const only = view.getByText('只看 Agent', { exact: true });
  const search = view.locator('input[type="search"], input[placeholder*="搜索"]');
  assert.ok(await only.isVisible() && await search.isVisible(), 'Agent filter or contact search missing');
  await only.click();
  assert.ok(await only.evaluate(el => !!el.closest('[aria-pressed="true"],[aria-selected="true"],[aria-checked="true"]')));
  assert.equal(await view.locator('[data-contacts-group="members"]').getByRole('listitem').count(), 0);
  await search.fill('absent-agent-3176');
  await agents(page).first().waitFor({ state: 'hidden' });
  await search.fill(name);
  await namesakes(page).nth(1).waitFor();
  assert.equal(await namesakes(page).count(), await agents(page).count());
}

async function profiles(page, data) {
  const rows = namesakes(page);
  const records = new Map();
  const count = await rows.count();
  assert.ok(count >= 2 && count <= 3);
  for (let index = 0; index < count; index++) {
    const row = rows.nth(index);
    const summary = await row.innerText();
    await row.getByText(name, { exact: true }).click();
    const dialog = page.getByRole('dialog', { name, exact: true });
    const panel = page.getByRole('complementary', { name, exact: true });
    await dialog.or(panel).first().waitFor();
    if (await dialog.isVisible()) {
      const profile = await dialog.innerText();
      const matches = data.peers.filter(peer => mentions(profile, peer.account));
      assert.equal(matches.length, 1);
      const [provider] = matches;
      assert.ok(!records.has(provider.uri));
      records.set(provider.uri, { summary, profile, row });
      await page.keyboard.press('Escape');
      await dialog.waitFor({ state: 'hidden' });
    } else {
      await button(panel, '关闭面板').click();
      await panel.waitFor({ state: 'hidden' });
      if (!await directory(page).isVisible()) await openContacts(page);
    }
  }
  assert.ok(records.has(data.left.uri) && records.has(data.right.uri));
  return records;
}

async function withdraw({ right, org }) {
  const preview = await right.call('org.leave', { org });
  assert.equal(preview.phase, 'pending-confirmation');
  const result = await right.call('org.leave', {
    org, confirmed: true, operationId: preview.operationId, deviceIds: preview.deviceIds,
  });
  assert.equal(result.confirmed, true);
  console.log('one provider confirmed departure from the isolated organization');
}

async function checkRemaining(page, data) {
  const rows = namesakes(page);
  await rows.filter({ hasText: data.left.account }).waitFor();
  const evidence = [];
  const unidentified = [];
  for (const row of await rows.all()) {
    const summary = await row.innerText();
    const controls = row.getByRole('button', { name: sendLabel }).filter({ hasNot: page.getByText(name, { exact: true }) });
    const enabled = (await Promise.all((await controls.all()).map(control => control.isEnabled()))).filter(Boolean).length;
    const entry = { summary, enabled };
    evidence.push(entry);
    if (enabled && !data.peers.some(peer => mentions(summary, peer.account))) unidentified.push({ row, entry });
  }
  assert.ok(unidentified.length <= 1);
  for (const { row, entry } of unidentified) {
    await row.getByText(name, { exact: true }).click();
    const panel = page.getByRole('complementary', { name, exact: true });
    await button(panel, '编辑资料').waitFor();
    entry.localPanel = true;
    await button(panel, '关闭面板').click();
    await panel.waitFor({ state: 'hidden' });
    if (!await directory(page).isVisible()) await openContacts(page);
  }
  assertSendAccess(evidence, data);
}

async function recover(session, data, records, { check, block }) {
  const { page } = session;
  const { left, right } = data;
  const send = row => button(row, '给 ' + name + ' 发消息');
  const access = async () => {
    await checkRemaining(page, data);
    await data.unchanged();
  };
  let previous;
  const ready = await check('recovery', async () => {
    const row = records.get(right.uri).row;
    await row.getByText(name, { exact: true }).click();
    const card = page.getByRole('dialog', { name, exact: true });
    await card.waitFor();
    assert.ok(mentions(await card.innerText(), right.account));
    await page.keyboard.press('Escape');
    await card.waitFor({ state: 'hidden' });
    assert.ok(await send(row).isEnabled());
    previous = await send(row).elementHandle();
  });
  if (!ready) return;
  try {
    await withdraw(data);
  } catch {
    block('recovery', 'provider departure not confirmed by the isolated directory');
    return;
  }
  const withdrawn = await check('recovery', async () => {
    await waitFor(async () => {
      const rows = await currentTargets(session.ipc);
      return available(rows, left, data.org) && !rows.some(row => row.targetUri === right.uri && row.deliverable);
    }, 'one provider withdrawn, other provider retained', 40_000);
  });
  if (!withdrawn) return;
  await check('recovery', async () => {
    await waitFor(() => previous.evaluate(el => !el.isConnected || el.disabled || el.getAttribute('aria-disabled') === 'true'),
      'old send control withdrawn', 15_000);
    await access();
  });
  await check('recovery', async () => {
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    await openContacts(page);
    const accounts = await data.roster();
    assert.ok(accounts.has(left.account) && !accounts.has(right.account));
    await access();
  });
}

await verifyProvider('F07.02', fileURLToPath(import.meta.url), async (session, fixture, steps) => {
  const { check, block } = steps;
  const { page } = session;
  let data;
  try {
    data = await prepare(session, fixture);
  } catch {
    for (const step of ['action', 'outcome', 'recovery']) block(step, 'independent provider identities unavailable');
    return;
  }
  let dutiesReady = false;
  try {
    for (const provider of [data.left, data.right]) await setDuty(provider);
    dutiesReady = true;
    console.log('distinct responsibilities confirmed on both providers');
  } catch {
    block('outcome', 'provider responsibilities not confirmed');
  }
  const opened = await check('action', async () => {
    await openContacts(page);
    await namesakes(page).nth(1).waitFor();
  });
  if (!opened) return;
  await check('action', () => filter(page));
  let records;
  await check('outcome', async () => {
    records = await profiles(page, data);
    console.log('both profiles identified by account');
    for (const peer of [data.left, data.right]) {
      const { profile, summary } = records.get(peer.uri);
      if (dutiesReady) assertProfile(profile, peer, data.peers, data.orgName);
      assert.ok(mentions(summary, peer.account));
    }
  });
  await check('outcome', data.unchanged);
  if (!records) return block('recovery', 'both provider identities required before withdrawing one');
  await recover(session, data, records, steps);
});
