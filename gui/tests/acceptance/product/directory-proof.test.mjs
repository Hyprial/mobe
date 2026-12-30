import assert from 'node:assert/strict';
import { test } from 'vitest';
import { listedExactly, onlyNewAgent, sameOtherListings } from './directory-proof.mjs';

const local = { agentId: 'a', uri: 'agent:a', actor: 'helper', owner: 'user:owner' };
const other = { ...local, agentId: 'b', uri: 'agent:b', actor: 'other' };
const target = { org: 'team', spaceId: 'space-a', listed: true };
const second = { org: 'team', spaceId: 'space-b', listed: false };
const before = { agentId: 'a', orgs: [{ ...target, listed: false }, second] };
const final = { agentId: 'a', orgs: [second, target] };

test('the expected Agent joins the selected space only, independent of order and shared names', () => {
  assert.ok(listedExactly(final, local.agentId, target.spaceId, true));
  assert.ok(listedExactly(before, local.agentId, target.spaceId, false));
  assert.ok(sameOtherListings(before, final, target.spaceId));
  assert.ok(onlyNewAgent([other], [local, other], local));
});

for (const [description, result] of Object.entries({
  'another agent': { ...final, agentId: 'b' },
  'a different space': { ...final, orgs: [{ ...target, spaceId: 'space-b' }] },
  'no space': { ...final, orgs: [] },
  'duplicate space': { ...final, orgs: [target, target] },
  'not listed': before,
  'string flag': { ...final, orgs: [{ ...target, listed: 'true' }] },
})) {
  test('rejects listing evidence with ' + description, () => {
    assert.equal(listedExactly(result, local.agentId, target.spaceId, true), false);
  });
}

for (const [description, result] of Object.entries({
  'missing second entry': { ...final, orgs: [target] },
  'another Agent': { ...final, agentId: 'c' },
  'changed preference': { ...final, orgs: [target, { ...second, listed: true }] },
  'substituted space': { ...final, orgs: [target, { ...second, spaceId: 'space-c' }] },
  'duplicated entry': { ...final, orgs: [target, second, second] },
})) {
  test('detects unexpected changes to other listings: ' + description, () => {
    assert.equal(sameOtherListings(before, result, target.spaceId), false);
  });
}

for (const [description, after] of Object.entries({
  missing: [other],
  replacement: [local],
  duplicate: [other, local, local],
  'changed owner': [other, { ...local, owner: 'user:other' }],
  'changed identity': [other, { ...local, agentId: 'c' }],
  'changed existing agent': [local, { ...other, uri: 'agent:c' }],
})) {
  test('does not certify a creation with ' + description, () => {
    assert.equal(onlyNewAgent([other], after, local), false);
  });
}
