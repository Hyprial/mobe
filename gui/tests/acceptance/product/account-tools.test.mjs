// @vitest-environment node
import { it, expect } from 'vitest';
import { redacted, verifyRemoved } from './account-tools.mjs';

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
