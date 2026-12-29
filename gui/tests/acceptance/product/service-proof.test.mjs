import assert from 'node:assert/strict';
import { test } from 'vitest';
import { adviceVisible, onlyDelivery, sameConversation } from './service-proof.mjs';

const original = { id: 'question1', sender: 'user:viewer', peer: 'provider2', legacy: 'dm1' };
const actual = { message_id: 'question1', sender: 'user:viewer', recipient: 'provider2', conversation_id: 'dm1' };
const advice = { text: '原服务不可用，请核对账号。', visible: true, notice: true, inContent: false };
const selection = { id: 'recent1', visible: true };

test('the intended provider alone stores the original question', () => {
  assert.equal(onlyDelivery([[], [], [actual]], original), true);
});

for (const [name, update] of Object.entries({
  sender: { sender: 'other' }, recipient: { recipient: 'provider1' },
  conversation: { conversation_id: 'dm2' }, message: { message_id: 'next' },
})) {
  test('reject a different ' + name + ' on the desired host', () => {
    assert.equal(onlyDelivery([[], [], [{ ...actual, ...update }]], original), false);
  });
}

for (const [name, rows] of Object.entries({
  missing: [[], [], []], duplicate: [[], [], [actual, actual]], namesake: [[actual], [], [actual]],
  local: [[], [actual], [actual]], wrong: [[actual], [], []], absent: [[], [actual]],
})) {
  test('reject incomplete delivery or extra copy: ' + name, () => {
    assert.equal(onlyDelivery(rows, original), false);
  });
}

test('accept account guidance in a visible notice only', () => {
  assert.equal(adviceVisible([advice]), true);
  assert.equal(adviceVisible([{ ...advice, text: '请确认当前登录的账号' }]), true);
  assert.equal(adviceVisible([]), false);
});

for (const [name, update] of Object.entries({
  message: { inContent: true, text: '请核对测试服务所属账号' },
  draft: { notice: false, text: '请核对测试服务所属账号' }, hidden: { visible: false },
  unrelated: { text: '核对了服务状态' }, account: { text: '当前账号在线' },
})) {
  test('do not accept a match from ' + name, () => {
    assert.equal(adviceVisible([{ ...advice, ...update }]), false);
  });
}

test('after the provider disconnects only the original conversation may be selected', () => {
  assert.equal(sameConversation([selection], 'recent1'), true);
  for (const rows of [[], [selection, selection], [{ ...selection, visible: false }], [{ ...selection, id: 'recent2' }]]) {
    assert.equal(sameConversation(rows, 'recent1'), false);
  }
});
