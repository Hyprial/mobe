import assert from 'node:assert/strict';
import { chatPage, recentConversation } from '../../support/browser.mjs';
import { button, input } from './chat.mjs';
import { Unavailable } from './runtime.mjs';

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

export function verifyDenial({ opened, refused, editable, sendable }) {
  assert.ok(opened && refused);
  assert.equal(editable, false);
  assert.equal(sendable, false);
}

export function verifySnapshot(before, receipts) {
  const ids = [...receipts.direct, ...receipts.group];
  if (!receipts.directId || !receipts.groupId || receipts.direct.length !== 2 ||
      receipts.group.length !== 2 || !ids.every(Boolean)) throw new Unavailable();
  assert.notEqual(receipts.directId, receipts.groupId);
  assert.ok(before);
  assert.equal(new Set(ids).size, 4);
  for (const [key, other] of [['direct', 'group'], ['group', 'direct']]) {
    assert.equal(before[key + 'Id'], receipts[key + 'Id']);
    assert.ok(Array.isArray(before[key]));
    for (const id of receipts[key]) assert.equal(before[key].filter(value => value === id).length, 1);
    assert.ok(!receipts[other].some(id => before[key].includes(id)));
  }
}

export async function checkRevocation({ probe, combine }, receipts, operations) {
  const completed = await probe('recovery', () => exerciseRevocation(probe, receipts, operations));
  if (completed) combine('recovery', 'history-before', 'denial', 'zero-writes', 'history-kept');
}

async function exerciseRevocation(probe, receipts, { prepare, control, writes, check, checkRoster }) {
  await prepare();
  let before;
  const baseline = await probe('history-before', async () => {
    before = await control('history');
    verifySnapshot(before, receipts);
  });
  const count = writes();
  assert.equal(await control('revoke'), true);
  let denial;
  await probe('denial', async () => {
    denial = await check(receipts.directId ?? before?.directId);
    await checkRoster();
    verifyDenial(denial);
  });
  if (baseline) await probe('history-kept', async () => assert.deepEqual(await control('history'), before));
  await probe('zero-writes', () => {
    assert.equal(writes() - count, 0);
    if (!denial?.opened) throw new Unavailable();
  });
}

export async function attempt(page, contact, directId) {
  const member = await contact.isVisible() && await contact.isEnabled();
  if (!member && !directId) throw new Unavailable();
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
