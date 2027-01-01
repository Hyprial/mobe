import assert from 'node:assert/strict';
import { openOrganisation } from '../support/browser.mjs';
import { recheckTwice } from './stream-recheck.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, button, input, messages, submit, token } from './support/chat.mjs';
import { fixtureFor, receipt, Unavailable } from './support/runtime.mjs';
import { attempts, inspect } from './support/recheck.mjs';
import { deviceReceipt, verifyDevicePair } from './receipt-progress.mjs';
import { checkQueries, sameOperation, verifyAttempts, verifyMissingSend } from './delivery-proof.mjs';

const send = 'message.send';
const read = 'message.send.key_lookup';
const { fixture, connect } = fixtureFor('3178', [send, 'conversations.post', read, 'conversations.history', 'conversations.list']);
const path = method => '**/daemon/request/' + method;

async function open(view, name) {
  await openOrganisation(view.page, 'members');
  await button(view.page.locator('[data-org-section="members"]'), '给 ' + name + ' 发消息').click();
  await input(view.page).waitFor();
}

export async function historyEvidence(control) {
  const snapshot = await control('history');
  if (snapshot == null) throw new Unavailable('No conversation evidence');
  assert.ok(!snapshot.invalid && snapshot.directId && Array.isArray(snapshot.direct));
  return snapshot;
}

export async function stopReceiver(control) {
  const result = await control('receiver-offline');
  if (result == null) throw new Unavailable('Receiver cannot be stopped');
  assert.equal(result, true, 'Receiver did not stop');
}

export async function restoreReceiver(control) {
  const url = await control('receiver-online').catch(error => {
    throw new Error('Receiver recovery failed', { cause: error });
  });
  assert.ok(typeof url === 'string' && url.length > 0, 'Receiver recovery failed');
  return url;
}

export const offlineRecheck = () => fixture('offline', async ({ views: [sender], info, control, browser }) => {
  await open(sender, info.nameB);
  const initial = await submit(sender, token());
  const baseline = attempts(sender).length;
  await stopReceiver(control);
  const text = token();
  const { result } = await submit(sender, text);
  const id = result.messageId;
  assert.equal(result.conversationId, initial.result.conversationId);
  assert.notEqual(id, initial.result.messageId);
  const snapshot = await historyEvidence(control);
  assert.deepEqual(snapshot.direct, [initial.result.messageId, id].sort());
  const detail = await inspect(sender, snapshot.directId, id, text, {
    from: 'user:' + info.uidA, to: 'user:' + info.uidB, conversation: result.conversationId,
  });
  const before = { ...await detail.recheck(), writes: attempts(sender).length };
  assert.equal(before.writes, baseline + 1);
  assert.equal(before.status, '已写入原对话，送达未确认');
  await detail.close();
  const url = await restoreReceiver(control);
  const reader = await connect(browser, url);
  await open(reader, info.nameA);
  const received = bubble(reader.page, id);
  await received.waitFor({ timeout: 45_000 });
  assert.equal((await received.innerText()).trim(), text);
  const after = await deviceReceipt(sender, snapshot.directId, id, text, reader, info, result);
  verifyDevicePair(before, after);
  assert.deepEqual(await historyEvidence(control), snapshot);
  assert.equal(attempts(sender).length, baseline + 1);
  assert.equal(attempts(reader).length, 0);
});

