import assert from 'node:assert/strict';
import { join } from 'node:path';
import { openOrgDialog } from '../../org/org-page.mjs';
import { launchBrowser } from '../../support/browser.mjs';
import { ipcCall } from '../../support/daemon.mjs';
import { waitFor } from '../../support/home.mjs';
import { button, inBrowser, product } from '../journey.mjs';
import { assertNoWrites, targetsRoster } from '../roster/observations.mjs';
import { confirmedMembership, matchesRoster, permittedAttempt, readOnly, receiptAction, verified } from './evidence.mjs';

const socket = root => join(root, 'state', 'daemon.sock');
const membership = (root, target) => ipcCall(socket(root), 'orgfs.members', { spaceId: target.spaceId });

async function admitted(ipc, target) {
  const login = await ipc('onboarding.status');
  const list = (await ipc('org.list')).orgs;
  if (!list.some(row => row.org === target.org)) return false;
  const { self } = await ipc('org.network', { org: target.org });
  const authority = await membership(target.ownerRoot, target);
  const local = await membership(target.root, target);
  return verified({ login, list, self, authority, local }, target);
}

async function interruptSuccess(page, url, state, target) {
  const session = await page.context().newCDPSession(page);
  session.on('Fetch.requestPaused', async event => {
    const { requestId, request } = event;
    try {
      if (request.method === 'POST' && request.url === url && state.busy) {
        const response = await session.send('Fetch.getResponseBody', { requestId });
        const action = receiptAction(event, response, target);
        state.busy = false;
        if (action === 'drop') {
          state.lost = true;
          await session.send('Fetch.failRequest', { requestId, errorReason: 'ConnectionReset' });
          state.last = state.current;
          return;
        }
        state.pending = action === 'pending';
        state.rejected = !state.pending;
      }
    } catch {
      state.unavailableTransport = true;
    }
    try {
      await session.send('Fetch.continueRequest', { requestId });
    } catch {
      state.unavailableTransport = true;
    }
  });
  await session.send('Fetch.enable', { patterns: [{ urlPattern: url, requestStage: 'Response' }] });
}

async function loseReceipt({ page, methods }, target) {
  const path = name => new URL('/daemon/request/' + name, page.url()).href;
  const roster = path('orgfs.members');
  const state = { attempts: 0, lost: false, pending: false, busy: false, repeated: false, unavailable: true };
  const failed = new Set();
  const blocked = new Set();
  page.on('requestfailed', request => failed.add(request));
  await page.route(roster, route => {
    const request = route.request();
    if (state.lost && state.unavailable && targetsRoster(request, roster, target.spaceId)) {
      blocked.add(request);
      return route.abort('connectionfailed');
    }
    return route.continue();
  });
  const start = methods.length;
  const joinUrl = path('org.join');
  await interruptSuccess(page, joinUrl, state, target);
  await page.route(joinUrl, route => {
    const request = route.request();
    if (request.method() !== 'POST') return route.continue();
    if (!permittedAttempt(state, request.postDataJSON(), target.link)) {
      state.repeated = true;
      return route.abort('blockedbyclient');
    }
    state.current = request;
    state.busy = true;
    state.pending = false;
    state.attempts++;
    return route.continue();
  });
  return {
    async receipt(block) {
      const label = 'target response lost after successful admission';
      try {
        await waitFor(() => failed.has(state.last) || state.repeated || state.unavailableTransport || state.rejected,
          label, 115_000);
      } catch (error) {
        if (error.message !== 'timed out waiting for ' + label) throw error;
        return block('action', 'a final receipt was not observed');
      }
      if (state.unavailableTransport) return block('action', 'transport or decoding failed before a verifiable response');
      assert.ok(state.lost && failed.has(state.last) && !state.rejected);
      return true;
    },
    noRepeat() {
      const observed = methods.slice(start);
      assert.equal(state.repeated, false);
      assert.equal(observed.filter(name => name === 'org.join').length, state.attempts);
      const rest = observed.filter(name => name !== 'org.join');
      assert.ok(readOnly(rest));
      assertNoWrites(rest);
    },
    async read(control, offline) {
      await control.waitFor();
      state.unavailable = offline;
      const [request] = await Promise.all([
        page.waitForRequest(candidate => targetsRoster(candidate, roster, target.spaceId)),
        control.click(),
      ]);
      if (offline) {
        await waitFor(() => blocked.has(request) && failed.has(request), 'target roster read failed', 10_000);
        return;
      }
      const response = await request.response();
      assert.ok(response?.ok());
      const body = await response.json();
      assert.ok(body.ok && matchesRoster(body.result, target));
    },
  };
}

