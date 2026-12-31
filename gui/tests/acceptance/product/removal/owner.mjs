import assert from 'node:assert/strict';
import { sidebarPill } from '../../org/org-page.mjs';
import { openOrganisation } from '../../support/browser.mjs';
import { CONNECTED_READY, waitFor } from '../../support/home.mjs';
import { button } from '../journey.mjs';
import { assertPreview } from '../roles/membership.mjs';
import { assertLocked, management, outage, rosterTab, visibleRoster } from '../roster/session.mjs';
import { checkedRoster, matchesConfirmation } from './evidence.mjs';

const panel = page => management(page).locator('[data-org-section="roster"]');
const targetSheet = (page, peer) => page.getByRole('complementary', { name: '成员 ' + peer.account, exact: true });
const endpoint = page => new URL('/daemon/request/org.remove', page.url()).href;

async function open(page, lab) {
  await sidebarPill(page).filter({ hasText: lab.name }).click();
  const picker = page.getByRole('group', { name: '切换组织' });
  const row = picker.locator('li[data-org="' + lab.org + '"]');
  await row.locator('button[aria-current="true"]').waitFor();
  await button(row, '管理 ' + lab.name).click();
  await page.getByRole('heading', { name: '管理组织 · ' + lab.name, exact: true }).waitFor();
  await rosterTab(page).click();
  await panel(page).waitFor();
}

async function rows(page, peers) {
  const list = panel(page).getByRole('listitem');
  for (const peer of peers) await list.getByText(peer.account, { exact: true }).waitFor();
  assert.equal(await list.count(), peers.length);
}

async function inspectTarget(page, target) {
  const row = panel(page).getByRole('button').filter({ has: page.getByText(target.account, { exact: true }) });
  await row.click();
  await targetSheet(page, target).waitFor();
}

export async function unavailable(session, lab) {
  const { page } = session;
  const target = lab.peers[2];
  const accounts = lab.peers.map(peer => peer.account);
  const offline = outage(session, { ...lab, accounts });
  await offline.read(() => openOrganisation(page, 'members'));
  const members = page.locator('[data-page="org"] [data-org-section="members"]');
  await page.getByRole('heading', { name: lab.name, exact: true }).waitFor();
  await visibleRoster(members, accounts);
  await button(members, '编辑组织').click();
  await management(page).locator('[data-org-section="basics"]').waitFor();
  console.log('F08.02 owner verified the source roster before the outage');
  await offline.start();
  try {
    await rosterTab(page).click();
    await offline.observed();
    await management(page).getByText(/旧名单|旧名册|上次.*(?:名单|名册)|最后一次.*(?:名单|名册)/).first().waitFor();
    await visibleRoster(panel(page), accounts);
    const row = panel(page).getByRole('button').filter({ hasText: target.account });
    if (await row.isVisible() && await row.isEnabled()) await inspectTarget(page, target);
    assert.equal(await management(page).getByText(/已移出|已移除/).count(), 0);
    await assertLocked(session);
  } finally {
    await page.unroute(new URL('/daemon/request/orgfs.members', page.url()).href);
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
  }
}

async function preview(page, lab) {
  const target = lab.peers[2];
  const url = endpoint(page);
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === url && r.request().method() === 'POST'),
    button(targetSheet(page, target), '移出组织').click(),
  ]);
  const body = await response.json();
  assert.ok(response.status() === 200 && body.ok);
  assertPreview(lab, target, response.request().postDataJSON(), body.result);
  const dialog = page.getByRole('dialog', { name: '把 ' + target.account + ' 移出 ' + lab.name + '？', exact: true });
  await dialog.getByText('断连影响', { exact: true }).waitFor();
  await dialog.getByText(target.device, { exact: true }).waitFor();
  assert.ok(await button(dialog, '确认移除').isDisabled());
  return { dialog, operation: body.result.operationId };
}

export async function cancel(session, lab) {
  const { page, count } = session;
  await open(page, lab);
  await rows(page, lab.peers);
  await inspectTarget(page, lab.peers[2]);
  const { dialog } = await preview(page, lab);
  await button(dialog, '取消').click();
  await dialog.waitFor({ state: 'hidden' });
  await targetSheet(page, lab.peers[2]).waitFor();
  await rows(page, lab.peers);
  assert.equal(count('org.remove'), 1);
}

export async function loseReceipt(session, lab) {
  const { page, count } = session;
  const target = lab.peers[2];
  const { dialog, operation } = await preview(page, lab);
  assert.equal(count('org.remove'), 2);
  await dialog.getByLabel('输入组织名确认').fill(lab.name);
  const url = endpoint(page);
  let dispatched = 0;
  let committed = false;
  let lost = false;
  let accepted;
  let confirmation;
  page.on('requestfailed', req => {
    if (req === confirmation) lost = true;
  });
  await page.route(url, async route => {
    const request = route.request();
    if (++dispatched !== 1 || request.method() !== 'POST' ||
        !matchesConfirmation(request.postDataJSON(), lab.org, target, operation)) return route.abort();
    confirmation = request;
    try {
      const answer = await route.fetch({ maxRetries: 0, maxRedirects: 0, timeout: 60_000 });
      const body = await answer.json();
      const result = body.result;
      accepted = answer.status() === 200 && body.ok;
      committed = accepted && result?.phase === 'complete' &&
        result.org === lab.org && result.spaceId === lab.spaceId && result.user === 'user:' + target.account &&
        result.operationId === operation && result.confirmed === true &&
        result.deviceIds?.length === 1 && result.deviceIds[0] === target.device;
    } catch (error) {
      console.log('F08.02 confirmation transport', error.name);
    }
    await route.abort('connectionfailed');
  });
  await button(dialog, '确认移除').click();
  await waitFor(() => lost, 'confirmation response lost', 65_000);
  assert.equal(dispatched, 1);
  assert.equal(accepted, true);
  assert.equal(committed, true);
  console.log('F08.02 lost the receipt for a completed removal');
  return dialog;
}

export async function reread(session, lab, dialog) {
  const { page, count } = session;
  await dialog.getByText(/结果未知|刷新成员名册/).first().waitFor();
  assert.ok(await button(dialog, '确认移除').isDisabled());
  await button(dialog, '取消').click();
  await dialog.waitFor({ state: 'hidden' });
  const url = new URL('/daemon/request/orgfs.members', page.url()).href;
  const [request] = await Promise.all([
    page.waitForRequest(r => r.url() === url && r.method() === 'POST' && r.postDataJSON().spaceId === lab.spaceId),
    page.reload({ waitUntil: 'domcontentloaded' }),
  ]);
  const response = await request.response();
  assert.equal(response?.status(), 200);
  const reply = await response.json();
  assert.equal(reply.ok, true);
  const remaining = lab.peers.slice(0, 2);
  checkedRoster(reply.result, lab.spaceId, remaining.map(peer => peer.account));
  await page.locator(CONNECTED_READY).waitFor();
  await open(page, lab);
  await rows(page, remaining);
  assert.equal(await management(page).getByText(lab.peers[2].account, { exact: true }).count(), 0);
  assert.equal(count('org.remove'), 3);
}
