import assert from 'node:assert/strict';
import { sidebarPill } from '../../org/org-page.mjs';
import { CONNECTED_READY } from '../../support/home.mjs';
import { button } from '../journey.mjs';
import { item, select } from '../publication.mjs';
import { assertNoWrites } from '../roster/observations.mjs';
import { currentMemberSession, focusedRosterRead, foregroundChanged, observeWindows, organizationSignals, originalRosterRead, rosterDenial, windowDecision } from './evidence.mjs';

const visible = locator => locator.filter({ visible: true }).first().isVisible();
const group = page => page.locator('[data-page="chat"][data-chat-kind="group"]');
const roster = page => page.locator('[data-org-section="members"], [data-org-section="roster"]');
const departure = page => group(page).locator('.group-departure').getByText('你已被移出该群', { exact: true });
const denied = {
  MEMBER_REVOKED: '管理设备未接受当前成员资格。请联系组织所有者核对成员状态。',
  ORG_ACTION_NOT_AUTHORIZED: '你已无权查看这个组织。请联系组织所有者核对成员状态。',
};
const change = /编辑组织|邀请成员|新增成员|添加成员|移出组织|移除成员|变更归属|更换归属|确认移除|确认添加|发消息/;

async function originalWindow(page, session) {
  const { ok, driver, phase, principal, view, generation } = session ?? {};
  const original = await page.evaluateHandle(() => document);
  return { page, original, origin: new URL(page.url()).origin, session: { ok, driver, phase, principal, view, generation } };
}

async function stillCurrent({ page, original, origin, session }, target) {
  try {
    if (new URL(page.url()).origin !== origin || !await original.evaluate(node => node === document)) return false;
    if (!session.view || !session.generation) return false;
    const response = await page.request.post(origin + '/daemon/session/status', {
      data: {}, maxRedirects: 0, timeout: 5000,
      headers: { origin, 'x-mobe-view': session.view, 'x-mobe-generation': session.generation },
    });
    return response.ok() && currentMemberSession(target, session, await response.json());
  } catch {
    return false;
  }
}

async function openRoster(page, lab) {
  assert.ok(!new URL(page.url()).hash);
  const endpoint = new URL('/daemon/session', page.url()).href;
  const [view, response] = await Promise.all([
    page.waitForEvent('popup'),
    page.context().waitForEvent('response', {
      predicate: reply => reply.url() === endpoint && reply.frame().page() !== page,
      timeout: 8500,
    }),
    page.evaluate(() => { window.open(window.location.href, '_blank'); }),
  ]);
  assert.ok(response.ok() && response.frame().page() === view);
  view.setDefaultTimeout(8500);
  await view.waitForURL(page.url());
  await view.locator(CONNECTED_READY).waitFor();
  await sidebarPill(view).filter({ hasText: lab.name }).click();
  const picker = view.getByRole('group', { name: '切换组织', exact: true });
  const row = picker.locator('li[data-org="' + lab.org + '"]');
  await row.locator('button[aria-current="true"]').getByText(/^成员/).waitFor();
  const inspect = row.getByRole('button', { name: /^查看(?:$|[ ·])/ });
  await (await inspect.isVisible() ? inspect : button(row, '组织名册 · ' + lab.name)).click();
  await view.getByRole('heading', { name: lab.name, exact: true }).waitFor();
  const rows = roster(view).getByRole('listitem');
  for (const peer of lab.peers) {
    const member = rows.filter({ has: view.getByText(peer.account, { exact: true }) });
    const role = peer.role === 'owner' ? '所有者' : '成员';
    await member.getByText(role + (peer === lab.peers[2] ? ' · 我' : ''), { exact: true }).waitFor();
  }
  assert.equal(await rows.count(), lab.peers.length);
  return originalWindow(view, await response.json());
}

export async function openWindows(page, initialSession, lab, check) {
  const methods = [];
  page.context().on('request', request => {
    if (request.method() === 'POST') methods.push(new URL(request.url()).pathname.split('/').at(-1));
  });
  let chat;
  await check('action', async () => {
    await select(page, lab.group);
    await item(page, lab.original).getByText(lab.marker, { exact: true }).first().waitFor();
    await group(page).locator('.chat-view__subject').waitFor();
    chat = await originalWindow(page, await initialSession);
  });
  let directory;
  await check('action', async () => { directory = await openRoster(page, lab); });
  if (chat && directory) {
    for (const tab of [chat.page, directory.page]) {
      const session = await tab.context().newCDPSession(tab);
      await session.send('Emulation.setFocusEmulationEnabled', { enabled: false });
    }
  }
  console.log('F08.02 prior views', { chat: Boolean(chat), roster: Boolean(directory) });
  return { chat, directory, methods };
}

