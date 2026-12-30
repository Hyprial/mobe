// @vitest-environment node
import { expect, it } from 'vitest';
import { sameOperation } from './delivery-proof.mjs';

const original = { message: 'draft', to: ['user:b'], conversationId: 'c', idempotencyKey: 'op' };
const query = { text: 'draft', target: 'user:b', conversationId: 'c', idempotencyKey: 'op' };
const accepted = { status: 'accepted', commandId: 'op', conversationId: 'c', messageId: 'm' };

it('allows repeated lookups of the committed operation', () => {
  sameOperation(original, [query, query], accepted);
});
it.each(Object.keys(query))('rejects a second lookup with a different %s', key => {
  expect(() => sameOperation(original, [query, { ...query, [key]: 'other' }], accepted)).toThrow();
});
it.each(Object.keys(accepted))('requires a matching receipt with %s', key => {
  expect(() => sameOperation(original, [query], { ...accepted, [key]: '' })).toThrow();
});
