/** A successful local check cannot establish a different member's access. */
import assert from 'node:assert/strict';

function opacity(value) {
  const match = value.match(/^rgba\(.+,\s*([\d.]+)\)$/);
  if (match) return Number(match[1]);
  return /^[\d.]+$/.test(value) ? Number(value) : NaN;
}

export function flashCount(animations) {
  const effects = animations.filter(a => a.target);
  if (effects.length !== 1) return 0;
  const [{ frames, active, duration, repeats, offsets, finished }] = effects;
  const levels = frames.map(opacity);
  if (!active || !finished || !Number.isFinite(duration) || duration <= 0 ||
      !Number.isSafeInteger(repeats) || repeats < 1 ||
      levels[0] !== 0 || levels.at(-1) !== 0 || !levels.every(v => v >= 0 && v < 1) ||
      offsets.length !== levels.length || offsets[0] !== 0 || offsets.at(-1) !== 1 ||
      !offsets.every((at, i) => !i || at > offsets[i - 1])) return 0;
  return levels.filter((level, i) => level > 0 && levels[i - 1] === 0).length * repeats;
}

export function observedFlashes({ samples, single, ended, gone }) {
  if (!single || !ended || !gone || !samples.length) return 0;
  let previous = -1;
  let peak = 0;
  for (const { at, level, visible } of samples) {
    if (!visible || !Number.isFinite(at) || at <= previous || !Number.isFinite(level) || level < 0 || level >= 1) return 0;
    peak = Math.max(peak, level);
    previous = at;
  }
  if (peak < .02 || samples[0].level > peak / 5 || samples.at(-1).level > peak / 10) return 0;
  let count = 0;
  let lit = false;
  for (const { level } of samples) {
    if (level >= peak / 2) lit = true;
    if (lit && level <= peak / 10) {
      count++;
      lit = false;
    }
  }
  return count;
}

export function unreadPageIds(events, state, limit) {
  const ids = events.map(event => event.id);
  assert.equal(new Set(ids).size, ids.length);
  assert.deepEqual(state.map(([id]) => id), ids);
  assert.ok(state.every(([, flag]) => typeof flag === 'boolean'));
  const unread = state.filter(([, flag]) => flag).map(([id]) => id);
  assert.ok(unread.length > limit);
  const tail = state.slice(ids.indexOf(unread[limit - 1]) + 1);
  assert.ok(tail.some(([, flag]) => !flag));
  assert.ok(tail.some(([, flag]) => flag));
  return unread;
}

export function oldNoticeEvidence({ unique, visible, disabled, clicked, observed }) {
  if (!unique || !visible) return null;
  if (disabled === true && clicked === false) return 'disabled';
  if (disabled === false && clicked === true && observed === true) return 'opened';
  return null;
}

export function chatCleared(messages, { rows, highlights, quotes, text }) {
  const references = new Set([...rows, ...highlights, ...quotes]);
  return messages.length > 0 && messages.every(({ id, text: original }) =>
    Boolean(id && original) && !references.has(id) && !text.includes(original));
}

export function selectedGroup(ids, expected) {
  return Boolean(expected) && ids.length === 1 && ids[0] === expected;
}

export function readInterval(trace, start, items, target) {
  if (!Number.isFinite(start) || !Array.isArray(items) || items.length !== 1 ||
      !target?.conversationId || !target.blockId || items[0]?.conversationId !== target.conversationId ||
      items[0]?.blockId !== target.blockId) return null;
  let since = null;
  let last = 0;
  for (const { at, focused, visible, online, clear, full } of trace) {
    if (!Number.isFinite(at) || at < last) return null;
    if (at > start) break;
    last = at;
    if (focused && visible && online && clear && full) since ??= at;
    else since = null;
  }
  return since === null ? null : start - since;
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
