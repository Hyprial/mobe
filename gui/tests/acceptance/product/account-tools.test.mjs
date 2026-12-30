// @vitest-environment node
import { it, expect } from 'vitest';
import { addedKey, redacted, verifyRemoved, verifyLogout } from './account-tools.mjs';

it('checks the credential ID, not the number of rows', () => {
  verifyRemoved(['a', 'b'], ['a'], 'b');
  for (const rows of [['b'], ['a', 'b'], [], ['other']]) {
    expect(() => verifyRemoved(['a', 'b'], rows, 'b')).toThrow();
  }
  expect(() => verifyRemoved(['a'], ['a'], 'missing')).toThrow();
});

it('checks nested receipts as well as visible messages', () => {
  redacted('secret-sentinel', 'masked', { result: { state: 'ready' } });
  expect(() => redacted('secret-sentinel', 'masked', { result: ['secret-sentinel'] })).toThrow();
});

it('derives the removable key from the independent snapshots before a click', () => {
  expect(addedKey(['old'], ['new', 'old'])).toBe('new');
  for (const ids of [['old'], ['other', 'new'], ['old', 'old'], ['old', 'new', 'extra']]) {
    expect(() => addedKey(['old'], ids)).toThrow();
  }
  const target = { provider: 'p', keyId: 'new' };
  verifyLogout(target, 'p', 'new');
  expect(() => verifyLogout({ ...target, keyId: 'old' }, 'p', 'new')).toThrow();
  expect(() => verifyLogout({ ...target, provider: 'other' }, 'p', 'new')).toThrow();
});
