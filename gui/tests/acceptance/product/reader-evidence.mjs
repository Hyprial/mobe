/** A successful local check cannot establish a different member's access. */
import assert from 'node:assert/strict';

function opacity(value) {
  const match = value.match(/^rgba\(.+,\s*([\d.]+)\)$/);
  if (match) return Number(match[1]);
  return /^[\d.]+$/.test(value) ? Number(value) : NaN;
}

export function flashCount(animations) {
  return animations.reduce((count, { frames, active, duration, repeats }) => {
    const levels = frames.map(opacity);
    if (!active || !(duration > 0) || levels[0] !== 0 || levels.at(-1) !== 0 ||
        !levels.every(v => v >= 0 && v < 1) || !levels.some(v => v > 0)) return count;
    return count + repeats;
  }, 0);
}

export function sameSource(a, b) {
  return ['org', 'conversationId', 'blockId', 'message', 'ref'].every(key =>
    typeof a?.[key] === 'string' && a[key].trim() && a[key] === b?.[key]);
}

export async function applyReaderEvidence(result, mode, check, block) {
  const shared = result?.stage === 'reader-access' && result.mode === mode;
  const before = shared ? result.before : null;
  const steps = ['reply', 'link'].includes(mode) ? ['outcome'] : [];
  const missing = 'Both accounts need the same readable post in the original organization';
  if (mode === 'reply') {
    const sent = shared ? result.sent : null;
    if (typeof sent !== 'boolean') block('action', missing);
    else await check('action', async () => assert.equal(sent, true));
    if (sent !== true) {
      block('outcome', 'No confirmed reply by the second participant');
      return block('recovery', 'No confirmed reply to check after removal');
    }
  }
  for (const step of steps) {
    if (typeof before !== 'boolean') block(step, missing);
    else await check(step, async () => assert.equal(before, true));
  }
  if (before === false && !steps.length) {
    return check('recovery', async () => assert.fail('Could not reopen the readable post before removal'));
  }
  if (before !== true) return block('recovery', missing);
  if (result.removed === false || result.hidden === false) {
    return check('recovery', async () => assert.fail('Invalid membership transition or content retained after removal'));
  }
  if (result.removed !== true || result.hidden !== true) {
    return block('recovery', 'Unconfirmed removal or missing post-removal observation');
  }
  if (mode === 'comment' || mode === 'retry') {
    return block('recovery', 'Read and write access ended together. No separate speak-only restriction was established.');
  }
  return check('recovery', async () => assert.ok(result.removed && result.hidden));
}
