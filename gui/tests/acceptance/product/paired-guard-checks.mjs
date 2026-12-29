/** #3181. These are negative controller checks, never two-device product evidence. */
import assert from 'node:assert/strict';
import { createHash, randomBytes } from 'node:crypto';
import { chmod, mkdir, mkdtemp, realpath, rm, symlink, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { admissionStatus, expectedRoster, refusedAs, verifyDenial, verifyReceipt, verifyRoster } from './paired-membership.mjs';
import { readScope, correlate, runChecks, actorPaths, spaceProof, sameSpace, personal } from './paired-session.mjs';

const session = 'a'.repeat(64);
const marker = 'mobe-pair-' + '1'.repeat(32);
const A = { role: 'A', session, marker };
const B = { role: 'B', session };
const local = { account: 'synthetic', device: 'device-1' };
const scope = { labId: randomBytes(12).toString('hex'), role: 'B', session, org: 'test', groups: ['first', 'second'] };

export function registerPairedGuards(test) {
  test('a second login alone cannot stand in for the same private space on both devices', () => {
    const trial = { pair: A, groups: ['one', 'two'], homeId: 'home-1', org: 'lab' };
    const report = spaceProof(trial);
    const peer = { ...trial, pair: B };
    assert.doesNotMatch(report, /home-1|mobe-pair|lab|one/);
    assert.ok(sameSpace(peer, report));
    assert.ok(sameSpace(trial, spaceProof(peer)));
    for (const wrong of [
      { homeId: 'home-2' }, { groups: ['two', 'one'] }, { org: 'neighbor' },
      { pair: { ...B, session: '3'.repeat(64) } }, { pair: A },
    ]) assert.equal(sameSpace({ ...peer, ...wrong }, report), false);
    assert.equal(sameSpace(peer, report + ' extra'), false);
  });

  test('use the common owner-only writer space and reject ambiguous or foreign membership', async () => {
    const from = 'user:reader';
    const homes = ['s2', 's1'].map(space_id => ({ space_id, name: 'mobe-home', owner: from }));
    const inspect = extra => personal({ from, ipc: async (method, params) => {
      if (method === 'orgfs.spaces') return { spaces: [...homes, { ...homes[0], owner: 'other', space_id: 's0' }] };
      assert.equal(method, 'orgfs.members');
      assert.equal(params.spaceId, 's1');
      return { members: [{ space_id: 's1', user: from }, ...extra] };
    } });
    assert.equal(await inspect([]), 's1');
    await assert.rejects(inspect([{ space_id: 's1', user: 'other' }]), /account/);
    await assert.rejects(personal({ from, ipc: async () => ({ spaces: [] }) }), /account/);
  });

  test('only an actual matching operation can supply per-session device evidence', () => {
    assert.throws(() => correlate(A, local, 'mobe-pair-' + '2'.repeat(32)));
    assert.throws(() => correlate(B, local, session));
    assert.throws(() => correlate(B, local, null));
    const a = correlate(A, local, marker);
    const b = correlate(B, { ...local, device: 'device-2' }, marker);
    assert.equal(a.account, b.account);
    assert.notEqual(a.device, b.device);
    assert.equal(a.observation, b.observation);
    for (const [field, raw] of Object.entries({ ...local, observation: marker })) {
      assert.equal(a[field], createHash('sha256').update([session, field, raw].join('\0')).digest('hex'));
      assert.ok(!JSON.stringify(a).includes(raw));
    }
  });

  test('missing or inconsistent local pair resources never select a default user', async t => {
    const root = await mkdtemp(join(tmpdir(), 'scope-'));
    t.after(() => rm(root, { recursive: true, force: true }));
    const lab = join(await realpath('/tmp'), 'mobe-lab-' + scope.labId);
    await mkdir(lab, { mode: 0o700 });
    t.after(() => rm(lab, { recursive: true, force: true }));
    const role = join(root, 'device-lab', session, 'B');
    const save = value => writeFile(join(role, 'scope.json'), JSON.stringify(value), { mode: 0o600 });
    await assert.rejects(readScope(root, B, lab));
    await mkdir(role, { recursive: true, mode: 0o700 });
    for (const value of [
      { ...scope, session: '2'.repeat(64) }, { ...scope, role: 'A' }, { ...scope, org: '' },
      { ...scope, groups: ['first', 'first'] }, { ...scope, groups: [''] }, { ...scope, marker },
      { ...scope, labId: '../private' }, { ...scope, groups: ['.', '../'] },
    ]) {
      await save(value);
      await assert.rejects(readScope(root, B, lab));
    }
    await save(scope);
    await assert.rejects(readScope(root, B, lab));
    await mkdir(join(lab, 'member'), { mode: 0o700 });
    const valid = await readScope(root, B, lab);
    assert.deepEqual(valid.groups, scope.groups);
    await assert.rejects(readScope(root, B, root));
    await assert.rejects(readScope(root, { ...B, marker }, lab));
    await assert.rejects(readScope(root, { ...B, session: '..' }, lab));
    await assert.rejects(actorPaths(valid, 'sender'));
    await assert.rejects(actorPaths(valid, 'member'));
    await chmod(role, 0o755);
    await assert.rejects(readScope(root, B, lab));
    await chmod(role, 0o700);
    await symlink(root, join(lab, 'sender'), 'dir');
    await assert.rejects(readScope(root, B, lab));
    await rm(join(lab, 'member'), { recursive: true });
    await symlink(root, join(lab, 'member'), 'dir');
    await assert.rejects(actorPaths(valid, 'member'));
  });

  test('a later missing observation cannot erase a failure or certify unexecuted checks', async () => {
    const observed = await runChecks(B, async ({ step }) => {
      await step('action', async () => assert.fail());
      throw new Error('unavailable');
    });
    assert.deepEqual(observed.checks, { action: 'FAIL', outcome: 'BLOCKED', recovery: 'BLOCKED' });
    const missing = await runChecks(B, async ({ step }) => {
      for (const name of ['action', 'outcome', 'recovery']) await step(name, async () => {});
    });
    assert.deepEqual(missing.checks, { action: 'BLOCKED', outcome: 'BLOCKED', recovery: 'BLOCKED' });
    assert.equal(missing.pair.blocked, 'not-observed');
  });

  test('authenticated phases preserve the failure and require a real observation for all passes', async () => {
    const mixed = await runChecks(A, async ({ step, observe }) => {
      observe(local, marker);
      await step('action', async () => {});
      await step('outcome', async () => assert.fail());
      await step('outcome', async () => {});
      await step('recovery', async () => { throw new Error('unavailable'); });
    });
    assert.deepEqual(mixed.checks, { action: 'PASS', outcome: 'FAIL', recovery: 'BLOCKED' });
    assert.equal(mixed.pair.blocked, 'relay');
    const complete = await runChecks(B, async ({ step, observe }) => {
      observe(local, marker);
      for (const phase of ['action', 'outcome', 'recovery']) await step(phase, async () => {});
    });
    assert.deepEqual(complete.checks, { action: 'PASS', outcome: 'PASS', recovery: 'PASS' });
    assert.deepEqual(complete.pair, correlate(B, local, marker));
  });

  test('partial evidence without an observed read position never attests the whole operation', async () => {
    const result = await runChecks(A, async ({ step, observe }) => {
      observe(local, marker);
      await step('action', async () => {});
    });
    assert.deepEqual(result.checks, { action: 'PASS', outcome: 'BLOCKED', recovery: 'BLOCKED' });
    assert.deepEqual(result.pair, { role: 'A', session, blocked: 'not-observed' });
    for (const invalid of [
      { ...A, marker: [marker] }, { ...A, session: [session] }, { ...A, session: '1'.repeat(63) },
      { ...B, marker }, { ...A, role: 'C' }, { ...A, session: session.toUpperCase() },
    ]) assert.throws(() => correlate(invalid, local, marker));
    for (const invalid of [{ account: '', device: 'x' }, { account: 'me', device: null }]) {
      assert.throws(() => correlate(B, invalid, marker));
    }
  });

  test('each device distinguishes removal with a matching group from a voluntary leave', () => {
    const error = { code: 'CONVERSATION_NOT_MEMBER', data: { reason: 'removed', conversationId: 'g' } };
    const hidden = { code: 'CONVERSATION_NOT_FOUND', data: { conversationId: 'g' } };
    assert.equal(refusedAs(error, 'g', 'removed'), true);
    assert.equal(refusedAs(hidden, 'g', 'left'), true);
    for (const denied of [
      hidden, { code: 'PERMISSION_DENIED' }, { code: 'BLOCK_NOT_FOUND' },
      { ...error, data: { ...error.data, conversationId: 'stale' } },
      { ...error, data: { conversationId: 'g' } }, { ...error, data: { ...error.data, reason: 'left' } },
    ]) assert.equal(refusedAs(denied, 'g', 'removed'), false);
    assert.equal(refusedAs(error, 'g', 'left'), false);
    assert.equal(refusedAs({ ...hidden, data: error.data }, 'g', 'left'), false);
    assert.equal(refusedAs({ code: 'BLOCK_NOT_FOUND' }, 'g', 'left'), false);
  });

  test('the original admission and the exact remaining roster determine the paired end state', () => {
    const both = { ok: true, conversationId: 'g', createdBy: 'o',
      members: ['m', 'o', 'a'].map(memberId => ({ memberId })) };
    const expected = expectedRoster(both, 'm');
    assert.deepEqual(expected, ['a', 'o']);
    const receipt = { ok: true, conversationId: 'g', entryId: 'change', members: both.members.slice(1) };
    verifyReceipt(receipt, 'g', expected);
    for (const wrong of [{ ok: false }, { conversationId: 'old' }, { entryId: null }, { members: both.members },
      { members: both.members.slice(2) }, { members: receipt.members.concat(receipt.members) }]) {
      assert.throws(() => verifyReceipt({ ...receipt, ...wrong }, 'g', expected));
    }
    const before = { organization: 'org', account: 'm', conversationId: 'g', joinId: 'original', phase: 'member' };
    const end = { ...before, phase: 'removed', available: false };
    assert.ok(admissionStatus(end, before, 'removed'));
    for (const change of [{ joinId: 'later' }, { account: 'o' }, { organization: 'elsewhere' },
      { phase: 'left' }, { conversationId: 'h' }, { available: true }]) {
      assert.equal(admissionStatus({ ...end, ...change }, before, 'removed'), false);
    }
  });

  test('a reply is denied only for an observed error from the original group and expected reason', async () => {
    const failure = (code, data) => async () => { throw new Error(JSON.stringify({ code, data })); };
    const removed = failure('CONVERSATION_NOT_MEMBER', { reason: 'removed', conversationId: 'g' });
    const gone = failure('CONVERSATION_NOT_FOUND', { conversationId: 'g' });
    await verifyDenial(removed, 'g', 'removed');
    await verifyDenial(gone, 'g', 'left');
    const seen = [];
    for (const [read, phase] of [
      [removed, 'left'], [gone, 'removed'], [failure('BLOCK_NOT_FOUND'), 'left'],
      [failure('PERMISSION_DENIED'), 'removed'], [async () => ({ ok: true }), 'left'],
      [failure('DAEMON_UNAVAILABLE'), 'left'], [async () => { throw Error('no response'); }, 'removed'],
    ]) {
      const result = await runChecks(A, async ({ step }) => {
        await step('recovery', () => verifyDenial(read, 'g', phase));
      });
      seen.push(result.checks.recovery);
    }
    assert.deepEqual(seen, ['FAIL', 'FAIL', 'FAIL', 'FAIL', 'FAIL', 'BLOCKED', 'BLOCKED']);
  });

  test('an end receipt does not replace the creator’s separate readback of the unchanged survivors', () => {
    const before = { ok: true, conversationId: 'g', createdBy: 'o', members: [{ memberId: 'o' }, { memberId: 'm' }] };
    const expected = expectedRoster(before, 'm');
    const after = { ...before, members: [{ memberId: 'o' }] };
    verifyReceipt({ ...after, entryId: 'end' }, 'g', expected);
    verifyRoster(after, 'g', 'o', expected);
    for (const change of [{ createdBy: 'm' }, { members: before.members }, { conversationId: 'next' }, { ok: false }]) {
      assert.throws(() => verifyRoster({ ...after, ...change }, 'g', 'o', expected));
    }
  });

  test('a private denial must name the original group for history, feed, link and post', async () => {
    for (const data of [undefined, {}, { conversationId: 'other' }, { conversationId: 'g', reason: 'removed' },
      { conversationId: 'g', extra: 'unexpected' }]) {
      const error = { code: 'CONVERSATION_NOT_FOUND', data };
      assert.equal(refusedAs(error, 'g', 'left'), false);
      await assert.rejects(() => verifyDenial(async () => { throw Error(JSON.stringify(error)); }, 'g', 'left'),
        assert.AssertionError);
    }
    assert.equal(refusedAs({ code: 'CONVERSATION_NOT_MEMBER', data: {
      conversationId: 'g', reason: 'removed', extra: true,
    } }, 'g', 'removed'), false);
  });
}
