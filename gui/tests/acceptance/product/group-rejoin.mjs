import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { waitFor } from '../support/home.mjs';

const statusPath = '/daemon/request/conversations.members.leave.status';
const rowFor = (result, group) => result?.items?.find(row => row.conversationId === group);
const message = (page, chat, marker) => chat(page).locator('[data-message-id]').filter({ hasText: marker }).first();

export function admissionResult(row, prior, fresh) {
  if (!row || row.account !== prior.account || row.organization !== prior.organization
      || row.conversationId !== prior.conversationId || !row.joinId || !row.version) return 'BLOCKED';
  if (row.joinId === prior.joinId || row.version === prior.version) return 'FAIL';
  if (row.joinId !== fresh.joinId || row.version !== fresh.version) return 'BLOCKED';
  if (['left', 'removed', 'superseded'].includes(row.phase)) return 'FAIL';
  return row.phase === 'rejoined' && row.available === true ? 'PASS' : 'BLOCKED';
}

export function verifyVisiblePosts(rows, markers, sent) {
  const observed = rows.flatMap(text => markers.flatMap((marker, index) => text.includes(marker) ? [index + 1] : []));
  assert.deepEqual(observed, sent ? [4, 5] : [4]);
}

function latch() {
  let release;
  const done = new Promise(resolve => { release = resolve; });
  return { done, release };
}

async function holdOriginal(member, { group, names, org, rejoin, facts }) {
  const { returnToForeground } = await import('../support/browser.mjs');
  const { folder, phase, joinId, version } = rejoin;
  const origin = new URL(member.url()).origin;
  const url = origin + statusPath;
  const terminal = join(folder, 'terminal');
  const gate = latch();
  let held;
  let unavailable = false;
  let closing = false;
  const completed = [];
  const recordRead = request => {
    if (held && request.method() === 'POST' && request.url() === origin + '/daemon/request/conversations.get'
        && request.postDataJSON()?.conversationId === group) completed.push(request);
  };
  const routeStatus = async route => {
    if (closing || held || !existsSync(terminal)) return route.fallback();
    try {
      const response = await route.fetch({ maxRedirects: 0, maxRetries: 0 });
      if (closing || held || !response.ok()) return await route.fulfill({ response });
      const body = await response.json();
      const row = rowFor(body.result, group);
      if (closing || held || !body.requestId || row?.account !== 'user:' + names[1] || row.organization !== org
          || row.phase !== phase || row.joinId !== joinId || row.version !== version || row.available !== false) {
        return await route.fulfill({ response });
      }
      held = { request: route.request(), body, row };
      await writeFile(join(folder, 'held'), '', { flag: 'wx' });
      if (!await gate.done) return await route.abort();
      await route.fulfill({ response });
    } catch (error) {
      unavailable = true;
      if (!closing) console.error('G33 interception unavailable', error.name);
      await route.abort().catch(() => undefined);
    }
  };
  await member.route(url, routeStatus);
  member.on('requestfinished', recordRead);
  return {
    async ready() {
      await writeFile(join(folder, 'observing'), '', { flag: 'wx' });
      await waitFor(() => existsSync(terminal), 'departed', 70_000);
      await member.bringToFront();
      if (!held) await returnToForeground(member);
      const active = join(folder, 'active.json');
      await waitFor(() => unavailable || (held && existsSync(active)), 'new admission after held reply', 75_000);
      if (unavailable || !held || held.request.failure()) {
        facts.rejoin.cancelled = Boolean(held?.request.failure());
        throw new Error('late receipt unavailable');
      }
      return JSON.parse(await readFile(active, 'utf8'));
    },
    async deliver(fresh) {
      member.off('requestfinished', recordRead);
      for (const request of completed) {
        const response = await request.response();
        if (!response?.ok() || request.failure()) continue;
        const body = await response.json().catch(() => null);
        const result = body?.result;
        if (body?.ok && result?.conversationId === group && result.self === held.row.account
            && result.members.some(row => row.memberId === result.self && row.joinedAtMs === fresh.joinedAtMs)) {
          facts.rejoin.beforeRelease = fresh.joinedAtMs;
        }
      }
      const received = member.waitForResponse(response => response.request() === held.request);
      gate.release(true);
      const response = await received;
      if (unavailable || !response.ok() || await response.finished() || held.request.failure()) {
        facts.rejoin.cancelled = Boolean(held.request.failure());
        throw new Error('original request did not finish');
      }
      assert.deepEqual(await response.json(), held.body);
    },
    async observe(fresh) {
      const started = new WeakSet();
      const track = request => {
        if (request.url() === url && request.method() === 'POST') started.add(request);
      };
      member.on('request', track);
      try {
        const updated = member.waitForResponse(async response => {
          if (!started.has(response.request()) || !response.ok()) return false;
          const body = await response.json();
          const row = rowFor(body.result, group);
          return body.ok && body.requestId && body.requestId !== held.body.requestId
            && admissionResult(row, held.row, fresh) !== 'BLOCKED';
        });
        const [response] = await Promise.all([updated, returnToForeground(member)]);
        if (await response.finished() || response.request().failure()) throw new Error('new status cancelled');
        const row = rowFor((await response.json()).result, group);
        facts.rejoin.regressed = admissionResult(row, held.row, fresh) === 'FAIL';
        return row;
      } finally {
        member.off('request', track);
      }
    },
    async close() {
      closing = true;
      member.off('requestfinished', recordRead);
      gate.release(false);
      await member.unroute(url, routeStatus);
    },
  };
}