async function waitVisible(locator) {
  try {
    await locator.first().waitFor({ state: 'visible', timeout: 8500 });
    return true;
  } catch (error) {
    if (error.name === 'TimeoutError') return false;
    throw error;
  }
}

async function observeRoster(window, lab) {
  const { page } = window;
  const { requests } = window;
  const focus = await page.evaluateHandle(() => {
    const record = { at: null };
    window.addEventListener('focus', event => {
      if (event.isTrusted && event.target === window && document.hasFocus()) {
        record.at = performance.timeOrigin + event.timeStamp;
      }
    }, { once: true, capture: true });
    return record;
  });
  try {
    const [response] = await Promise.all([
      page.waitForResponse(reply => requests.has(reply.request()), { timeout: 8500 }),
      page.bringToFront(),
    ]);
    const body = await response.json();
    const code = rosterDenial(lab, body);
    const verified = organizationSignals(lab, [], body?.result).verifiedIdentity;
    if (!code) return { removed: false, verified };
    const area = page.locator('[data-page="org"] [data-org-section="members"], [data-page="org-manage"]');
    const message = await waitVisible(area.getByText(denied[code], { exact: true }));
    const fresh = focusedRosterRead(requests, response.request(), await focus.evaluate(record => record.at));
    console.log('F08.02 single targeted read after focus', fresh);
    return { removed: message && fresh, verified };
  } catch (error) {
    if (error.name === 'TimeoutError' || error instanceof SyntaxError) return { removed: false, verified: false };
    throw error;
  } finally {
    await focus.dispose();
  }
}

async function inspect(window, lab, kind) {
  if (!window || window.page.isClosed()) return { ready: false };
  const { page } = window;
  let removed;
  let verified = false;
  if (kind === 'chat') {
    await page.bringToFront();
    removed = await waitVisible(departure(page));
  } else {
    ({ removed, verified } = await observeRoster(window, lab));
  }
  const focused = await page.evaluate(() => document.visibilityState === 'visible' && document.hasFocus());
  const ready = await page.locator(CONNECTED_READY).isVisible() && !await visible(page.locator('.first-use-page')) &&
    !await visible(page.locator('[data-chat-status="loading"], [data-chat-status="error"]')) &&
    !await visible(page.getByText(/^(正在读取组织|组织读取失败)$/));
  const oldRoster = verified || await visible(roster(page).getByRole('listitem')) ||
    (await Promise.all(lab.peers.map(peer => visible(roster(page).getByText(peer.account, { exact: true }))))).some(Boolean);
  const oldGroup = await visible(page.locator('[data-conversation-id="' + lab.group + '"]')) ||
    await visible(group(page).locator('.chat-view__subject'));
  const oldMessage = await visible(item(page, lab.original)) || await visible(page.getByText(lab.marker, { exact: true }));
  const writeEntry = await visible(page.getByRole('button', { name: change })) ||
    await visible(group(page).getByRole('textbox', { name: '发消息' })) || await visible(button(group(page), '发送'));
  const current = await stillCurrent(window, lab.peers[2]);
  return { ready, focused, current, removed, oldRoster, oldGroup, oldMessage, writeEntry };
}

export async function inspectWindows({ chat, directory, methods }, lab, block) {
  const focus = view => view?.page.evaluate(() => document.hasFocus()).catch(() => undefined);
  const foreground = async () => ({ chat: await focus(chat), roster: await focus(directory) });
  const { reports, error } = await observeWindows(() => inspect(chat, lab, 'chat'), async () => {
    if (!directory || directory.page.isClosed()) return { ready: false };
    const requests = new Set();
    const listen = request => {
      if (originalRosterRead(request, directory, lab.spaceId)) requests.add(request);
    };
    directory.page.on('request', listen);
    try {
      const before = await foreground();
      const report = await inspect({ ...directory, requests }, lab, 'roster');
      const changed = foregroundChanged(before, await foreground());
      console.log('F08.02 foreground changed', changed, 'roster reads', requests.size);
      return { ...report, focused: report.focused && changed, removed: report.removed && requests.size === 1 };
    } finally {
      directory.page.off('request', listen);
    }
  });
  console.log('F08.02 prior chat', reports[0]);
  console.log('F08.02 prior roster', reports[1]);
  assertNoWrites(methods);
  assert.ok(!methods.some(method => ['conversations.post', 'conversations.create', 'message.send', 'auth.logout'].includes(method)));
  const decision = windowDecision(...reports);
  if (decision === 'FAIL') assert.fail('previous member data or write entry remained visible');
  if (error) throw error;
  if (decision === 'BLOCKED') block('recovery', 'prior member sessions or removal evidence unconfirmed');
  return decision === 'PASS';
}
