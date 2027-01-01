/** F04.02 exercises desktop logout twice on one home. Mobile connection loss needs the separate #3182 lab. */
import assert from 'node:assert/strict';
import { waitFor } from '../../support/home.mjs';
import { recentConversation } from '../../support/browser.mjs';
import { settings } from '../desktop.mjs';
import { button } from '../journey.mjs';
import { approve, ownerReady, terminal } from '../account-change/change.mjs';
import { clean, guard, prepare, recover } from '../account-change/workspace.mjs';
import { historyRefused, reconciled, signedOut } from './evidence.mjs';
import { missing, normal } from './receipt.mjs';

async function signIn(session) {
  const attempts = [];
  await button(session.page, '立即加入').waitFor();
  await approve(session, attempts);
  await ownerReady(session);
  assert.equal(attempts.length, 1);
  return attempts[0];
}

async function confirmation({ page, username }) {
  await settings(page);
  await button(page, '账号与登录').click();
  await page.getByText(username + '（本机账号）', { exact: true }).waitFor();
  await button(page, '退出本机登录').click();
  const dialog = page.getByRole('dialog', { name: '退出本机登录', exact: true });
  await dialog.getByText(/本机.*daemon 继续运行.*Agent 不受影响.*同一个账号/).waitFor();
  const submit = button(dialog, '退出登录');
  assert.ok(await submit.isEnabled());
  return () => submit.click();
}

function history(ipc, { from, conversationId }) {
  return ipc('conversations.history', { from, conversationId, mode: 'tail', limit: 50 });
}

async function privateAfterLogout({ page, ipc }, original) {
  await waitFor(async () => signedOut(await ipc('onboarding.status').catch(() => null)), 'signed-out desktop');
  const ping = await ipc('ping');
  assert.equal(ping.phase, 'bootstrap');
  assert.equal(ping.nodeId, original.device);
  await button(page, '立即加入').waitFor();
  await page.getByText('请先登录', { exact: true }).waitFor();
  assert.equal(await recentConversation(page, original.conversationId).count(), 0);
  assert.ok(await clean([page], original.markers));
  let refusal;
  try {
    await history(ipc, original);
  } catch (error) {
    refusal = JSON.parse(error.message);
  }
  assert.ok(historyRefused(refusal));
}

async function refresh(session, original) {
  await session.page.reload({ waitUntil: 'domcontentloaded' });
  await privateAfterLogout(session, original);
}

function countRequests(page, proof) {
  const origin = new URL(page.url()).origin;
  let submissions = 0;
  let allowed = 0;
  proof.noDuplicate = true;
  page.on('request', request => {
    if (request.url() === origin + '/daemon/request/auth.logout' && ++submissions > allowed) proof.noDuplicate = false;
  });
  return async (session) => {
    const click = await confirmation(session);
    assert.equal(submissions, allowed);
    allowed += 1;
    return click;
  };
}

export async function confirmLogout(session) {
  const { ipc, page, proof } = session;
  const ask = countRequests(page, proof);
  const poll = id => terminal(ipc, id, 'accepted');
  const first = await signIn(session);
  await button(page, '我的账号').waitFor({ timeout: 45_000 });
  const original = await prepare(session);
  assert.equal((await ipc('ping')).nodeId, original.device);
  const initial = await history(ipc, original);
  assert.ok(initial.entries.some(row => row.messageId === original.messageId && row.message === original.message));
  await guard(page, original.org, proof);
  proof.prepared = true;
  const receipt = await normal(page, await ask(session), poll);
  proof.confirmed = true;
  await privateAfterLogout(session, original);
  await refresh(session, original);
  proof.private = true;
  const second = await signIn(session);
  assert.ok(first.id !== second.id && first.code !== second.code);
  await recover(session, [page], original);
  assert.ok(proof.sameDevice && proof.history);
  proof.restored = true;
  await missing(page, await ask(session), poll, receipt, proof);
  if (!proof.checked) return;
  await privateAfterLogout(session, original);
  proof.welcome = true;
  await refresh(session, original);
  proof.refreshed = true;
  proof.reconciled = reconciled(proof);
}
