/** F24.06. Same browser, same origin, different signed-in operators and a real revocation. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { launchBrowser, recentConversation } from '../support/browser.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { CONNECTED_READY, waitFor } from '../support/home.mjs';
import { freePort } from '../support/ipc-proxy.mjs';
import { inSameTab } from './feed-session.mjs';
import { cancelDraft, checkDraft, openDraft, reopenDraft, startDraft } from './draft-dialog.mjs';
import { compose, field, item, labels, mode, select, tags, text } from './publication.mjs';

const [ownerRoot, memberRoot, conversationId, original] = process.argv.slice(2);

async function actor(root) {
  const ipc = (method, params) => ipcCall(join(root, 'state', 'daemon.sock'), method, params);
  const login = await ipc('onboarding.status', {});
  assert.ok(login.authenticated && login.deviceReady && !login.loginExpired && login.owner);
  const from = 'user:' + login.owner;
  const call = (method, params = {}) => ipc(method, { ...params, conversationId, from });
  const view = await call('conversations.get');
  assert.equal(view.self, from);
  return { root, from, call, view };
}

async function removed(member, joinId) {
  const { items } = await member.call('conversations.members.leave.status');
  if (items.length !== 1 || items[0].joinId !== joinId || items[0].phase !== 'removed' ||
      items[0].conversationId !== conversationId || items[0].account !== member.from ||
      items[0].available !== false) return false;
  try {
    await member.call('conversations.history', { mode: 'tail', limit: 20 });
  } catch (error) {
    const info = JSON.parse(error.message);
    if (info.code === 'DAEMON_UNAVAILABLE') throw error;
    assert.equal(info.code, 'CONVERSATION_NOT_MEMBER');
    assert.equal(info.data?.reason, 'removed');
    assert.equal(info.data?.conversationId, conversationId);
    return true;
  }
  return false;
}

async function exercise(page, port, owner, member, joinId, result) {
  const actions = [];
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (path.endsWith('/conversations.post') || path.endsWith('/feed.blocks.publish')) actions.push(path);
  });
  let origin;
  const visit = (who, check) => inSameTab({ page, port, root: who.root }, async () => {
    origin ??= new URL(page.url()).origin;
    if (new URL(page.url()).origin !== origin) throw new Error('different origin');
    await select(page, conversationId);
    await item(page, original).waitFor();
    await check();
  });
  const enter = async () => {
    if (result.direct) {
      const draft = await reopenDraft(page);
      await checkDraft(draft);
      return draft;
    }
    await compose(page);
    await mode(page).click();
    await mode(page).click();
    assert.equal(await field(page).inputValue(), text);
    assert.equal(await labels(page).inputValue(), tags);
  };
  const absence = async () => {
    await recentConversation(page, conversationId).waitFor({ state: 'detached' });
    await item(page, original).waitFor({ state: 'detached' });
    if (result.direct) await page.getByRole('dialog').waitFor({ state: 'hidden' });
    const leaked = await page.locator('input, textarea').evaluateAll(
      (inputs, values) => inputs.some(input => values.includes(input.value)), [text, tags],
    );
    assert.equal(leaked, false);
  };
  await visit(member, async () => {
    result.direct = await startDraft(page).isVisible();
    const draft = await enter();
    if (result.direct) await cancelDraft(draft);
  });
  await visit(owner, async () => {
    if (result.direct) {
      const draft = await openDraft(page);
      await checkDraft(draft, true);
      await cancelDraft(draft);
      return;
    }
    if (!await labels(page).count()) await mode(page).click();
    assert.equal(await field(page).inputValue(), '');
    assert.equal(await labels(page).inputValue(), '');
  });
  await visit(member, async () => {
    await enter();
    const originalIds = owner.view.members.map(row => row.memberId);
    assert.equal(originalIds.filter(id => id === member.from).length, 1);
    const expected = originalIds.filter(id => id !== member.from).sort();
    const receipt = await owner.call('conversations.members.remove', {
      memberId: member.from, idempotencyKey: randomUUID(),
    });
    assert.ok(typeof receipt.entryId === 'string' && receipt.entryId.trim());
    for (const roster of [receipt, await owner.call('conversations.get')]) {
      assert.equal(roster.ok, true);
      assert.equal(roster.conversationId, conversationId);
      assert.deepEqual(roster.members.map(row => row.memberId).sort(), expected);
    }
    await waitFor(() => removed(member, joinId), 'original group membership revoked', 60000);
    await absence();
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    await absence();
    const { entries } = await owner.call('conversations.history', { mode: 'tail', limit: 50 });
    assert.equal(entries.filter(row => row.messageId === original).length, 1);
    assert.equal(entries.filter(row => row.message === text).length, 0);
    assert.equal(actions.length, 0);
  });
}

const owner = await actor(ownerRoot);
const member = await actor(memberRoot);
assert.ok(owner.from !== member.from && owner.view.canManageMembers && !member.view.canManageMembers);
const { items } = await member.call('conversations.members.leave.status');
assert.ok(items.length === 1 && items[0].joinId && items[0].available && items[0].phase === 'member');
const browser = await launchBrowser();
const result = { direct: false, verified: false };
try {
  const page = await browser.newPage({ viewport: { width: 1366, height: 820 } });
  page.setDefaultTimeout(16000);
  await exercise(page, await freePort(), owner, member, items[0].joinId, result);
  result.verified = true;
} catch (error) {
  if (!(error instanceof assert.AssertionError || error.name === 'TimeoutError' ||
        error.message.startsWith('timed out waiting for '))) throw error;
} finally {
  await browser.close();
}
console.log(JSON.stringify(result));
