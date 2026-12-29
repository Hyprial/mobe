import assert from 'node:assert/strict';
import test from 'node:test';
import { currentDevice, distinctDesktops, localBinding, unchanged } from './device-evidence.mjs';

const first = {
  owner: 'sample-owner', name: 'same desktop', node: 'd.' + '1'.repeat(32),
  epoch: 'first', phone: 'phone one', generation: 2, binding: 'first-binding',
};
const second = {
  ...first, node: 'd.' + '2'.repeat(32), epoch: 'second', phone: 'phone two', binding: 'second-binding',
};
const binding = {
  bindingId: first.binding, installationName: first.phone, status: 'ACTIVE', revokedAtMs: null,
};
const paired = { pending: null, generation: first.generation, bindings: [binding] };

test('a matching desktop name or a different desktop ID cannot establish the local identity', () => {
  const describe = item => item.name + ' · ' + item.node;
  assert.ok(currentDevice(describe(first), first));
  for (const text of [first.name, first.node, describe(second), describe(first) + ' ' + second.node,
    describe(first) + '0', '这台设备 · 当前', '']) assert.equal(currentDevice(text, first), false);
});

test('two matching names must be separate desktops of the fixture account with independent bindings', () => {
  assert.ok(distinctDesktops(first, second));
  for (const field of ['node', 'binding', 'epoch', 'phone']) {
    assert.equal(distinctDesktops(first, { ...second, [field]: first[field] }), false);
  }
  for (const field of ['owner', 'name']) {
    assert.equal(distinctDesktops(first, { ...second, [field]: 'different' }), false);
  }
});

test('the displayed phone must match the only active binding on this desktop', () => {
  assert.ok(localBinding(paired, first));
  for (const change of [
    { pending: {} }, { generation: 3 }, { bindings: [] }, { bindings: [binding, binding] },
    { bindings: [{ ...binding, status: 'REVOKED' }] }, { bindings: [{ ...binding, revokedAtMs: 1 }] },
    { bindings: [{ ...binding, bindingId: second.binding }] },
    { bindings: [{ ...binding, installationName: second.phone }] },
  ]) assert.equal(localBinding({ ...paired, ...change }, first), false);
});

test('a cancelled confirmation cannot write or replace the active account, device or binding', () => {
  assert.ok(unchanged(first, { ...first }, ['mobile.pair.status']));
  for (const method of ['auth.logout', 'mobile.pair.revoke', 'mobile.pair.create', 'mobile.pair.confirm']) {
    assert.equal(unchanged(first, first, [method]), false);
  }
  for (const key of Object.keys(first)) {
    assert.equal(unchanged(first, { ...first, [key]: null }, []), false);
  }
});
