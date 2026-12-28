import assert from 'node:assert/strict';
import { chatPage, recentConversation } from '../../support/browser.mjs';
import { button, input } from './chat.mjs';

export function verifyRoster(info, members, { rows, hints, actions }) {
  const named = name => members.filter(m => m.user.replace(/^user:/, '') === name);
  const self = named(info.nameA);
  assert.equal(self.length, 1);
  assert.equal(self[0].uidRef, info.uidA);
  assert.ok(!members.some(m => m.uidRef === info.uidB));
  const matching = named(info.nameB);
  assert.ok(matching.length <= 1 && !matching[0]?.uidRef);
  assert.equal(rows, matching.length);
  assert.equal(hints, rows);
  assert.equal(actions, 0);
}

export function verifyDenial({ opened, refused, editable, sendable, writes }, before, after) {
  assert.ok(opened && refused);
  assert.equal(editable, false);
  assert.equal(sendable, false);
  assert.equal(writes, 0);
  assert.ok(before.directId);
  assert.equal(after.directId, before.directId);
  for (const key of ['group', 'direct']) {
    assert.ok(Array.isArray(before[key]));
    assert.deepEqual(after[key], before[key]);
  }
}

export async function attempt(page, contact, directId) {
  const member = await contact.isVisible() && await contact.isEnabled();
  const old = member ? contact : recentConversation(page, directId).first();
  const opened = await old.isVisible() && await old.isEnabled();
  if (opened) await old.click();
  const text = member ? '当前无法给这位成员发私信。' : '这位联系人已不在目录中，只能查看。';
  const reason = chatPage(page).getByText(text, { exact: true });
  const box = input(page);
  const send = button(chatPage(page), '发送');
  if (opened) {
    try {
      await reason.or(box).first().waitFor();
    } catch (error) {
      if (error.name !== 'TimeoutError') throw error;
    }
  }
  return {
    opened, refused: await reason.isVisible() && (member || !await box.isVisible()),
    editable: await box.isVisible() && await box.isEditable(),
    sendable: await send.isVisible() && await send.isEnabled(),
  };
}