export const interrupt = key => ({ step, probe }) => fixture('direct', async ({ views: [sender, reader], info, control }) => {
  const { page, calls } = sender;
  await open(sender, info.nameB);
  const initial = await submit(sender, token());
  await open(reader, info.nameA);
  await bubble(reader.page, initial.result.messageId).waitFor();
  const text = token();
  const expected = { target: 'user:' + info.uidB, conversationId: initial.result.conversationId, text };
  const lookup = button(page, '查询原消息结果');
  const start = calls.length;
  const writes = () => calls.slice(start).filter(c => c.method === send).map(c => c.params);
  const queries = since => calls.slice(since).filter(c => c.method === read).map(c => c.params);
  const verifyDraft = async count => verifyAttempts(writes(), count, await input(page).inputValue(), expected);
  const attempts = key === 'before-write' ? 2 : 1;
  const settledQueries = key === 'lookup' ? 2 : 1;
  await input(page).fill(text);
  if (key === 'before-write') await step(key, async () => {
    await page.route(path(send), route => route.abort('internetdisconnected'), { times: 1 });
    await button(page, '发送').click();
    await lookup.waitFor();
    await verifyDraft(1);
    await page.context().setOffline(true);
    await page.waitForFunction(() => !navigator.onLine);
    await page.context().setOffline(false);
    await page.waitForFunction(() => navigator.onLine);
    await verifyDraft(1);
    assert.equal(queries(start).length, 0);
    const since = calls.length;
    await lookup.click();
    const { result } = await receipt(calls, read, since);
    verifyMissingSend(writes()[0], queries(start), result, expected);
    assert.equal(await messages(reader.page).filter({ hasText: text }).count(), 0);
    await button(page, '放弃该操作键').click();
    await lookup.waitFor({ state: 'hidden' });
    assert.equal(queries(start).length, 1);
    await verifyDraft(1);
  });
  const offset = calls.length;
  let actual;
  await step('action', async () => {
    await page.route(path(send), async route => {
      actual = await (await route.fetch({ maxRetries: 0 })).json();
      if (key === 'lookup') await page.context().setOffline(true);
      await route.abort('connectionreset');
    }, { times: 1 });
    await verifyDraft(attempts - 1);
    await button(page, '发送').click();
    await lookup.waitFor();
    assert.equal(actual?.ok, true);
    assert.equal(actual.result.ok, true);
    assert.equal(writes().length, attempts);
    assert.equal(actual.result.actingPrincipal, 'user:' + info.uidA);
    assert.equal(actual.result.operationId, writes().at(-1).idempotencyKey);
    assert.equal(actual.result.conversationId, expected.conversationId);
    assert.ok(actual.result.messageId);
    if (attempts === 2) assert.notEqual(writes()[0].idempotencyKey, writes()[1].idempotencyKey);
  });
  const original = writes().at(-1);
  const id = actual.result.messageId;
  if (key === 'lookup') await step(key, async () => {
    await page.context().setOffline(false);
    await page.route(path(read), route => route.abort(), { times: 1 });
    assert.equal(queries(offset).length, 0);
    await Promise.all([page.waitForEvent('requestfailed', req => req.url().endsWith('/daemon/request/' + read)), lookup.click()]);
    await lookup.waitFor();
    assert.equal(queries(offset).length, 1);
    checkQueries(original, queries(offset), expected);
    assert.equal(writes().length, attempts);
  });
  await step('outcome', async () => {
    assert.equal(queries(offset).length, settledQueries - 1);
    const since = calls.length;
    await lookup.click();
    const { result } = await receipt(calls, read, since);
    assert.equal(queries(offset).length, settledQueries);
    sameOperation(original, queries(offset), result, { ...expected, messageId: id });
    await bubble(reader.page, id).waitFor();
    assert.equal((await bubble(reader.page, id).innerText()).trim(), text);
    await lookup.waitFor({ state: 'hidden' });
  });
  if (key === 'receipt') await step(key, async () => {
    assert.equal(actual.result.deliveries.length, 1);
    const [delivery] = actual.result.deliveries;
    assert.ok(delivery.accepted && delivery.target === expected.target && delivery.messageId === id);
    const row = messages(page).and(page.locator('[data-message-id="' + id + '"]'));
    await row.waitFor();
    assert.doesNotMatch(await row.innerText(), /已读|任务完成/);
    const document = calls.findLast(c => c.method === 'conversations.history' &&
      c.answer?.result?.entries?.some(entry => entry.messageId === id))?.params.conversationId;
    const snapshot = await historyEvidence(control);
    assert.ok(snapshot?.directId);
    if (document) assert.equal(document, snapshot.directId);
    await deviceReceipt(sender, snapshot.directId, id, text, reader, info, actual.result);
    assert.equal(queries(offset).length, settledQueries);
  });
  await step('recovery', async () => {
    await reader.page.reload({ waitUntil: 'domcontentloaded' });
    await open(reader, info.nameA);
    await bubble(reader.page, id).waitFor();
    assert.equal((await bubble(reader.page, id).innerText()).trim(), text);
    assert.equal(await messages(reader.page).filter({ hasText: text }).count(), 1);
    await waitFor(async () => (await historyEvidence(control)).direct.includes(id), 'committed original');
    assert.deepEqual((await historyEvidence(control)).direct, [initial.result.messageId, id].sort());
    assert.equal(writes().length, attempts);
    assert.equal(queries(offset).length, settledQueries);
    checkQueries(original, queries(offset), expected);
  });
  if (key === 'lookup') {
    await step('detail-recheck', async () => {
      const snapshot = await historyEvidence(control);
      const baseline = await control('requests');
      await recheckTwice(sender, {
        document: snapshot.directId, conversation: expected.conversationId, id, text,
        from: 'user:' + info.uidA, to: expected.target,
      }, async () => {
        assert.equal(await control('requests'), baseline);
        assert.deepEqual(await historyEvidence(control), snapshot);
        assert.equal(writes().length, attempts);
        assert.equal(queries(offset).length, settledQueries);
        checkQueries(original, queries(offset), expected);
      });
    });
  }
});
