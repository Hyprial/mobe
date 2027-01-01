import assert from 'node:assert/strict';
import { test } from 'vitest';
import { DatabaseSync } from 'node:sqlite';
import { chatSnapshot } from './dialogue-evidence.mjs';
import { adviceVisible, lostService, serviceSample, probeText, targetRefresh, sendingUnavailable, onlyDelivery, sameConversation, deliveries, grantPair } from './service-proof.mjs';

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
  mounted: true, messages: [bubble],
  refreshed: true, selected: true, guidance: true, disabled: true, sameDocument: true, attempts: 1,
  conversations: [{ conversationId: 'recent1', peer: original.peer, legacyConversationId: original.legacy }],
  deliveries: [[], [], [actual]],
};

test('leaving the organisation preserves the original disabled conversation with one delivery', () => {
  assert.equal(lostService(lost, 'recent1', original), true);
});

for (const [reason, fields] of Object.entries({
  'missing chat': { mounted: false },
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

const readable = {
  mounted: true, sameDocument: true, selected: [selection], messages: [bubble], notices: [advice],
  editable: [], enabled: [],
};
const editable = { ...readable, editable: [true], enabled: [false], draft: '' };
const writable = { ...editable, enabled: [true] };

function recovery(frames, change = {}) {
  const targets = refresh();
  targets.begin()(read([available, departed]));
  const seen = [];
  const inspect = async () => {
    seen.push('history');
    return { conversations: lost.conversations, deliveries: lost.deliveries };
  };
  const check = () => serviceSample({
    targets, expected: original, original: selection.id,
    snapshot: async () => {
      seen.push('frame');
      return frames.shift();
    },
    fill: async text => {
      assert.equal(text, probeText);
      seen.push('probe');
      await change.probe?.(targets);
    },
    inspect: change.inspect ?? inspect,
    attempts: change.attempts ?? (() => 1),
  });
  return { check, seen, targets };
}

for (const [reason, fields] of Object.entries({
  'unmounted chat': { mounted: false },
  'changed document': { sameDocument: false },
  'another thread': { selected: [{ ...selection, id: 'new' }] },
  'guidance removed': { notices: [] },
  'original message removed': { messages: [] },
  'send available': { enabled: [true] },
  'lost probe': { editable: [true], enabled: [false], draft: '' },
})) test('a disabled composer must share the original message frame: ' + reason, async () => {
  const probe = recovery([writable, { ...readable, ...fields }]);
  assert.equal(await probe.check(), false);
  assert.deepEqual(probe.seen, ['frame', 'probe', 'history', 'frame']);
});

for (const frame of [readable, { ...readable, editable: [false] }, { ...editable, draft: probeText }]) {
  test('accept a stable read-only service conversation with ' + JSON.stringify(frame.editable), async () => {
    const probe = recovery([frame, frame]);
    assert.equal(await probe.check(), true);
    assert.deepEqual(probe.seen, ['frame', 'history', 'frame']);
  });
}

test('an enabled composer becoming read-only requires a fresh complete sample', async () => {
  const probe = recovery([writable, readable, readable, readable]);
  assert.equal(await probe.check(), false);
  assert.equal(await probe.check(), true);
});

const fillTimeout = () => Object.assign(new Error('waiting to fill a draft'), { name: 'TimeoutError' });
for (const replacement of ['read-only', 'another refresh', 'pending']) {
  test('retry a timed-out draft probe only after ' + replacement, async () => {
    let finish;
    const probe = recovery([editable, replacement === 'read-only' ? readable : writable, readable, readable], {
      probe: async targets => {
        if (replacement !== 'read-only') finish = targets.begin();
        if (replacement === 'another refresh') finish(read([available]));
        throw fillTimeout();
      },
    });
    assert.equal(await probe.check(), false);
    if (replacement === 'pending') {
      assert.equal(await probe.check(), false);
      finish(read([available]));
    }
    assert.equal(await probe.check(), true);
    assert.deepEqual(probe.seen, ['frame', 'probe', 'history', 'frame', 'frame', 'history', 'frame']);
  });
}

test('a probe timeout on a still editable service cannot be ignored', async () => {
  const probe = recovery([editable, editable], { probe: async () => { throw fillTimeout(); } });
  await assert.rejects(probe.check(), /waiting to fill/u);
});

test('an unrelated error is not a transient probe timeout', async () => {
  const probe = recovery([editable, readable], { probe: async () => { throw new Error('bad probe'); } });
  await assert.rejects(probe.check(), /bad probe/u);
});

for (const unsafe of ['send', 'history', 'delivery']) {
  test('refresh replacement cannot discard a failed ' + unsafe + ' check', async () => {
    const probe = recovery([editable, editable], {
      probe: async targets => {
        targets.begin()(read([available]));
        throw fillTimeout();
      },
      attempts: () => unsafe === 'send' ? 2 : 1,
      inspect: async () => {
        assert.notEqual(unsafe, 'history');
        return { conversations: lost.conversations, deliveries: unsafe === 'delivery' ? [[], [], []] : lost.deliveries };
      },
    });
    await assert.rejects(probe.check(), { name: 'AssertionError' });
  });
}

function renderChat(content, beforeRead = () => {}) {
  const root = document.createElement('div');
  root.innerHTML = '<nav aria-label="最近对话"><div data-conversation-id="recent1">' +
    '<button aria-current="true">原会话</button></div></nav>' + content;
  document.body.append(root);
  const bubble = root.querySelector('.chat-message__bubble');
  const hit = Object.getOwnPropertyDescriptor(document, 'elementFromPoint');
  try {
    for (const item of root.querySelectorAll('*')) {
      item.checkVisibility = () => !item.hidden;
      item.getBoundingClientRect = () => ({ left: 1, top: 1, right: 201, bottom: 41, width: 200, height: 40 });
      item.getClientRects = () => item.hidden ? [] : [item.getBoundingClientRect()];
      Object.defineProperty(item, 'innerText', { value: item.textContent });
    }
    Object.defineProperty(document, 'elementFromPoint', { value: () => bubble, configurable: true });
    beforeRead(root);
    return chatSnapshot({ owner: document });
  } finally {
    root.remove();
    if (hit) Object.defineProperty(document, 'elementFromPoint', hit);
    else delete document.elementFromPoint;
  }
}

const conversation = '<section data-page="chat"><div class="chat-stream"><li data-message-id="question1">' +
  '<div class="chat-message__bubble">test-question</div></li></div>' +
  '<div role="alert">原服务不可用，请核对账号和组织。</div>';
const composer = '<textarea aria-label="发消息"></textarea><button aria-label="发送">发送</button>';
test('one frame distinguishes a mounted read-only chat from missing controls after unmount', () => {
  const reading = renderChat(conversation + '</section>');
  assert.equal(reading.mounted, true);
  assert.deepEqual(reading.selected, [selection]);
  assert.deepEqual(reading.messages, [bubble]);
  assert.deepEqual(reading.notices, [advice]);
  assert.deepEqual(reading.editable, []);
  assert.deepEqual(reading.enabled, []);
  assert.equal(renderChat('').mounted, false);
  assert.equal(renderChat(conversation.replace('<section', '<section hidden') + '</section>').mounted, false);
  assert.equal(renderChat(conversation + '</section>' + conversation + '</section>').mounted, false);
});

test('never combine an original message from a writable frame with a later empty frame', async () => {
  const former = renderChat(conversation + composer + '</section>');
  assert.deepEqual(former.editable, [true]);
  assert.deepEqual(former.enabled, [true]);
  assert.equal(await recovery([former, renderChat('')]).check(), false);
  const stable = renderChat(conversation + '</section>');
  assert.equal(await recovery([stable, stable]).check(), true);
});

test('a newly present send control is read with the current message, even after an earlier selection', () => {
  const result = renderChat(conversation + '</section>', root => {
    const send = document.createElement('button');
    send.setAttribute('aria-label', '发送');
    send.getClientRects = () => [{}];
    send.checkVisibility = () => true;
    root.querySelector('section').append(send);
  });
  assert.deepEqual(result.enabled, [true]);
});

const voice = '<button aria-label="语音模式" class="chat-composer-float__send"></button>';
for (const [kind, controls, states, safe] of [
  ['voice only', voice, [], true],
  ['disabled text send with voice', voice + '<button aria-label="发送" disabled></button>', [false], true],
  ['text send with voice', voice + '<button aria-label="发送"></button>', [true], false],
  ['sending in progress', '<button aria-label="发送中"></button>', [true], false],
  ['unnamed send affordance', '<button class="chat-composer-float__send"></button>', [true], false],
  ['continuation action', '<button aria-label="继续发送" class="chat-composer-float__send"></button>', [true], false],
  ['text send with name from label', '<span id="send">发送</span><button aria-labelledby="send"></button>', [true], false],
]) test('a read-only message field distinguishes voice mode and text actions: ' + kind, () => {
  const result = renderChat(conversation + '<textarea aria-label="发消息" readonly></textarea>' +
    controls + '</section>');
  assert.equal(result.mounted, true);
  assert.deepEqual(result.editable, [false]);
  assert.deepEqual(result.enabled, states);
  assert.equal(sendingUnavailable(result.editable, result.enabled, result.draft), safe);
});

test('voice mode alone cannot certify an editable composer as disabled', () => {
  const result = renderChat(conversation + '<textarea aria-label="发消息"></textarea>' + voice + '</section>');
  assert.deepEqual(result.enabled, []);
  assert.equal(sendingUnavailable(result.editable, result.enabled, probeText), false);
});
