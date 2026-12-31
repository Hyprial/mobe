import assert from 'node:assert/strict';
import { recentConversation } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, button, group, messages, submit, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { ask, entries, turnsFor } from './support/replies.mjs';
import { Unavailable } from './support/runtime.mjs';
import { proveRechecks, proveTask } from './delivery-proof.mjs';

const writes = view => view.calls.filter(c => ['message.send', 'conversations.post'].includes(c.method));

export async function recheckTwice(view, original, afterRead) {
  const { page, calls } = view;
  const before = writes(view).length;
  const row = messages(page).and(page.locator('[data-message-id=' + JSON.stringify(original.id) + ']'));
  await button(row, '消息操作').click();
  const details = page.getByRole('dialog', { name: '消息详情' });
  await details.waitFor();
  const check = button(details, '重新核实');
  if (!await check.isVisible()) throw new Unavailable('Installed client has no history recheck');
  const answers = [];
  for (let n = 0; n < 2; n++) {
    const since = calls.length;
    await check.click();
    const reads = () => calls.slice(since).filter(c => c.method === 'conversations.history' &&
      c.params.conversationId === original.document && c.params.mode === 'tail');
    await waitFor(() => reads().some(c => c.answer), 'fresh original history');
    await details.getByRole('status').filter({ hasText: '已写入原对话' }).waitFor();
    assert.equal(reads().length, 1);
    const answer = reads()[0].answer;
    answers.push(answer);
    assert.equal(await row.count(), 1);
    assert.equal(writes(view).length, before);
    await afterRead(answer.result.entries);
  }
  proveRechecks(original, answers);
  return details;
}

export const restoredGroup = () => fixture('questions', async ({ views: [owner, member], info, control }) => {
  await group(owner, info);
  await group(member, info);
  const { page, calls } = member;
  const before = writes(owner).length;
  let reply;
  await page.context().setOffline(true);
  try {
    await page.waitForFunction(() => !navigator.onLine);
    reply = await ask(owner, { ...info, sender: info.uidA }, '按顺序编号，只回答编号和名称：红茶、咖啡',
      '1. 红茶\n2. 咖啡', [], control);
    assert.equal(writes(owner).length, before + 1);
    assert.equal(await bubble(page, reply).count(), 0);
  } finally {
    await page.context().setOffline(false);
  }
  await page.waitForFunction(() => navigator.onLine);
  const post = writes(owner)[before];
  const id = post.answer.result.messageId;
  const document = info.group;
  const task = { id, agent: info.agent, reply };
  const turns = () => turnsFor(control, document, id);
  await bubble(page, reply).waitFor({ timeout: 45_000 });
  await bubble(page, id).waitFor();
  const source = entries(calls, document).find(entry => entry.messageId === id);
  assert.equal(source.message, post.params.message);
  assert.deepEqual(source.mentions, [info.agent]);
  assert.equal((await turns()).length, 1);
  const next = token();
  const { result } = await submit(owner, next, 'conversations.post');
  const live = bubble(page, result.messageId);
  await live.waitFor({ timeout: 45_000 });
  assert.equal((await live.innerText()).trim(), next);
  const baseline = await control('requests');
  const panel = await recheckTwice(member, {
    id, document, conversation: document, from: 'user:' + info.uidA, text: source.message,
  }, async rows => {
    proveTask(task, await turns(), rows);
    assert.equal(await control('requests'), baseline);
  });
  assert.equal(writes(owner).length, before + 2);
  assert.equal(writes(member).length, 0);
  assert.ok(await panel.isVisible());
  await control('remove');
  await waitFor(() => control('member-denied'), 'revoked group history', 45_000);
  await recentConversation(page, document).first().waitFor({ state: 'detached', timeout: 45_000 });
  await panel.waitFor({ state: 'detached' });
  assert.equal(await bubble(page, id).count(), 0);
  assert.equal(writes(member).length, 0);
  assert.equal((await turns()).length, 1);
});
