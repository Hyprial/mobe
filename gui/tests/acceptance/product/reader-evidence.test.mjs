import assert from 'node:assert/strict';
import { test } from 'vitest';
import { sameSource, applyReaderEvidence, flashCount, readInterval, selectedGroup } from './reader-evidence.mjs';

const animation = { frames: ['0', '0.45', '0.45', '0'], repeats: 2, active: true, duration: 600,
  target: true, finished: true, offsets: [0, .4, .6, 1] };

test('only repeated translucent flashes from and back to transparent count', () => {
  assert.equal(flashCount([animation]), 2);
  assert.equal(flashCount([{ ...animation, repeats: 1 }]), 1);
  assert.equal(flashCount([{ ...animation, offsets: [0, .5, 1], frames: ['rgba(0, 0, 0, 0)', 'rgba(0, 0, 0, 0.4)', 'rgba(0, 0, 0, 0)'] }]), 2);
});

for (const [name, update] of Object.entries({
  static: { frames: ['0.5', '0.5'] }, fade: { frames: ['0.4', '0'] },
  opaque: { frames: ['0', '1', '0'] }, invisible: { frames: ['0', '0', '0'] },
  unrelated: { frames: ['', '0.5', ''] }, stopped: { active: false }, instant: { duration: 0 },
})) {
  test('invalid highlight does not count as two pulses: ' + name, () => {
    assert.equal(flashCount([{ ...animation, offsets: [0, .5, 1], ...update }]), 0);
  });
}

const first = { conversationId: 'g1', blockId: 'post1' };
const annotation = { ...animation, offsets: [0, .25, .5, .75, 1], frames: ['0', '.35', '0', '.35', '0'] };

test('two full pulses per iteration must not repeat twice', () => {
  assert.equal(flashCount([annotation]), 4);
});

test('one cycle may contain both pauses and both pulses', () => {
  assert.equal(flashCount([{ ...annotation, repeats: 1 }]), 2);
});

test('parallel single pulses cannot be counted as two', () => {
  const once = { ...animation, repeats: 1 };
  assert.equal(flashCount([once, once]), 0);
});

for (const [label, values] of Object.entries({
  child: { target: false },
  interrupted: { finished: false },
  fractional: { repeats: 2.5 },
  'no elapsed time': { offsets: [0, 0, 0, 1] },
  'clipped endpoints': { offsets: [.1, .4, .6, .9] },
})) {
  test('ignore ineffective or unrelated highlight: ' + label, () => {
    assert.equal(flashCount([{ ...animation, ...values }]), 0);
  });
}

test('only one selected row with the intended conversation qualifies', () => {
  assert.equal(selectedGroup(['g2'], 'g2'), true);
  for (const selected of [[], ['g1'], ['g1', 'g2'], ['g2', 'g2'], [null]]) {
    assert.equal(selectedGroup(selected, 'g2'), false);
  }
});

const active = { at: 0, focused: true, visible: true, online: true, clear: true, full: true };

test('exactly 1.2 seconds with the same visible post is sufficient', () => {
  assert.equal(readInterval([active, { ...active, at: 700 }], 1200, [first], first), 1200);
  assert.equal(readInterval([active, { ...active, at: 1201, full: false }], 1200, [first], first), 1200);
});

test('do not start on Escape if the overlay is still present', () => {
  const trace = [{ ...active, clear: false }, { ...active, at: 250 }];
  assert.equal(readInterval(trace, 1250, [first], first), 1000);
  assert.equal(readInterval(trace, 1450, [first], first), 1200);
});

for (const key of ['focused', 'visible', 'online', 'clear', 'full']) {
  test('restart the entire interval after losing ' + key, () => {
    const trace = [active, { ...active, [key]: false, at: 1000 }, { ...active, at: 1001 }];
    assert.equal(readInterval(trace, 1000, [first], first), null);
    assert.equal(readInterval(trace, 2200, [first], first), 1199);
    assert.equal(readInterval(trace, 2201, [first], first), 1200);
  });
}

