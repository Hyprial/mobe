/** #3181. Resolve only the assigned device-lab directory. Never copy identity material or a peer receipt. */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { lstat, readdir, readFile, realpath, writeFile } from 'node:fs/promises';
import { isAbsolute, join } from 'node:path';
import { launchBrowser } from '../support/browser.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { delay, MOBE } from '../support/home.mjs';
import { inBrowser } from './journey.mjs';

const phases = ['action', 'outcome', 'recovery'];
const markerPattern = /^mobe-pair-[0-9a-f]{32}$/;
const nonempty = value => typeof value === 'string' && value.length > 0 && value.trim() === value;
class Missing extends Error {}

export function requireLab(condition, reason = 'not-observed') {
  if (!condition) throw new Missing(reason);
}

function validatePair(pair) {
  requireLab(pair && nonempty(pair.session) && ['A', 'B'].includes(pair.role) && /^[a-f0-9]{64}$/.test(pair.session), 'device');
  requireLab(pair.role === 'A' ? nonempty(pair.marker) && markerPattern.test(pair.marker) : !Object.hasOwn(pair, 'marker'));
}

async function privateNode(path, type, reason) {
  const info = await lstat(path).catch(() => null);
  requireLab(info?.[type]() && info.uid === process.getuid() && (info.mode & 0o077) === 0, reason);
  return info;
}

async function manifest(folder, reason) {
  const file = join(folder, 'scope.json');
  const info = await privateNode(file, 'isFile', reason);
  requireLab(info.nlink === 1 && info.size <= 16384, reason);
  return JSON.parse(await readFile(file, 'utf8'));
}

export async function readScope(work, pair, root = process.env.MOBE_PRODUCT_DEVICE_ROOT) {
  validatePair(pair);
  requireLab(work && isAbsolute(work) && root && isAbsolute(root), 'device');
  let folder = await realpath(work);
  for (const segment of ['device-lab', pair.session, pair.role]) {
    folder = join(folder, segment);
    await privateNode(folder, 'isDirectory', 'device');
  }
  const scope = await manifest(folder, 'groups');
  const { org, groups, labId, role, session } = scope;
  requireLab(role === pair.role && session === pair.session && Object.keys(scope).length === 5, 'device');
  requireLab(nonempty(labId) && /^[a-f0-9]{24}$/.test(labId) &&
    root === join(await realpath('/tmp'), 'mobe-lab-' + labId), 'device');
  await privateNode(root, 'isDirectory', 'device');
  requireLab(nonempty(org) && Array.isArray(groups) && groups.length === 2 &&
    new Set(groups).size === 2 && groups.every(id => nonempty(id) && /^[a-zA-Z0-9.:_-]+$/.test(id)), 'groups');
  const names = (await readdir(root)).sort();
  requireLab(names.includes('member') && names.length === (role === 'A' ? 2 : 1) &&
    (role === 'B' || names.includes('sender')), 'sender');
  return { org, groups, role, session, root };
}

export async function actorPaths(scope, name) {
  const reason = name === 'member' ? 'account' : 'sender';
  requireLab(name === 'member' || (name === 'sender' && scope.role === 'A'), reason);
  const root = join(scope.root, name);
  await privateNode(root, 'isDirectory', reason);
  const receipt = await manifest(root, reason);
  requireLab(receipt.session === scope.session && receipt.role === scope.role &&
    receipt.actor === name && Object.keys(receipt).length === 3, reason);
  await privateNode(join(root, 'home'), 'isDirectory', reason);
  await privateNode(join(root, 'state'), 'isDirectory', reason);
  await privateNode(join(root, 'state', 'daemon.sock'), 'isSocket', reason);
  return root;
}

export function spaceProof({ pair, org, groups, homeId }, role = pair.role) {
  const data = JSON.stringify([pair.session, role, org, groups, homeId]);
  return 'space ' + role + ' ' + createHash('sha256').update(data).digest('hex');
}

export function sameSpace(lab, received) {
  return received === spaceProof(lab, lab.pair.role === 'A' ? 'B' : 'A');
}

export function correlate(pair, identity, observed) {
  validatePair(pair);
  requireLab(nonempty(identity.account) && nonempty(identity.device), 'account');
  requireLab(nonempty(observed) && markerPattern.test(observed) &&
    (pair.role === 'B' || observed === pair.marker));
  const { session, role } = pair;
  const digest = (field, value) => createHash('sha256').update([session, field, value].join('\0')).digest('hex');
  return { session, role, account: digest('account', identity.account), device: digest('device', identity.device),
    observation: digest('observation', observed) };
}

export async function runChecks(request, run) {
  const checks = { action: 'BLOCKED', outcome: 'BLOCKED', recovery: 'BLOCKED' };
  let evidence;
  let blocked = 'not-observed';
  const step = async (name, verify) => {
    assert.ok(phases.includes(name));
    try {
      await verify();
      if (checks[name] !== 'FAIL') checks[name] = 'PASS';
    } catch (error) {
      if (error instanceof assert.AssertionError || error?.name === 'TimeoutError' ||
          error?.message?.startsWith('timed out waiting for ')) checks[name] = 'FAIL';
      else throw error;
    }
  };
  try {
    await run({ step, observe: (actor, marker) => { evidence = correlate(request, actor, marker); } });
  } catch (error) {
    if (error instanceof Missing) blocked = error.message;
    else blocked = 'relay';
    if (Object.values(checks).every(value => value === 'PASS')) checks.recovery = 'BLOCKED';
  }
  if (!evidence) {
    for (const phase of phases) if (checks[phase] === 'PASS') checks[phase] = 'BLOCKED';
  }
  if (Object.values(checks).includes('BLOCKED')) evidence = undefined;
  return { checks, pair: evidence ?? { session: request.session, role: request.role, blocked } };
}

