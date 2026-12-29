/** F05.07. The window owns the selected organization. The daemon owns the two membership proofs.
 * Never infer provenance from the selected pill, a common contact or the most recent document.
 * The only real delivery happens in the one-organization fixture before this browser starts.
 */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { hasTarget } from '../../../../scripts/user-dm-acceptance.mjs';
import { sidebarPill } from '../../org/org-page.mjs';
import { launchBrowser, openContacts } from '../../support/browser.mjs';
import { ipcCall } from '../../support/daemon.mjs';
import { waitFor } from '../../support/home.mjs';
import { bar, button, inBrowser, product } from '../journey.mjs';
import { field, item } from '../publication.mjs';
import { socket } from '../workspace/participants.mjs';
import { copiesOld, draftState, mappedPair, membership, separate } from './evidence.mjs';

const menu = page => page.getByRole('group', { name: '切换组织', exact: true });
const listing = (page, scope) => menu(page).locator('li[data-org="' + scope.org + '"]');
const firstDraft = '甲草稿-' + randomUUID();
const secondDraft = '乙草稿-' + randomUUID();

async function participant(root, own, peer, role, scopes) {
  const call = (method, params = {}) => ipcCall(socket(root), method, params);
  const login = await call('onboarding.status');
  assert.ok(login.authenticated && login.deviceReady && !login.loginExpired && login.owner === own.account);
  const { orgs } = await call('org.list');
  const { targets } = await call('targets', { kind: 'user' });
  for (const scope of scopes) {
    const rows = orgs.filter(row => row.org === scope.org || row.spaceId === scope.spaceId);
    assert.equal(rows.length, 1);
    const [row] = rows;
    assert.ok(row.org === scope.org && row.spaceId === scope.spaceId && row.name && row.state === 'active');
    assert.ok(row.role === role && (!scope.name || scope.name === row.name));
    const { self } = await call('org.network', { org: scope.org });
    assert.ok(self?.owner === own.account && self.deviceId === own.device);
    assert.ok(hasTarget(targets, own.uri, peer.uri, scope.org));
    const roster = await call('orgfs.members', { spaceId: scope.spaceId });
    assert.ok(membership(roster, scope, own, peer));
  }
  return orgs;
}

async function validate(data, initial = false) {
  const { authority, root, owner, member, source, target } = data;
  const scopes = [source, target];
  const left = await participant(authority, owner, member, 'owner', scopes);
  const right = await participant(root, member, owner, 'member', scopes);
  for (const scope of scopes) {
    const name = left.find(row => row.org === scope.org).name;
    assert.equal(right.find(row => row.org === scope.org).name, name);
    scope.name = name;
  }
  if (initial) {
    for (const rows of [left, right]) assert.deepEqual(rows.filter(row => row.current).map(row => row.org), [source.org]);
  }
}

async function showMenu(page, current) {
  await sidebarPill(page).filter({ hasText: current.name }).click();
  await listing(page, current).locator('button[aria-current="true"]').waitFor();
  assert.equal(await menu(page).locator('[data-org] button[aria-current="true"]').count(), 1);
}

async function confirmSelection(page, current) {
  await showMenu(page, current);
  await page.keyboard.press('Escape');
  await menu(page).waitFor({ state: 'hidden' });
}

async function switchTo(page, current, next) {
  await showMenu(page, current);
  await button(listing(page, next), next.name).click();
  await menu(page).waitFor({ state: 'hidden' });
  await confirmSelection(page, next);
}

async function contact(page, data, scope) {
  await openContacts(page);
  const team = page.locator('[data-page="contacts"] [data-contacts-group="members"]');
  console.log('F05.07 checking the active roster');
  await team.getByRole('heading').filter({ hasText: scope.name }).waitFor();
  const account = data.owner.account;
  const person = team.getByRole('listitem').filter({ has: page.getByText(account, { exact: true }) });
  await person.waitFor();
  console.log('F05.07 found the same person in this roster');
  const start = button(person, '给 ' + account + ' 发消息');
  await start.waitFor();
  assert.ok(await start.isEnabled());
  await validate(data);
  await start.click();
  console.log('F05.07 requested a direct conversation without sending');
  await page.locator('[data-page="chat"][data-chat-kind="direct"]').waitFor();
  await field(page).waitFor();
  assert.ok(await field(page).isEditable());
  await sidebarPill(page).filter({ hasText: scope.name }).waitFor();
  await page.locator('.chat-view__subject-name').waitFor();
  console.log('F05.07 opened the conversation in the selected organization');
}

async function recents(page) {
  await bar(page).locator('[data-recents="ready"], [data-recents="empty"]').waitFor();
  const rows = await bar(page).locator('[data-conversation-id]:visible').evaluateAll(items => items.map(row => ({
    peer: row.dataset.objectId, doc: row.dataset.conversationId,
    selected: !!row.querySelector('[aria-current="true"]'),
  })));
  const preview = await bar(page).innerText();
  return { rows, preview };
}

