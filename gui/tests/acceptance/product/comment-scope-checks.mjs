/** Regression guards for F25.11. All observations must refer to the same published block. */
import assert from 'node:assert/strict';
import { commentScope } from './feed-comments.mjs';

const ref = { org: 'org1', conversationId: 'g1', blockId: 'item', owner: 'a', member: 'b' };
const source = { origin: 'http://127.0.0.1:6123', org: ref.org, conversationId: ref.conversationId, blockId: ref.blockId };
const observation = (who, value) => ({ ...source, who, value, leaked: false, writes: 0 });
const record = () => [observation('a', 'note'), observation('b', ''), observation('a', 'note')];

export function registerCommentScopeChecks(test) {
  test('a draft kept by A cannot appear for B and must still be available for A', async () => {
    const visits = [];
    const result = await commentScope(ref, 'note', async (who, enter) => {
      visits.push([who, enter]);
      return observation(who, who === 'b' ? '' : 'note');
    });
    assert.equal(result, true);
    assert.deepEqual(visits, [['a', true], ['b', false], ['a', false]]);
  });

  for (const diff of [
    { origin: 'http://127.0.0.1:7575' }, { org: 'org2' }, { conversationId: 'g2' }, { blockId: 'unrelated' },
    { who: 'a' }, { origin: undefined }, { who: null }, null,
  ]) {
    test('unverified second profile or target must stay blocked: ' + String(diff && Object.keys(diff)[0]) + JSON.stringify(diff), async () => {
      const samples = record();
      samples[1] = diff && { ...samples[1], ...diff };
      assert.equal(await commentScope(ref, 'note', async () => samples.shift()), null);
    });
  }

  for (const [i, diff] of [
    [0, { value: '' }], [1, { value: 'note' }], [1, { leaked: true }], [2, { value: '' }], [2, { writes: 1 }],
  ]) {
    test('wrong draft state fails step ' + i + ' ' + JSON.stringify(diff), async () => {
      const samples = record();
      Object.assign(samples[i], diff);
      assert.equal(await commentScope(ref, 'note', async () => samples.shift()), false);
    });
  }

  test('an observed leak cannot be overwritten by a missing final visit', async () => {
    const samples = record();
    samples[1].value = 'note';
    samples[2] = null;
    assert.equal(await commentScope(ref, 'note', async () => samples.shift()), false);
  });

  test('a failed return visit cannot hide a leak', async () => {
    const samples = record();
    samples[1].leaked = true;
    samples.pop();
    assert.equal(await commentScope(ref, 'note', async () => {
      if (!samples.length) throw new Error('profile unavailable');
      return samples.shift();
    }), false);
  });

  test('switching to the same account does not exercise isolation', async () => {
    assert.equal(await commentScope({ ...ref, member: ref.owner }, 'note', () => assert.fail()), null);
  });
}
