import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const vector = JSON.parse(await readFile(new URL('./notification-catch-up.json', import.meta.url), 'utf8'));

export async function verifyNotificationCatchUp(adapter) {
  await adapter.connect();
  assert.equal(await adapter.append(vector.initial.value), vector.initial.cursor);
  const initial = await adapter.waitForCursor(vector.initial.cursor);
  assert.deepEqual(initial.messages, [vector.initial]);
  assert.equal(initial.authorized, true);

  await adapter.lock();
  const locked = await adapter.snapshot();
  assert.equal(locked.authorized, false);
  for (const { cursor, value } of vector.missed) assert.equal(await adapter.append(value), cursor);
  await adapter.deliver(vector.notice);
  const delivered = await adapter.snapshot();
  assert.equal(delivered.authorized, false);
  assert.equal(delivered.connections, locked.connections);
  assert.deepEqual(delivered.messages, initial.messages);

  await adapter.openNotification();
  const recovered = await adapter.waitForCursor(vector.missed.at(-1).cursor);
  assert.equal(recovered.authorized, true);
  assert.ok(recovered.connections > locked.connections, 'foreground opening must start a new connection');
  assert.deepEqual(recovered.messages, [vector.initial, ...vector.missed]);
  assert.ok(recovered.epoch > initial.epoch, 'catch-up must use a fresh authorization epoch');

  return {
    contract: vector.id,
    beforeLock: vector.initial.cursor,
    atDelivery: delivered.messages.at(-1).cursor,
    afterOpen: recovered.messages.at(-1).cursor,
    freshEpoch: true,
    receivedWhileLocked: 0,
    orderedUniqueCatchUp: true,
  };
}
