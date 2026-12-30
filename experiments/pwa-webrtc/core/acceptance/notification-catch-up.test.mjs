// Drive the shared assertions with in-process adapter responses. No transport or push service runs.

import assert from 'node:assert/strict';
import { it } from 'node:test';
import { verifyNotificationCatchUp } from './notification-catch-up.mjs';

const initial = { cursor: 1, value: 'synthetic message before lock' };
const missed = [
  { cursor: 2, value: 'synthetic message while locked A' },
  { cursor: 3, value: 'synthetic message while locked B' },
];
const locked = { authorized: false, connections: 1, messages: [initial] };
const recovered = {
  authorized: true,
  connections: 2,
  epoch: 2,
  messages: [initial, ...missed],
};

function scriptedAdapter(delivered = locked, foreground = recovered) {
  const calls = [
    ['connect', [], undefined],
    ['append', [initial.value], 1],
    ['waitForCursor', [1], { ...locked, authorized: true, epoch: 1 }],
    ['lock', [], undefined],
    ['snapshot', [], locked],
    ...missed.map(({ cursor, value }) => ['append', [value], cursor]),
    ['deliver', [{ kind: 'updates-available' }], undefined],
    ['snapshot', [], delivered],
    ['openNotification', [], undefined],
    ['waitForCursor', [3], foreground],
  ];
  const methods = new Set(calls.map(([method]) => method));
  const adapter = Object.fromEntries([...methods].map(method => [method, (...args) => {
    const [expectedMethod, expectedArgs, result] = calls.shift() ?? [];
    assert.equal(method, expectedMethod);
    assert.deepEqual(args, expectedArgs);
    return result;
  }]));
  return { adapter, calls };
}

it('checks cursors 1 → 1 → 3 and requires a fresh connection and epoch', async () => {
  const { adapter, calls } = scriptedAdapter();
  assert.deepEqual(await verifyNotificationCatchUp(adapter), {
    contract: 'notification-foreground-catch-up-v1',
    beforeLock: 1,
    atDelivery: 1,
    afterOpen: 3,
    freshEpoch: true,
    receivedWhileLocked: 0,
    orderedUniqueCatchUp: true,
  });
  assert.deepEqual(calls, []);
});

it('rejects opening a connection on background notification delivery', async () => {
  const { adapter } = scriptedAdapter({ ...locked, connections: 2 });
  await assert.rejects(verifyNotificationCatchUp(adapter), { code: 'ERR_ASSERTION' });
});

it('rejects applying an event while locked', async () => {
  const { adapter } = scriptedAdapter({ ...locked, messages: [initial, missed[0]] });
  await assert.rejects(verifyNotificationCatchUp(adapter), { code: 'ERR_ASSERTION' });
});

it('rejects reusing the previous authorization epoch on open', async () => {
  const { adapter } = scriptedAdapter(locked, { ...recovered, epoch: 1 });
  await assert.rejects(verifyNotificationCatchUp(adapter), /fresh authorization epoch/);
});

it('rejects duplicate or out-of-order catch-up', async () => {
  for (const messages of [[...recovered.messages, missed[1]], [initial, missed[1], missed[0]]]) {
    const { adapter } = scriptedAdapter(locked, { ...recovered, messages });
    await assert.rejects(verifyNotificationCatchUp(adapter), { code: 'ERR_ASSERTION' });
  }
});