test('same-group reads must not pass before the first target has had its full interval', () => {
  assert.equal(readInterval([active], 200, [first], first), 200);
  for (const items of [[], [first, first], [{ ...first, blockId: 'post2' }], [{ ...first, conversationId: 'g2' }]]) {
    assert.equal(readInterval([active], 1200, items, first), null);
  }
});

test('no interval inferred from missing or invalid browser timings', () => {
  assert.equal(readInterval([], 1250, [first], first), null);
  assert.equal(readInterval([active], NaN, [first], first), null);
  assert.equal(readInterval([{ ...active, at: 1600 }], 1500, [first], first), null);
});

const original = {
  org: 'workspace-1', conversationId: 'group-1', blockId: 'post-1', message: 'content',
  ref: 'mobe://feed/group-1/post-1',
};

for (const field of Object.keys(original)) {
  test('no removal based on a second post with mismatched ' + field, () => {
    assert.equal(sameSource(original, { ...original, [field]: 'other' }), false);
    assert.equal(sameSource(original, { ...original, [field]: '' }), false);
  });
}

test('both replicas provide the exact same readable source before removal', () => {
  assert.equal(sameSource(original, { ...original, tag: 'extra' }), true);
  assert.equal(sameSource(original, null), false);
  assert.equal(sameSource({ ...original, org: null }, { ...original, org: null }), false);
});

const complete = { stage: 'reader-access', mode: 'link', before: true, removed: true, hidden: true };
async function status(result, mode = 'link') {
  const checks = {};
  const check = async (step, run) => {
    try {
      await run();
      checks[step] = 'pass';
    } catch (error) {
      assert.ok(error instanceof assert.AssertionError);
      checks[step] = 'fail';
    }
  };
  await applyReaderEvidence(result, mode, check, step => { checks[step] = 'blocked'; });
  return checks;
}

for (const partial of [{}, { stage: 'shared-post-unavailable' }, { ...complete, mode: 'reply' },
  { ...complete, before: null }, { ...complete, before: 1 }]) {
  test('missing prerequisites keep the cross-account check blocked · ' + JSON.stringify(partial), async () => {
    assert.deepEqual(await status(partial), { outcome: 'blocked', recovery: 'blocked' });
  });
}

test('the writer reading the reply is distinct from the reader sending it', async () => {
  const reply = { ...complete, mode: 'reply' };
  for (const sent of [null, false]) {
    assert.deepEqual(await status({ ...reply, sent, before: null }, 'reply'), {
      action: sent === false ? 'fail' : 'blocked', outcome: 'blocked', recovery: 'blocked',
    });
  }
  assert.deepEqual(await status({ ...reply, sent: true, before: false }, 'reply'), {
    action: 'pass', outcome: 'fail', recovery: 'blocked',
  });
  assert.deepEqual(await status({ ...reply, sent: true }, 'reply'), {
    action: 'pass', outcome: 'pass', recovery: 'pass',
  });
  assert.deepEqual(await status({ ...reply, sent: null }, 'reply'), {
    action: 'blocked', outcome: 'blocked', recovery: 'blocked',
  });
});

test('a reader who could not open the expected link cannot pass revocation', async () => {
  assert.deepEqual(await status({ ...complete, before: false }), { outcome: 'fail', recovery: 'blocked' });
});

test('a wrong removal or content leak fails even if other evidence is unavailable', async () => {
  for (const bad of [{ removed: false, hidden: null }, { removed: null, hidden: false }]) {
    assert.deepEqual(await status({ ...complete, ...bad }), { outcome: 'pass', recovery: 'fail' });
  }
});

test('post removal requires a receipt and a negative observation', async () => {
  for (const bad of [{ removed: null }, { hidden: null }, { hidden: 1 }]) {
    assert.deepEqual(await status({ ...complete, ...bad }), { outcome: 'pass', recovery: 'blocked' });
  }
  assert.deepEqual(await status(complete), { outcome: 'pass', recovery: 'pass' });
});

test('lost read access cannot prove the separate restriction on replying', async () => {
  for (const mode of ['comment', 'retry']) {
    assert.deepEqual(await status({ ...complete, mode }, mode), { recovery: 'blocked' });
    assert.deepEqual(await status({ ...complete, mode, removed: false }, mode), { recovery: 'fail' });
  }
});
