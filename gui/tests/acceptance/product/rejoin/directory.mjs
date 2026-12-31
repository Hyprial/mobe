import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { lstat } from 'node:fs/promises';
import { join } from 'node:path';
import { waitFor } from '../../support/home.mjs';
import { assertAccess, assertPreview, validateLab } from '../roles/membership.mjs';
import { authoritative, call } from '../removal/rights.mjs';
import { failure, isOriginalSeat } from '../removal/evidence.mjs';
import { newSeat, refused, sameOperator, seat, uncertainListing } from './evidence.mjs';

const roster = (lab, actor) => call(actor, 'orgfs.members', { spaceId: lab.spaceId });
const account = actor => 'user:' + actor.account;

async function directory(path) {
  const stat = await lstat(path, { bigint: true });
  assert.ok(stat.isDirectory() && !stat.isSymbolicLink());
  return String(stat.dev) + '/' + String(stat.ino);
}

async function operator(page, target) {
  const login = await call(target, 'onboarding.status');
  const { epoch } = await call(target, 'ping');
  assert.ok(login.authenticated && login.deviceReady && !login.loginExpired && login.owner === target.account);
  return {
    account: login.owner, epoch, origin: new URL(page.url()).origin,
    home: await directory(join(target.root, 'home')), state: await directory(join(target.root, 'state')),
  };
}

async function observe(lab, actor) {
  const login = await call(actor, 'onboarding.status');
  const { orgs } = await call(actor, 'org.list');
  const { self } = await call(actor, 'org.network', { org: lab.org });
  const { spaces } = await call(actor, 'orgfs.spaces');
  const reply = await roster(lab, actor);
  const state = assertAccess(lab, actor, { login, orgs, self, spaces, roster: reply });
  return { name: state.name, rows: reply };
}

export async function original(page, lab) {
  validateLab(lab);
  const [owner, kept, target] = lab.peers;
  const before = await operator(page, target);
  const same = async () => assert.ok(sameOperator(before, await operator(page, target)));
  const params = { from: account(target), conversationId: lab.group };
  await waitFor(async () => {
    const { items } = await call(target, 'conversations.members.leave.status', params);
    return isOriginalSeat(items, { org: lab.org, id: lab.group, join: target.join }, target);
  }, 'verified initial group membership', 45_000);
  const initial = await observe(lab, owner);
  lab.name = initial.name;
  const old = seat(initial.rows, lab.spaceId, target);
  const control = seat(initial.rows, lab.spaceId, kept);
  assert.ok(old && control && old.uidRef !== control.uidRef);
  const replica = await observe(lab, target);
  assert.equal(replica.name, lab.name);
  assert.deepEqual(seat(replica.rows, lab.spaceId, target), old);
  const file = { spaceId: lab.spaceId, path: 'membership-' + randomUUID() + '.txt' };
  const write = text => call(owner, 'orgfs.write', { ...file, text });
  const read = () => call(target, 'orgfs.read', file).catch(failure);
  const first = randomUUID();
  const second = randomUUID();
  await write(first);
  await waitFor(async () => (await read()).text === first, 'original directory document', 35_000);
  return {
    same,
    async remove(block) {
      const request = { org: lab.org, user: account(target) };
      const preview = await call(owner, 'org.remove', request);
      assertPreview(lab, target, request, preview);
      assert.ok(preview.operationId);
      const receipt = await call(owner, 'org.remove', {
        ...request, confirmed: true, operationId: preview.operationId, deviceIds: preview.deviceIds,
      });
      if (receipt.phase !== 'complete' || receipt.membershipAction === 'preserved') {
        block('action', 'removal did not establish an ended seat');
        return false;
      }
      assert.ok(receipt.confirmed && receipt.operationId === preview.operationId &&
        receipt.user === request.user && receipt.org === lab.org && receipt.spaceId === lab.spaceId);
      if (!await authoritative(lab, (_, reason) => block('action', reason))) return false;
      await same();
      await write(second);
      assert.equal((await call(owner, 'orgfs.read', file)).text, second);
      console.log('F08.03 original seat absent from owner roster, new document version verified');
      return true;
    },
    async beforeJoin(block) {
      const answer = await read();
      assert.notEqual(answer.text, second);
      if (!refused(answer)) {
        block('recovery', 'no explicit refusal for the original directory while removed');
      }
    },
    async current(block) {
      await same();
      let uncertain = false;
      try {
        await waitFor(async () => {
          const a = await roster(lab, owner).catch(failure);
          const b = await roster(lab, target).catch(failure);
          uncertain = [a, b].some(reply => uncertainListing(reply, lab.spaceId, target));
          return newSeat(old, seat(a, lab.spaceId, target), seat(b, lab.spaceId, target));
        }, 'a fresh synchronized seat for the original member', 40_000);
      } catch (error) {
        if (!uncertain || !error.message.startsWith('timed out waiting for ')) throw error;
        block('outcome', 'no verifiable current identity on both organization rosters');
        return;
      }
      const authority = await observe(lab, owner);
      const member = await observe(lab, target);
      assert.equal(authority.name, lab.name);
      assert.equal(member.name, lab.name);
      assert.ok(newSeat(old, seat(authority.rows, lab.spaceId, target), seat(member.rows, lab.spaceId, target)));
      assert.deepEqual(seat(authority.rows, lab.spaceId, kept), control);
      assert.deepEqual(seat(member.rows, lab.spaceId, kept), control);
      await waitFor(async () => (await read()).text === second, 'new version through the original member directory', 35_000);
      console.log('F08.03 new seat and original role verified, same directory reads fresh content');
    },
  };
}