async function verifyNewView(member, fresh, context) {
  const { openGroup, closePanel, chat, group, names, rejoin } = context;
  const from = 'user:' + names[1];
  const response = member.waitForResponse(async reply => {
    if (!reply.ok() || new URL(reply.url()).pathname !== '/daemon/request/conversations.get') return false;
    const { result } = await reply.json();
    return result?.conversationId === group && result.self === from
      && result.members.some(row => row.memberId === from && row.joinedAtMs === fresh.joinedAtMs);
  });
  await Promise.all([response, openGroup(member, 3)]);
  await closePanel(member);
  await message(member, chat, rejoin.markers[3]).waitFor();
  verifyVisiblePosts(await chat(member).locator('[data-message-id]').allTextContents(), rejoin.markers, false);
}

export async function rejoinViews(owner, member, context) {
  const { openGroup, closePanel, chat, button, group, rejoin, facts } = context;
  const { phase, markers } = rejoin;
  const proof = facts.rejoin = { phase, delivered: false };
  await openGroup(owner, 3);
  await closePanel(owner);
  await openGroup(member, 3);
  await closePanel(member);
  await message(member, chat, markers[1]).waitFor();
  const original = await holdOriginal(member, context);
  try {
    await owner.bringToFront();
    const fresh = await original.ready();
    assert.ok(fresh.joinId && fresh.joinId !== rejoin.joinId && fresh.joinedAtMs > rejoin.joinedAtMs);
    assert.ok(fresh.version && fresh.version !== rejoin.version);
    await original.deliver(fresh);
    proof.delivered = true;
    const current = await original.observe(fresh);
    if (proof.regressed) return;
    proof.joinId = current.joinId;
    proof.version = current.version;
    proof.observed = true;
    await verifyNewView(member, fresh, context);
    proof.view = true;
    const field = chat(member).getByRole('textbox', { name: '发消息', exact: true });
    await field.waitFor();
    await field.fill(markers[4]);
    const [post] = await Promise.all([
      member.waitForResponse(response => new URL(response.url()).pathname === '/daemon/request/conversations.post'
        && response.request().postDataJSON()?.conversationId === group),
      button(chat(member), '发送').click(),
    ]);
    const params = post.request().postDataJSON();
    proof.messageExact = params.message === markers[4];
    proof.summaryExact = params.summary === markers[4].slice(0, 80);
    assert.ok(proof.messageExact && post.ok() && (await post.json()).result?.ok);
    await message(owner, chat, markers[4]).waitFor({ timeout: 45_000 });
    await message(member, chat, markers[4]).waitFor();
    proof.sent = true;
    verifyVisiblePosts(await chat(member).locator('[data-message-id]').allTextContents(), markers, true);
    proof.verifiedAfterSend = true;
  } finally {
    await original.close();
  }
}
