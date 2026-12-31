import assert from 'node:assert/strict';
import { waitFor } from '../../support/home.mjs';
import { bubble, ids, submit } from './chat.mjs';

export const entries = (calls, id) => calls.filter(c => c.method === 'conversations.history' &&
  c.answer?.ok && c.params.conversationId === id).flatMap(c => c.answer.result.entries);

export function verifyReply(row, agent, sent, previous, expected) {
  assert.ok(row.messageId && row.messageId !== sent && !previous.includes(row.messageId));
  assert.equal(row.from, agent);
  assert.equal(row.replyTo?.messageId, sent);
  assert.equal(row.message.trim(), expected);
}

export function verifyQuestion(turns, sent, text) {
  assert.ok(turns.some(turn => turn.id === sent && (text !== '倒序' || turn.reverse)));
}

export function verifyPlainText(sent, turns, rows) {
  assert.ok(sent && !turns.some(turn => turn.id === sent));
  assert.ok(!rows.some(row => row.replyTo?.messageId === sent));
}

export async function reselectAndCheck({ probe }, check, reselect) {
  await check();
  await probe('recovery', reselect);
  await check();
}

export const turnsFor = (control, group, sent) => control('turns:' + JSON.stringify([group, sent]));

export async function ask(view, info, text, expected, previous = [], control) {
  const { page, calls } = view;
  const before = [...previous, ...await ids(page)];
  const since = calls.length;
  const { params, result } = await submit(view, text, 'conversations.post', async box => {
    await box.pressSequentially('@');
    await page.getByRole('option', { name: '提及 Code，Agent', exact: true }).click();
    await box.pressSequentially(text);
  });
  assert.equal(params.conversationId, info.group);
  assert.deepEqual(params.mentions, [info.agent]);
  assert.equal(result.actingPrincipal, 'user:' + info.sender);
  let reply;
  await waitFor(() => {
    reply = entries(calls.slice(since), info.group).find(row =>
      row.from === info.agent && row.replyTo?.messageId === result.messageId);
    return reply;
  }, 'linked answer', 60_000);
  verifyReply(reply, info.agent, result.messageId, before, expected);
  if (control) verifyQuestion(await turnsFor(control, info.group, result.messageId), result.messageId, text);
  const visible = bubble(page, reply.messageId);
  await visible.waitFor();
  assert.equal((await visible.innerText()).trim(), expected);
  return reply.messageId;
}
