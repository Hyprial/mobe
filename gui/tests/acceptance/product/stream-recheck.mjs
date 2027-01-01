import assert from 'node:assert/strict';
import { recentConversation } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, group, submit, token } from './support/chat.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { ask, entries, turnsFor } from './support/replies.mjs';
import { attempts as writes, inspect } from './support/recheck.mjs';
import { proveRecheck, proveTask } from './delivery-proof.mjs';

export async function recheckTwice(view, original, afterRead) {
  const detail = await inspect(view, original.document, original.id, original.text, original);
  await readTwice(original, detail.recheck, afterRead);
  return detail.panel;
}

export async function readTwice(original, read, afterRead) {
  for (let n = 0; n < 2; n++) {
    const { answer, verify } = await read();
    proveRecheck(original, answer);
    await afterRead(answer.result.entries);
    verify();
  }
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
