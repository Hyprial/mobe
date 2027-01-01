import assert from 'node:assert/strict';
import { test } from 'vitest';
import { DatabaseSync } from 'node:sqlite';
import { adviceVisible, lostService, targetRefresh, sendingUnavailable, onlyDelivery, sameConversation, deliveries, grantPair } from './service-proof.mjs';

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

const advice = { text: '原服务不可用，请核对账号和组织。', visible: true, notice: true, inContent: false };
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

test('require the original service, account and organisation together in one notice', () => {
  assert.equal(adviceVisible([advice]), true);
  assert.equal(adviceVisible([{ ...advice, text: '原服务不可用，请核对账号和组织' }]), true);
  assert.equal(adviceVisible([{ ...advice, text: '原服务不可用，请核对账号。' },
    { ...advice, text: '核对组织' }]), false);
  assert.equal(adviceVisible([]), false);
});

for (const [name, update] of Object.entries({
  message: { inContent: true },
  draft: { notice: false }, hidden: { visible: false },
  generic: { text: '请确认当前登录的账号' }, wrong: { text: '组织服务不可用，请核对账号和组织。' },
  loginOnly: { text: '原服务不可用，请核对账号。' }, negative: { text: '无需确认账号和组织。' },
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

const bubble = { id: original.id, text: original.text, visible: true };
const lost = {
  messages: [bubble],
  refreshed: true, selected: true, guidance: true, disabled: true, sameDocument: true, attempts: 1,
  conversations: [{ conversationId: 'recent1', peer: original.peer, legacyConversationId: original.legacy }],
  deliveries: [[], [], [actual]],
};

test('leaving the organisation preserves the original disabled conversation with one delivery', () => {
  assert.equal(lostService(lost, 'recent1', original), true);
});

for (const [reason, fields] of Object.entries({
  'absent message': { messages: [] },
  'absent history view': { messages: undefined },
  'same text under another id': { messages: [{ ...bubble, id: 'wrong' }] },
  'other text': { messages: [{ ...bubble, text: original.text.slice(1) }] },
  'not visible': { messages: [{ ...bubble, visible: false }] },
  'twice under the same id': { messages: [bubble, { ...bubble, text: 'another' }] },
  'same body on two rows': { messages: [bubble, { ...bubble, id: 'wrong' }] },
  stale: { refreshed: false }, lost: { selected: false }, hidden: { guidance: false }, enabled: { disabled: false },
  reload: { sameDocument: false }, resend: { attempts: 2 }, missing: { conversations: [] },
  duplicate: { conversations: [...lost.conversations, ...lost.conversations] },
  replaced: { conversations: [{ ...lost.conversations[0], peer: 'provider1' }] },
  moved: { conversations: [{ ...lost.conversations[0], conversationId: 'new' }] },
  changed: { conversations: [{ ...lost.conversations[0], legacyConversationId: 'other' }] },
  rerouted: { deliveries: [[actual], [], [actual]] },
})) {
  test('reject a reopened or reconnected conversation: ' + reason, () => {
    assert.equal(lostService({ ...lost, ...fields }, 'recent1', original), false);
  });
}

test('the service can be read-only without a composer or with a disabled send button', () => {
  assert.equal(sendingUnavailable([], []), true);
  assert.equal(sendingUnavailable([false], []), true);
  assert.equal(sendingUnavailable([false], [false]), true);
  assert.equal(sendingUnavailable([true], [false], '只检查发送状态，不发送'), true);
  for (const [inputs, buttons] of [[[true], []], [[], [true]], [[false], [true]],
    [[true], [true]], [[true, false], [false]], [[false], [false, true]]]) {
    assert.equal(sendingUnavailable(inputs, buttons), false);
  }
});

const available = { targetUri: 'service1', agentId: 'a', orgs: ['team'], deliverable: true };
const departed = { targetUri: 'service2', agentId: 'b', orgs: ['team'], deliverable: false };
const refresh = () => targetRefresh({ id: 'a', uri: 'service1' }, { id: 'b', uri: 'service2' }, 'team');
const read = targets => ({ ok: true, result: { targets } });

test('a new browser read must confirm the retained namesake after each transition', () => {
  const current = refresh();
  assert.equal(current.ready(), false);
  const reopen = current.begin();
  assert.equal(current.ready(), false);
  reopen(read([available, departed]));
  assert.equal(current.ready(), true);
  current.reset();
  assert.equal(current.ready(), false);
  current.begin()(read([available]));
  assert.equal(current.ready(), true);
});

test('a delayed pre-reconnect or superseded receipt cannot prove the current provider binding', () => {
  const current = refresh();
  const old = current.begin();
  current.reset();
  const delayed = current.begin();
  const fresh = current.begin();
  old(read([available]));
  delayed(read([available]));
  assert.equal(current.ready(), false);
  fresh(read([available, { ...departed, deliverable: true }]));
  assert.equal(current.ready(), false);
});

for (const [key, data] of Object.entries({
  empty: read([]), unavailable: null, malformed: { ok: true }, failed: { ...read([available]), ok: false },
  stale: read([available, { ...departed, deliverable: true }]), missing: read([departed]),
  duplicate: read([available, available]), renamed: read([{ ...available, agentId: 'b' }]),
  denied: read([{ ...available, deliverable: false }]), moved: read([{ ...available, orgs: ['elsewhere'] }]),
  substituted: read([available, { ...departed, agentId: 'z' }]),
})) {
  test('do not trust an unverified provider refresh: ' + key, () => {
    const current = refresh();
    current.begin()(read([available]));
    current.begin()(data);
    assert.equal(current.ready(), false);
  });
}

test('clearing the editable draft is not evidence that the unavailable provider disabled sending', () => {
  for (const draft of [undefined, '', '只检查发送状态', ' ', 'unrelated']) {
    assert.equal(sendingUnavailable([true], [false], draft), false);
  }
  assert.equal(sendingUnavailable([true], [true], '只检查发送状态，不发送'), false);
});

for (const state of ['ready', 'pending', 'reset', 'failed']) {
  test('never keep the previous screen across a provider refresh that is ' + state, async () => {
    const targets = refresh();
    const good = read([available, departed]);
    let samples = 0;
    assert.equal(await targets.confirm(() => { samples++; return true; }), false);
    targets.begin()(good);
    let resolve;
    const first = targets.confirm(async () => {
      samples++;
      await Promise.resolve();
      resolve = targets.begin();
      if (state === 'ready') resolve(good);
      if (state === 'failed') resolve(null);
      if (state === 'reset') targets.reset();
      return true;
    });
    assert.equal(await first, false);
    assert.equal(samples, 1);
    if (state !== 'ready') {
      assert.equal(await targets.confirm(() => { samples++; return true; }), false);
      assert.equal(samples, 1);
      if (state === 'pending') resolve(good);
      else targets.begin()(good);
    }
    assert.equal(await targets.confirm(() => false), false);
    assert.equal(await targets.confirm(() => { samples++; return true; }), true);
    assert.equal(samples, 2);
  });
}

test('a confirmed write during a stale sample still fails', async () => {
  const targets = refresh();
  targets.begin()(read([available]));
  await assert.rejects(() => targets.confirm(async () => {
    targets.begin()(read([available]));
    assert.fail('unexpected send');
  }), /unexpected send/u);
});
