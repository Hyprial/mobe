import assert from 'node:assert/strict';
import { openOrgDialog, sidebarPill } from '../../org/org-page.mjs';
import { launchBrowser } from '../../support/browser.mjs';
import { CONNECTED_READY } from '../../support/home.mjs';
import { button, inBrowser, product } from '../journey.mjs';
import { item, select } from '../publication.mjs';
import { call, lostGroup, socket } from '../removal/rights.mjs';
import { failure } from '../removal/evidence.mjs';
import { matchesJoin } from './evidence.mjs';
import { original } from './directory.mjs';

async function start(session, lab, block) {
  const { page, count } = session;
  const [owner, , actor] = lab.peers;
  const issued = await call(owner, 'org.invite', { org: lab.org, verifyAccount: true }).catch(failure);
  if (!issued.link) {
    block('action', 'no fresh verified-account invitation available');
    return null;
  }
  assert.ok(issued.org === lab.org && issued.spaceId === lab.spaceId && issued.link.startsWith('mobe://join#v4.'));
  assert.ok(Date.parse(issued.expiresAt) > Date.now());
  const login = await call(actor, 'onboarding.status');
  assert.ok(login.authenticated && login.deviceReady && login.owner === actor.account && !login.loginExpired);
  const dialog = await openOrgDialog(page);
  await dialog.getByRole('tab', { name: '用邀请链接加入', exact: true }).click();
  await dialog.getByLabel('邀请码或邀请链接').fill(issued.link);
  await dialog.getByText(login.username?.trim() || actor.account, { exact: true }).waitFor();
  const submit = button(dialog, '加入组织');
  assert.ok(await submit.isEnabled());
  assert.equal(count('org.join'), 0);
  const url = new URL('/daemon/request/org.join', page.url()).href;
  const attempts = [];
  page.on('request', req => {
    if (req.url() === url) attempts.push(req.method() === 'POST' && req.postDataJSON()?.link === issued.link);
  });
  const progress = dialog.getByRole('navigation', { name: '加入进度', exact: true });
  const observed = progress.getByRole('listitem').nth(3).waitFor().then(() => true, () => false);
  const result = page.waitForResponse(async response => {
    if (response.url() !== url || response.request().method() !== 'POST') return false;
    return (await response.json().catch(() => null))?.code !== 'REQUEST_PENDING';
  }, { timeout: 165_000 }).catch(() => null);
  await Promise.all([page.waitForRequest(url), submit.click()]);
  assert.ok(attempts.length && attempts.every(Boolean));
  return { dialog, attempts, observed, result };
}

async function accept(lab, invitation, block) {
  const { attempts, observed, result } = invitation;
  const [reply, shown] = await Promise.all([result, observed]);
  assert.ok(attempts.every(Boolean));
  if (!reply) {
    block('outcome', 'no final account invitation response within the join window');
    return false;
  }
  const body = await reply.json();
  if (['SERVICE_UNAVAILABLE', 'MEMBERSHIP_SIDECAR_TIMEOUT', 'ORG_ACTOR_TIMEOUT'].includes(body.code)) {
    block('outcome', 'account invitation service unavailable');
    return false;
  }
  console.log('F08.03 join response', { accepted: body.ok === true, progress: shown, attempts: attempts.length });
  assert.ok(reply.status() === 200 && body.ok && matchesJoin(body.result, lab));
  return { shown };
}

async function reopen(page, lab) {
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.locator(CONNECTED_READY).waitFor();
  await sidebarPill(page).filter({ hasText: lab.name }).click();
  const row = page.getByRole('group', { name: '切换组织' }).locator('li[data-org="' + lab.org + '"]');
  await row.locator('button[aria-current="true"]').getByText(/^成员/).waitFor();
  assert.equal(await button(row, '管理 ' + lab.name).count(), 0);
  await row.getByRole('button', { name: /^(组织名册 · |查看)/ }).click();
  await page.getByRole('heading', { name: lab.name, exact: true }).waitFor();
  const panel = page.locator('[data-page="org"] [data-org-section="members"]');
  const rows = panel.getByRole('listitem');
  for (const peer of lab.peers) await rows.getByText(peer.account, { exact: true }).waitFor();
  const self = rows.filter({ has: page.getByText(lab.peers[2].account, { exact: true }) });
  await self.getByText('成员 · 我', { exact: true }).waitFor();
  assert.equal(await rows.count(), lab.peers.length);
  assert.equal(await page.getByRole('button', { name: /邀请成员|编辑组织|移出组织/ }).count(), 0);
}

async function exercise(session, lab, { check, block }) {
  const { page } = session;
  const directory = await original(page, lab);
  await select(page, lab.group);
  await item(page, lab.original).getByText(lab.marker, { exact: true }).first().waitFor();
  console.log('F08.03 original directory and group both readable');
  if (!await directory.remove(block)) return;
  await check('recovery', () => directory.beforeJoin(block));
  await check('recovery', () => lostGroup(lab, block, 'F08.03'));
  let invitation;
  await check('action', async () => {
    await directory.same();
    invitation = await start(session, lab, block);
  });
  if (!invitation) {
    block('recovery', 'fresh invitation not submitted');
    return;
  }
  let joined;
  await check('outcome', async () => {
    joined = await accept(lab, invitation, block);
  });
  if (!joined) {
    block('recovery', 'fresh membership not established');
    return;
  }
  await check('outcome', async () => {
    const { dialog } = invitation;
    await dialog.getByRole('status').filter({ hasText: '已加入' }).first().waitFor();
    await button(dialog, '完成').click();
    await dialog.waitFor({ state: 'hidden' });
    assert.ok(joined.shown);
  });
  await check('outcome', () => directory.current(block));
  await check('recovery', () => lostGroup(lab, block, 'F08.03'));
  await check('recovery', async () => {
    await reopen(page, lab);
    await directory.same();
    assert.equal(await page.locator('[data-conversation-id="' + lab.group + '"]:visible').count(), 0);
    assert.equal(session.count('conversations.members.add'), 0);
    assert.equal(session.count('conversations.post'), 0);
  });
}

await product('F08.03', async steps => {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  const chunks = [];
  for await (const data of process.stdin) chunks.push(data);
  const lab = JSON.parse(Buffer.concat(chunks).toString());
  const target = lab.peers[2];
  const browser = await launchBrowser();
  try {
    await inBrowser({ root: target.root, socket: socket(target), browser,
      visit: session => exercise(session, lab, steps) });
  } finally {
    await browser.close();
  }
}).catch(error => {
  const frame = error.stack?.match(/(?:directory|verify|rights|membership)\.mjs:\d+:\d+/)?.[0];
  console.error('F08.03 prerequisite or runner', error.name, frame);
  process.exitCode = 2;
});
