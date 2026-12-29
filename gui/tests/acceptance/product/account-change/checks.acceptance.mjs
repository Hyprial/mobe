import assert from 'node:assert/strict';
import test from 'node:test';
import { bindingConflict, canPreview, noPriorContent } from './checks.mjs';

test('a different operation, unbound home, wrong account, or failed transport is never a refusal', () => {
  const data = { reason: 'home-bound-to-another-account', loginUserId: 'second', issuer: 'fixture' };
  const error = { code: 'IDENTITY_CONFLICT', data };
  const receipt = { operationId: 'two', kind: 'login', state: 'failed', error };
  const matches = op => bindingConflict(op, 'two', 'second', 'fixture');
  assert.equal(matches(receipt), true);
  for (const change of [
    { operationId: 'one' }, { kind: 'logout' }, { state: 'pending' }, { error: null },
    { error: { ...error, code: 'CONNECTION_FAILED' } },
    { error: { ...error, data: { ...data, reason: 'home-binding-missing' } } },
    { error: { ...error, data: { ...data, loginUserId: 'first' } } },
    { error: { ...error, data: { ...data, issuer: 'other' } } },
  ]) assert.equal(matches({ ...receipt, ...change }), false);
});

test('only the chosen unconfirmed organisation preview may reach the daemon', () => {
  assert.ok(canPreview({ org: 'expected' }, 'expected'));
  for (const params of [
    null, {}, { org: 'other' }, { org: 'expected', confirmed: true }, { org: 'expected', operationId: 'old' },
  ]) assert.equal(canPreview(params, 'expected'), false);
});

test('a stale control, organization, message or input value fails even on a logged-out screen', () => {
  const markers = ['private group', 'first message', 'unsent draft', 'old organization', 'first owner'];
  const clear = { text: '立即加入', values: [], controls: 0 };
  assert.ok(noPriorContent(clear, markers));
  assert.equal(noPriorContent({ ...clear, controls: 1 }, markers), false);
  assert.equal(noPriorContent({ ...clear, text: '' }, markers), false);
  for (const marker of markers) {
    assert.equal(noPriorContent({ ...clear, text: '立即加入 ' + marker }, markers), false);
    assert.equal(noPriorContent({ ...clear, values: [marker] }, markers), false);
  }
});
