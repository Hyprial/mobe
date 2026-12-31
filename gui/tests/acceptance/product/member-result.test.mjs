import assert from 'node:assert/strict';
import { test } from 'vitest';
import * as notices from './notices.mjs';

const steps = ['action', 'outcome', 'recovery'];
const unavailable = () => { throw new Error('IPC org.list timed out'); };
const failure = () => assert.fail('different account');
const timeout = () => { throw Object.assign(new Error('not found'), { name: 'TimeoutError' }); };
const strict = () => { throw new Error('locator.click: Error: strict mode violation: two buttons'); };
const run = (exercise, initial = 'PPP') => {
  const verdicts = initial.split('');
  const recorder = {
    block(name) {
      const i = steps.indexOf(name);
      if (verdicts[i] !== 'F') verdicts[i] = 'B';
    },
    async check(name, inspect) {
      try {
        await inspect();
        return true;
      } catch (error) {
        if (!(error instanceof assert.AssertionError || error.name === 'TimeoutError')) throw error;
        verdicts[steps.indexOf(name)] = 'F';
        return false;
      }
    },
  };
  return notices.runMemberSteps(recorder, exercise).then(() => verdicts.join(''));
};

test('fixture failure and browser failure remain distinct from transport interruption', async () => {
  assert.equal(await run(unavailable), 'BBB');
  assert.equal(await run(unavailable, 'PPF'), 'BBF');
  assert.equal(await run(failure), 'FBB');
  assert.equal(await run(timeout), 'FBB');
  assert.equal(await run(strict), 'FBB');
});

for (const [index, name] of steps.entries()) test(name + ' records a duplicate control at its own phase', async () => {
  for (const error of [strict, timeout, failure]) {
    const actual = await run(async ({ check }) => {
      assert.equal(await check(name, error), false);
    });
    assert.equal(actual, 'PPP'.slice(0, index) + 'F' + 'PPP'.slice(index + 1));
  }
  assert.equal(await run(({ check }) => check(name, unavailable)), 'BBB');
});

test('an interrupted cleanup does not erase a confirmed failure', async () => {
  assert.equal(await run(async ({ check }) => {
    await check('outcome', strict);
    unavailable();
  }), 'BFB');
});