async function inspect(page, data) {
  const { legacy, owner } = data;
  const { rows, preview } = await recents(page);
  const visible = await item(page, legacy.id).getByText(legacy.marker, { exact: true }).first().isVisible();
  const pair = mappedPair(rows, owner.uri, legacy, visible);
  const leaked = copiesOld({ rows, preview, visible }, legacy) ||
    await page.locator('[data-page="chat"]').getByText(legacy.marker, { exact: true }).first().isVisible();
  const value = await field(page).inputValue();
  return { leaked, pair, value };
}

async function guard(page) {
  const origin = new URL(page.url()).origin;
  const blocked = [];
  for (const method of ['message.send', 'conversations.post', 'conversations.create', 'feed.blocks.publish',
    'conversations.block.edit', 'conversations.block.recall', 'service.grant', 'network.expose']) {
    await page.route(origin + '/daemon/request/' + method, route => {
      blocked.push(method);
      return route.abort('blockedbyclient');
    });
  }
  return () => assert.equal(blocked.length, 0);
}

async function exercise({ page }, data, { check, block }) {
  const { source, target } = data;
  const unchanged = await guard(page);
  const open = async (phase, label, scope) => {
    let result;
    if (!await check(phase, () => confirmSelection(page, scope))) return;
    await check('recovery', async () => {
      const leaked = copiesOld({ ...await recents(page), visible: false }, data.legacy);
      console.log('F05.07', label, 'unscoped recent visible', leaked);
      assert.equal(leaked, false);
    });
    await check(phase, async () => {
      await contact(page, data, scope);
      result = await inspect(page, data);
      unchanged();
    });
    if (result) {
      console.log('F05.07', label, {
        legacyVisible: result.leaked, documentObserved: Boolean(result.pair?.doc),
        legacyDocument: result.pair?.doc === data.legacy.doc, draftPresent: Boolean(result.value),
      });
      await check('recovery', async () => assert.equal(result.leaked, false));
    }
    return result;
  };
  const fill = async text => {
    await field(page).fill(text);
    assert.ok(draftState(await field(page).inputValue(), text));
    unchanged();
  };
  const first = await open('action', 'first', source);
  const wroteFirst = first && await check('action', async () => {
    assert.ok(draftState(first.value, ''));
    await fill(firstDraft);
  });
  if (!await check('action', () => switchTo(page, source, target))) {
    block('recovery', 'second organization was not selected');
    return;
  }
  const second = await open('action', 'second', target);
  if (first && second) {
    const distinct = separate(first.pair, second.pair);
    console.log('F05.07 independent IDs', distinct === null ? 'unconfirmed' : distinct);
    if (distinct === null) block('outcome', 'both direct document and delivery IDs required');
    else await check('outcome', async () => assert.ok(distinct));
    await check('outcome', async () => assert.ok(draftState(second.value, '')));
  }
  block('outcome', 'no verified organization-bound delivery path for separate message and search markers');
  const wroteSecond = second && await check('action', () => fill(secondDraft));
  block('action', 'withheld both sends until organization provenance is verified');
  if (!await check('recovery', () => switchTo(page, target, source))) return;
  const restored = await open('recovery', 'restored', source);
  if (!wroteFirst || !wroteSecond || !restored) block('recovery', 'incomplete two-organization comparison');
  else await check('recovery', async () => {
    const intact = draftState(restored.value, firstDraft);
    console.log('F05.07 restored original draft', intact);
    assert.ok(intact);
    if (first.pair) assert.deepEqual(restored.pair, first.pair);
    await validate(data);
    unchanged();
  });
  await check('outcome', async () => unchanged());
}

await product('F05.07', async steps => {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  const input = [];
  for await (const chunk of process.stdin) input.push(chunk);
  const data = JSON.parse(Buffer.concat(input).toString());
  try {
    assert.ok(data.root !== data.authority && data.source.org !== data.target.org &&
      data.source.spaceId !== data.target.spaceId && data.owner.uid !== data.member.uid &&
      data.legacy.doc && data.legacy.send && data.legacy.id && data.legacy.marker);
    await waitFor(() => validate(data, true).then(() => true, () => false), 'two live organization memberships', 75_000);
  } catch {
    steps.block('action', 'two independent rosters and target mappings unavailable');
    return;
  }
  const browser = await launchBrowser();
  try {
    await inBrowser({ root: data.root, socket: socket(data.root), browser,
      visit: session => exercise(session, data, steps) });
  } finally {
    await browser.close();
  }
}).catch(error => {
  console.error('F05.07 runner', error.name, error.stack?.match(/contacts\.mjs:\d+:\d+/)?.[0]);
  process.exitCode = 2;
});
