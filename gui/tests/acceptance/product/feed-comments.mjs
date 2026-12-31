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
  const result = await call('conversations.history', {
    conversationId: posts[0].conversationId, mode: 'tail',
  });
  assert.ok(Array.isArray(result?.entries));
  return result.entries;
}

export function uniqueMessage(rows, id) {
  assert.ok(id);
  const matches = rows.filter(row => row?.messageId === id);
  assert.equal(matches.length, 1);
  return matches[0];
}

export async function posted(session, text, replyTo) {
  const entries = await history(session);
  const rows = entries.filter(row => row?.message === text);
  assert.equal(rows.length, 1);
  const message = uniqueMessage(entries, rows[0].messageId);
  assert.equal(message.replyTo?.messageId, replyTo);
  return message.messageId;
}

export async function commentScope(target, note, visit) {
  const { owner, member, conversationId, blockId, org } = target;
  if (!owner || !member || owner === member || !conversationId || !blockId || !org || !note) return null;
  let origin;
  let failed = false;
  for (const [who, enter] of [[owner, true], [member, false], [owner, false]]) {
    let read;
    try {
      read = await visit(who, enter);
    } catch (error) {
      if (failed) return false;
      throw error;
    }
    if (!read || read.who !== who || !read.origin || (origin && read.origin !== origin) ||
        read.org !== org || read.conversationId !== conversationId || read.blockId !== blockId) return failed ? false : null;
    origin ??= read.origin;
    if (read.value !== (who === owner ? note : '') || read.leaked !== false || read.writes !== 0) failed = true;
  }
  return !failed;
}

export async function submit(card, text) {
  assert.equal(await input(card).inputValue(), text);
  await send(card).click();
  await card.locator('.feed-reply__text').filter({ hasText: text }).waitFor();
  await waitFor(async () => await input(card).inputValue() === '', 'accepted draft cleared', 6000);
}
