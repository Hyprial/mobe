import assert from 'node:assert/strict';
import { test } from 'vitest';
import { sameSource, applyReaderEvidence, flashCount } from './reader-evidence.mjs';

const animation = { frames: ['0', '0.45', '0.45', '0'], repeats: 2, active: true, duration: 600 };

test('only repeated translucent flashes from and back to transparent count', () => {
  assert.equal(flashCount([animation]), 2);
  assert.equal(flashCount([{ ...animation, repeats: 1 }]), 1);
  assert.equal(flashCount([{ ...animation, frames: ['rgba(0, 0, 0, 0)', 'rgba(0, 0, 0, 0.4)', 'rgba(0, 0, 0, 0)'] }]), 2);
});

for (const [name, update] of Object.entries({
  static: { frames: ['0.5', '0.5'] }, fade: { frames: ['0.4', '0'] },
  opaque: { frames: ['0', '1', '0'] }, invisible: { frames: ['0', '0', '0'] },
  unrelated: { frames: ['', '0.5', ''] }, stopped: { active: false }, instant: { duration: 0 },
})) {
  test('invalid highlight does not count as two pulses: ' + name, () => {
    assert.equal(flashCount([{ ...animation, ...update }]), 0);
  });
}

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
