import assert from 'node:assert/strict';
import { openOrganisation } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, button, input, messages, submit, token } from './support/chat.mjs';
import { fixtureFor, receipt } from './support/runtime.mjs';
import { sameOperation } from './delivery-proof.mjs';

const send = 'message.send';
const read = 'message.send.lookup';
const { fixture } = fixtureFor('3178', [send, read, 'conversations.history']);
const path = method => '**/daemon/request/' + method;

async function open(view, name) {
  await openOrganisation(view.page, 'members');
  await button(view.page.locator('[data-org-section="members"]'), '给 ' + name + ' 发消息').click();
  await input(view.page).waitFor();
}

export const interrupt = key => ({ step }) => fixture('direct', async ({ views: [sender, reader], info, control }) => {
  const { page, calls } = sender;
  await open(sender, info.nameB);
  const initial = await submit(sender, token());
  await open(reader, info.nameA);
  await bubble(reader.page, initial.result.messageId).waitFor();
  const text = token();
  const lookup = button(page, '查询原消息结果');
  const click = async () => {
    await input(page).fill(text);
    await button(page, '发送').click();
  };
  if (key === 'before-write') await step(key, async () => {
    await page.route(path(send), route => route.abort('internetdisconnected'), { times: 1 });
    await click();
    await lookup.waitFor();
    const since = calls.length;
    await lookup.click();
    const { result } = await receipt(calls, read, since, true);
    assert.equal(result.status, 'unknown');
    assert.equal(await messages(reader.page).filter({ hasText: text }).count(), 0);
    await button(page, '放弃该操作键').click();
    await lookup.waitFor({ state: 'hidden' });
  });
  const offset = calls.length;
  const writes = () => calls.slice(offset).filter(c => c.method === send);
  let actual;
  await step('action', async () => {
    await page.route(path(send), async route => {
      actual = await (await route.fetch({ maxRetries: 0 })).json();
      if (key === 'lookup') await page.context().setOffline(true);
      await route.abort('connectionreset');
    }, { times: 1 });
    await click();
    await lookup.waitFor();
    assert.equal(actual?.ok, true);
    assert.equal(writes().length, 1);
    assert.equal(actual.result.actingPrincipal, 'user:' + info.uidA);
  });
  if (key === 'lookup') await step(key, async () => {
    await page.context().setOffline(false);
    await page.route(path(read), route => route.abort(), { times: 1 });
    await Promise.all([page.waitForEvent('requestfailed', req => req.url().endsWith(read)), lookup.click()]);
    await lookup.waitFor();
    assert.equal(writes().length, 1);
  });
  const id = actual.result.messageId;
  await step('outcome', async () => {
    const since = calls.length;
    await lookup.click();
    const { result } = await receipt(calls, read, since, true);
    const queries = calls.slice(offset).filter(c => c.method === read);
    assert.ok(queries.length >= (key === 'lookup' ? 2 : 1));
    sameOperation(writes()[0].params, queries.map(c => c.params), result);
    assert.equal(result.messageId, id);
    await bubble(reader.page, id).waitFor();
    assert.equal((await bubble(reader.page, id).innerText()).trim(), text);
    await lookup.waitFor({ state: 'hidden' });
  });
  if (key === 'receipt') await step(key, async () => {
    assert.equal(actual.result.deliveries.length, 1);
    const [delivery] = actual.result.deliveries;
    assert.ok(delivery.accepted && delivery.target === 'user:' + info.uidB && delivery.messageId === id);
    const row = messages(page).and(page.locator('[data-message-id="' + id + '"]'));
    await row.waitFor();
    assert.doesNotMatch(await row.innerText(), /已读|任务完成/);
  });
  await step('recovery', async () => {
    await reader.page.reload({ waitUntil: 'domcontentloaded' });
    await open(reader, info.nameA);
    await bubble(reader.page, id).waitFor();
    assert.equal(await messages(reader.page).filter({ hasText: text }).count(), 1);
    await waitFor(async () => (await control('history'))?.direct.includes(id), 'committed original');
    assert.deepEqual((await control('history')).direct, [initial.result.messageId, id].sort());
    assert.equal(writes().length, 1);
  });
});
