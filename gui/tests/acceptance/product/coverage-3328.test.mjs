// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { checkJourneys } from './support/registration.mjs';

import { repliesFor, verifyRecipients, assertCurrentMembership } from './support/recipient-evidence.mjs';

describe('conversation release coverage', () => checkJourneys({
  'F12.01': ['message-drafts', 'isolation', 'no-send'],
  'F12.10': ['multi-mention', 'single-reply', 'unavailable'],
  'F13.03': ['revoked-search', 'preview', 'saved', 'history'],
}));

it('counts distinct linked replies and rejects duplicated or misdirected work', () => {
  const code = { from: 'c', messageId: '1', message: 'ok', replyTo: { messageId: 'task' } };
  const review = { ...code, from: 'r', messageId: '2' };
  const rows = repliesFor([code, review, code, { ...code, replyTo: null }], 'task');
  const counts = { Code: 1, Review: 1 };
  verifyRecipients(rows, ['r', 'c'], 'ok', counts);
  expect(() => verifyRecipients([code, code], ['r', 'c'], 'ok', counts)).toThrow();
  expect(() => verifyRecipients([...rows, code], ['r', 'c'], 'ok', counts)).toThrow();
  expect(() => verifyRecipients([code], ['c'], 'ok', counts)).toThrow();
  expect(() => verifyRecipients(rows, ['c', 'r'], 'ok', { ...counts, Review: 0 })).toThrow();
  expect(() => repliesFor([code, { ...code, from: 'r' }], 'task')).toThrow();
});

it('requires positive current membership evidence and rejects old text in either surface', () => {
  const ids = ['new'];
  const hidden = ['old'];
  assertCurrentMembership(ids, ids, hidden, 'new');
  for (const bad of [[], ['new', 'old']]) {
    expect(() => assertCurrentMembership(bad, ids, hidden, 'new')).toThrow();
    expect(() => assertCurrentMembership(ids, bad, hidden, 'new')).toThrow();
  }
});