async function run(session, target, { check, block }) {
  const { page, ipc } = session;
  const initial = (await ipc('org.list')).orgs;
  assert.ok(initial.some(row => row.current && row.org === target.existing) && !initial.some(row => row.org === target.org));
  const original = await membership(target.ownerRoot, target);
  assert.ok(!original.identityError && original.members.length === 1 && original.members[0].user === 'user:' + target.owner);
  const dialog = await openOrgDialog(page);
  await dialog.getByRole('tab', { name: '用邀请链接加入', exact: true }).click();
  await dialog.getByLabel('邀请码或邀请链接').fill(target.link);
  const observer = await loseReceipt(session, target);
  let dropped;
  const sent = await check('action', async () => {
    await button(dialog, '加入组织').click();
    dropped = await observer.receipt(block);
    observer.noRepeat();
  });
  if (!sent || !dropped) return;
  let baseline = false;
  const consistent = await check('outcome', async () => {
    const label = 'two independent matching rosters with the current device';
    try {
      await waitFor(() => admitted(ipc, target), label, 45_000);
      baseline = true;
    } catch (error) {
      if (error.message === 'timed out waiting for ' + label || error instanceof assert.AssertionError) throw error;
      block('outcome', 'independent membership probe unavailable');
      return;
    }
    observer.noRepeat();
  });
  if (!consistent || !baseline) return;
  console.log('F06.06 final receipt dropped, both rosters confirmed admission');
  const pending = /^(?:待核实|加入结果未知|尚未核实)(?:[，。]|$)/;
  const confirmed = /^(?:已加入(?:组织)?|已核实所选组织的当前成员资格)(?:[，。]|$)/;
  const menu = page.getByRole('group', { name: '切换组织', exact: true });
  const targetRow = menu.locator('li[data-org="' + target.org + '"]');
  const verify = button(targetRow, '核实名册');
  const existing = button(targetRow, '查看 ' + target.name);
  const overview = page.locator('[data-page="org"]');
  let view = targetRow;
  let retry = verify;
  const attempted = await check('outcome', async () => {
    await dialog.getByText(pending).first().waitFor();
    console.log('F06.06 receipt uncertainty visible before rereading the organization list');
    await button(dialog, '核对组织列表').click();
    await menu.waitFor();
    await targetRow.getByText(target.name, { exact: true }).waitFor();
    const direct = await verify.isVisible();
    console.log('F06.06 target row controls', direct, await existing.isVisible());
    if (!direct) {
      view = overview;
      retry = button(overview, '重新读取');
    }
    await observer.read(direct ? verify : existing, true);
    console.log('F06.06 observed failed read of selected roster');
  });
  await check('outcome', async () => observer.noRepeat());
  if (!attempted) return block('recovery', 'no verified failed roster read in the pending state');
  await check('outcome', async () => assert.ok(view === targetRow, 'the menu must offer 核实名册'));
  await check('outcome', async () => {
    await view.getByText(pending).first().waitFor();
    assert.equal(await view.getByText(confirmed).count(), 0);
    observer.noRepeat();
  });
  await check('recovery', async () => {
    assert.ok(await view.getByText(pending).first().isVisible());
    assert.equal(await view.getByText(confirmed).count(), 0);
  });
  await check('recovery', async () => {
    if (view === overview && !await retry.isVisible()) {
      await page.locator('.app-sidebar').getByRole('button', { name: '当前组织，点击切换' }).click();
      await targetRow.getByText(target.name, { exact: true }).waitFor();
      retry = existing;
    }
    await observer.read(retry, false);
    console.log('F06.06 same target and both accounts verified on reread');
    assert.ok(await admitted(ipc, target));
    await view.getByText(confirmedMembership).waitFor();
    assert.equal(await view.getByText(/^已加入(?:组织)?(?:[，。]|$)/).count(), 0);
    assert.equal(await view.getByText(pending).count(), 0);
    observer.noRepeat();
  });
  await check('recovery', async () => observer.noRepeat());
}

await product('F06.06', async steps => {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  const chunks = [];
  for await (const chunk of process.stdin) chunks.push(chunk);
  const target = JSON.parse(Buffer.concat(chunks).toString());
  const browser = await launchBrowser();
  try {
    await inBrowser({ browser, root: target.root, socket: socket(target.root), visit: session => run(session, target, steps) });
  } finally {
    await browser.close();
  }
}).catch(error => {
  const frame = error.stack?.match(/receipt\.mjs:\d+:\d+/)?.[0];
  console.error('F06.06 runner', error.name, frame);
  process.exitCode = 2;
});
