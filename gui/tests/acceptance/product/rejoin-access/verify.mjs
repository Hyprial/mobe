import assert from 'node:assert/strict';
import { openOrgDialog } from '../../org/org-page.mjs';
import { launchBrowser } from '../../support/browser.mjs';
import { CONNECTED_READY } from '../../support/home.mjs';
import { button, inBrowser } from '../journey.mjs';
import { item, select } from '../publication.mjs';
import { controlSeat } from './control.mjs';
import { call, lostGroup, retained, socket } from '../removal/rights.mjs';
import { original } from '../rejoin/directory.mjs';
import { matchesJoin } from '../rejoin/evidence.mjs';

const report = { stage: 'startup', action: 'BLOCKED', group: 'BLOCKED', peer: 'BLOCKED' };

function record(role, value) {
  if (report[role] === 'FAIL') return;
  if (value === 'FAIL') console.log('F08.06 failed ' + role);
  report[role] = value;
}

function unavailable() {
  throw new Error('unavailable');
}

async function revoke(lab) {
  const [owner, , target] = lab.peers;
  const { grantId, org, port } = lab;
  async function record() {
    const reply = await call(owner, 'service.grants', { org, port, includeRevoked: true });
    if (reply.limitedGrantors?.length || reply.unreadableOrgs?.length) unavailable();
    const rows = reply.granted.filter(row => row.grantId === grantId);
    const [row] = rows;
    assert.ok(rows.length === 1 && row.org === org && row.grantor === owner.account &&
      row.recipient.owner === target.account && row.recipient.deviceId === target.device &&
      row.service.deviceId === owner.device && row.service.port === port);
    return row;
  }
  const before = await record();
  assert.ok(before.effective === true && before.revokedAtMs === null);
  report.stage = 'revoke';
  const receipt = await call(owner, 'service.revoke', { org, grantId });
  assert.ok(receipt.revoked === true && receipt.grantId === grantId);
  const withdrawn = await record();
  assert.ok(withdrawn.effective === false && Number.isSafeInteger(withdrawn.revokedAtMs) && withdrawn.revokedAtMs > 0);
}

async function join(page, lab) {
  const [owner] = lab.peers;
  const invite = await call(owner, 'org.invite', { org: lab.org, verifyAccount: true });
  assert.ok(invite.link?.startsWith('mobe://join#v4.') && invite.org === lab.org && invite.spaceId === lab.spaceId);
  assert.ok(Date.parse(invite.expiresAt) > Date.now());
  const dialog = await openOrgDialog(page);
  await dialog.getByRole('tab', { name: '用邀请链接加入', exact: true }).click();
  await dialog.getByLabel('邀请码或邀请链接').fill(invite.link);
  const endpoint = new URL('/daemon/request/org.join', page.url()).href;
  const [response] = await Promise.all([
    page.waitForResponse(async res => res.url() === endpoint && res.request().method() === 'POST' &&
      (await res.json()).code !== 'REQUEST_PENDING', { timeout: 165_000 }),
    button(dialog, '加入组织').click(),
  ]);
  const body = await response.json();
  assert.ok(response.request().postDataJSON()?.link === invite.link);
  assert.ok(response.ok() && body.ok && matchesJoin(body.result, lab));
  await dialog.getByRole('status').filter({ hasText: '已加入' }).first().waitFor();
  await button(dialog, '完成').click();
  await dialog.waitFor({ state: 'hidden' });
}

async function groupDecision(lab) {
  try {
    await lostGroup(lab, unavailable, 'F08.06');
    return 'PASS';
  } catch (error) {
    return error instanceof assert.AssertionError ? 'FAIL' : 'BLOCKED';
  }
}

async function exercise({ page, count }, lab) {
  const [, kept, target] = lab.peers;
  report.stage = 'original';
  const directory = await original(page, lab);
  const chat = actor => ({ from: 'user:' + actor.account, conversationId: lab.group });
  const initial = await call(target, 'conversations.get', chat(target));
  assert.ok(initial.self === chat(target).from && initial.canManageMembers === false);
  await select(page, lab.group);
  await item(page, lab.original).getByText(lab.marker, { exact: true }).first().waitFor();
  report.stage = 'remove';
  if (!await directory.remove(unavailable)) unavailable();
  report.stage = 'check-grant';
  await revoke(lab);
  report.stage = 'retained';
  async function checkPeer() {
    const { items } = await call(kept, 'conversations.members.leave.status', chat(kept));
    return controlSeat(items, { org: lab.org, id: lab.group, join: kept.join }, kept);
  }
  try {
    await retained(lab);
  } catch (error) {
    if (await checkPeer() === 'FAIL') record('peer', 'FAIL');
    throw error;
  }
  const absent = await groupDecision(lab);
  if (absent === 'FAIL') record('group', 'FAIL');
  await directory.same();
  assert.equal(count('org.join'), 0);
  report.stage = 'join';
  await join(page, lab);
  report.stage = 'seat';
  await directory.current(unavailable);
  report.action = 'PASS';
  report.stage = 'group';
  const returned = await groupDecision(lab);
  record('group', absent === 'PASS' || returned === 'FAIL' ? returned : 'BLOCKED');
  record('peer', await checkPeer());
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.locator(CONNECTED_READY).waitFor();
  await directory.same();
  if (await page.locator('[data-conversation-id="' + lab.group + '"]:visible').count()) record('group', 'FAIL');
  if (report.group === 'PASS') record('group', await groupDecision(lab));
  report.stage = 'complete';
}

async function run() {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  const chunks = [];
  for await (const data of process.stdin) chunks.push(data);
  const lab = JSON.parse(Buffer.concat(chunks).toString());
  const target = lab.peers[2];
  report.stage = 'browser';
  const browser = await launchBrowser();
  try {
    report.stage = 'window';
    await inBrowser({ root: target.root, socket: socket(target), browser, visit: session => exercise(session, lab) });
  } finally {
    await browser.close();
  }
}

await run().catch(error => {
  if (report.group !== 'FAIL') report.group = 'BLOCKED';
  const frame = error.stack?.match(/(?:directory|verify|rights|membership|journey|browser|cli)\.mjs:\d+:\d+/)?.[0];
  const kind = error instanceof assert.AssertionError ? 'assertion' :
    error.name === 'TimeoutError' || error.message.startsWith('timed out waiting for ') ? 'timeout' : 'unavailable';
  report.reason = [kind, frame].filter(Boolean).join(' ');
});
console.log(JSON.stringify(report));
