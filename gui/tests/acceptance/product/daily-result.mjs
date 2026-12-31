import assert from 'node:assert/strict';
import { product } from './journey.mjs';

export const observedProduct = (code, exercise) => product(code, steps => runObservedSteps(steps, exercise));

export function applicationCode(error) {
  try {
    const { code } = JSON.parse(error.message);
    return typeof code === 'string' && /^[A-Z][A-Z_0-9]*$/u.test(code) ? code : null;
  } catch {
    return null;
  }
}

function checked(inspect) {
  return async () => {
    try {
      return await inspect();
    } catch (error) {
      const code = applicationCode(error);
      if (code) {
        console.error('unexpected daemon error', code, error.stack?.match(/acceptance\/product\/([\w-]+\.mjs:\d+:\d+)/)?.[1]);
        assert.fail('Unexpected daemon error ' + code);
      }
      if (error.message?.includes('strict mode violation')) assert.fail('Ambiguous interface target');
      throw error;
    }
  };
}

export async function runObservedSteps(steps, exercise) {
  try {
    await exercise({ ...steps, check: (name, inspect) => steps.check(name, checked(inspect)) });
  } catch (error) {
    const code = applicationCode(error) ??
      error.message?.match(/^IPC ([a-z.]+ (?:timed out|closed))/)?.[1];
    const frame = error.stack?.match(/acceptance\/(?:product|support)\/([\w-]+\.mjs:\d+:\d+)/)?.[1];
    console.error('isolated check interrupted', error.name, code, frame);
    if (applicationCode(error) || error instanceof assert.AssertionError || error.name === 'TimeoutError' ||
        error.message?.includes('strict mode violation') || error.message?.startsWith('timed out waiting for ')) {
      await steps.check('action', checked(() => { throw error; }));
    }
    for (const phase of ['action', 'outcome', 'recovery']) steps.block(phase, 'Outcome verification incomplete');
  }
}
