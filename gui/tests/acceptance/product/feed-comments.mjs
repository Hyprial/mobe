/**
 * Exercise the composer in its own post. The durable conversation is an
 * independent oracle for the target, body and number of accepted messages.
 */
import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';

export const input = card => card.getByLabel('续写这段对话', { exact: true });
export const send = card => card.getByRole('button', { name: '续写', exact: true });
const toggle = card => card.getByRole('button', { name: /^评论/ });

export async function open(card) {
  await toggle(card).click();
  await input(card).waitFor();
}

export async function close(card) {
  await toggle(card).click();
  await input(card).waitFor({ state: 'hidden' });
}

export async function history({ call, posts }) {
  const { entries } = await call('conversations.history', {
    conversationId: posts[0].conversationId, mode: 'tail',
  });
  return entries;
}

export async function posted(session, text, replyTo) {
  const rows = (await history(session)).filter(row => row.message === text);
  assert.equal(rows.length, 1);
  assert.equal(rows[0].replyTo.messageId, replyTo);
  return rows[0].messageId;
}

export async function submit(card, text) {
  assert.equal(await input(card).inputValue(), text);
  await send(card).click();
  await card.locator('.feed-reply__text').filter({ hasText: text }).waitFor();
  await waitFor(async () => await input(card).inputValue() === '', 'accepted draft cleared', 6000);
}
