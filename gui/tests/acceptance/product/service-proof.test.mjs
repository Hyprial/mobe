import assert from 'node:assert/strict';
import { test } from 'vitest';
import { DatabaseSync } from 'node:sqlite';
import { adviceVisible, onlyDelivery, sameConversation, deliveries, grantPair } from './service-proof.mjs';

const original = { text: 'test-question', id: 'question1', sender: 'user:viewer', peer: 'provider2', legacy: 'dm1' };
const actual = { message: original.text, message_id: 'question1', sender: 'user:viewer', recipient: 'provider2', conversation_id: 'dm1' };
for (const [name, text] of Object.entries({ absent: undefined, empty: '', changed: 'different', wrongType: 1 })) {
  test('the recipient must store the exact question: ' + name, () => {
    assert.equal(onlyDelivery([[], [], [{ ...actual, message: text }]], original), false);
  });
}

for (const host of [0, 1, 2]) {
  test('the receiver query includes same-body duplicates under other message IDs on host ' + host, () => {
    const db = new DatabaseSync(':memory:');
    try {
      db.exec('CREATE TABLE inbox(message_id TEXT, sender TEXT, recipient TEXT, conversation_id TEXT, payload BLOB)');
      const insert = (id, message) => db.prepare('INSERT INTO inbox VALUES (?, ?, ?, ?, ?)').run(
        id, actual.sender, actual.recipient, actual.conversation_id, Buffer.from(JSON.stringify({ message })));
      const read = () => deliveries(db, original.id, original.text);
      insert('unrelated', 'other');
      assert.equal(read().length, 0);
      if (host === 2) {
        insert(original.id, original.text);
        assert.ok(onlyDelivery([[], [], read()], original));
      }
      insert('copy', original.text);
      const all = [[], [], [actual]];
      all[host] = read();
      assert.equal(all[host].length, host === 2 ? 2 : 1);
      assert.equal(onlyDelivery(all, original), false);
    } finally {
      db.close();
    }
  });
}

const team = { service: { name: 'team-grant' }, grantId: 'shared' };
const direct = { service: { name: 'direct-grant' }, grantId: 'other' };
const issued = [team.grantId, direct.grantId];
const blocked = { action: 'BLOCKED', outcome: 'BLOCKED', recovery: 'BLOCKED' };

test('grant identity follows the issued grants independent of row order', () => {
  const facts = { ...blocked };
  assert.deepEqual(grantPair([direct, team], issued, facts), { shared: team, retained: [direct] });
  assert.deepEqual(facts, blocked);
});

for (const [name, entries] of Object.entries({
  absent: [], missing: [team], extra: [team, direct, direct],
  names: [team, { ...direct, service: team.service }],
  repeated: [team, { ...direct, grantId: team.grantId }],
  empty: [team, { ...direct, grantId: '' }],
  swapped: [{ ...team, grantId: direct.grantId }, { ...direct, grantId: team.grantId }],
})) {
  test('invalid pre-revocation grants fail only the action: ' + name, () => {
    const facts = { ...blocked };
    assert.equal(grantPair(entries, issued, facts), null);
    assert.deepEqual(facts, { ...blocked, action: 'FAIL' });
  });
}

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