async function actor(scope, name) {
  const root = await actorPaths(scope, name);
  const socket = join(root, 'state', 'daemon.sock');
  const ipc = (method, params = {}) => ipcCall(socket, method, params);
  const login = await ipc('onboarding.status');
  requireLab(login.authenticated && login.deviceReady && !login.loginExpired && nonempty(login.owner), 'account');
  const account = login.owner;
  const live = await ipc('org.network', { org: scope.org });
  requireLab(live.self?.owner === account && nonempty(live.self.deviceId), 'device');
  const current = (await ipc('org.list')).orgs.filter(row => row.current === true);
  requireLab(current.length === 1 && current[0].org === scope.org, 'groups');
  const from = 'user:' + account;
  const call = (method, params = {}) => ipc(method, { ...params, from });
  return { root, socket, ipc, call, from, account, device: live.self.deviceId };
}

export async function admission(actor, org, conversationId) {
  const { items } = await actor.call('conversations.members.leave.status', { conversationId });
  requireLab(items.length === 1 && items[0].organization === org && items[0].account === actor.from &&
    items[0].conversationId === conversationId && items[0].phase === 'member' && items[0].available === true, 'groups');
  return items[0];
}

export async function history(actor, conversationId) {
  const { entries } = await actor.call('conversations.history', { conversationId, mode: 'tail', limit: 50 });
  return entries.filter(entry => entry.messageClass !== 'system');
}

export async function personal(member) {
  const { spaces } = await member.ipc('orgfs.spaces');
  const homes = spaces.filter(row => row.name === 'mobe-home' && row.owner === member.from);
  const [spaceId] = homes.map(row => row.space_id).sort();
  requireLab(nonempty(spaceId), 'account');
  const { members } = await member.ipc('orgfs.members', { spaceId });
  requireLab(members.length === 1 && members[0].user === member.from && members[0].space_id === spaceId, 'account');
  return spaceId;
}

async function prepare(scope, pair) {
  const member = await actor(scope, 'member');
  const homeId = await personal(member);
  const sender = pair.role === 'A' ? await actor(scope, 'sender') : null;
  if (sender) requireLab(sender.account !== member.account && sender.device !== member.device, 'sender');
  const admissions = [];
  let creator;
  for (const conversationId of scope.groups) {
    const view = await member.call('conversations.get', { conversationId });
    creator ??= view.createdBy;
    requireLab(nonempty(creator) && creator !== member.from && !view.canManageMembers, 'groups');
    for (const who of sender ? [sender, member] : [member]) {
      const row = who === member ? view : await who.call('conversations.get', { conversationId });
      const users = row.members.filter(item => item.kind === 'user');
      requireLab(row.kind === 'group' && row.self === who.from && row.conversationId === conversationId &&
        row.groupId === conversationId && row.createdBy === creator && users.length === 2 &&
        users.some(item => item.memberId === creator && item.manager === true) &&
        users.some(item => item.memberId === member.from && item.manager === false), 'groups');
    }
    if (sender) requireLab(creator === sender.from && (await history(sender, conversationId)).length === 0, 'groups');
    admissions.push(await admission(member, scope.org, conversationId));
  }
  return { member, sender, creator, homeId, admissions, groups: scope.groups, org: scope.org };
}

export async function until(read, complete, timeout = 65000) {
  const end = Date.now() + timeout;
  let last;
  do {
    last = await read();
    if (complete(last)) return last;
    await delay(650);
  } while (Date.now() < end);
  return last;
}

export async function pairedProduct(code, exercise, beforeOpen) {
  const { token, sha, batch, cases, pair } = JSON.parse(process.env.MOBE_PRODUCT_REQUEST);
  assert.deepEqual(cases, { [code]: phases });
  assert.equal(process.env.MOBE_BIN, MOBE);
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  assert.equal(process.env.MOBE_DAEMON_AUTOSTART, '0');
  const result = await runChecks(pair, async tools => {
    const scope = await readScope(process.env.MOBE_PRODUCT_PACKAGES, pair);
    const lab = await prepare(scope, pair);
    const setup = beforeOpen ? await beforeOpen({ ...lab, pair }) : undefined;
    const browser = await launchBrowser();
    try {
      await inBrowser({ ...lab.member, browser, visit: session => exercise({ ...tools, ...lab, session, pair, setup }) });
    } finally {
      await browser.close();
    }
  });
  await writeFile(process.env.MOBE_PRODUCT_RESULTS, JSON.stringify({
    token, sha, batch, results: { [code]: result.checks }, pair: result.pair,
  }), { flag: 'wx', mode: 0o600 });
}
