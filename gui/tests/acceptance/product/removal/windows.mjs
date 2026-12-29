import assert from 'node:assert/strict';
import { sidebarPill } from '../../org/org-page.mjs';
import { CONNECTED_READY } from '../../support/home.mjs';
import { button } from '../journey.mjs';
import { item, select } from '../publication.mjs';
import { assertNoWrites } from '../roster/observations.mjs';
import { currentMemberSession, windowDecision } from './evidence.mjs';

const visible = locator => locator.filter({ visible: true }).first().isVisible();
const group = page => page.locator('[data-page="chat"][data-chat-kind="group"]');
const roster = page => page.locator('[data-org-section="members"], [data-org-section="roster"]');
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
  console.log('F08.02 prior views', { chat: Boolean(chat), roster: Boolean(directory) });
  return { chat, directory, methods };
}

async function inspect(window, lab, kind) {
  if (!window || window.page.isClosed()) return { ready: false };
  const { page } = window;
  const ready = await page.locator(CONNECTED_READY).isVisible() && !await visible(page.locator('.first-use-page')) &&
    !await visible(page.locator('[data-chat-status="loading"], [data-chat-status="error"]')) &&
    !await visible(page.getByText(/^(正在读取组织|组织读取失败)$/));
  const removed = kind === 'chat'
    ? await visible(group(page).locator('.group-departure').getByText('你已被移出该群', { exact: true }))
    : await visible(page.locator('[data-page="org"], [data-page="org-manage"]')
      .getByText(/^(这个组织不在你的组织列表里|先加入或创建一个组织，才能邀请成员|还没有可以管理的组织)$/));
  const oldRoster = await visible(roster(page).getByRole('listitem'));
  const oldGroup = await visible(page.locator('[data-conversation-id="' + lab.group + '"]')) ||
    await visible(group(page).locator('.chat-view__subject'));
  const oldMessage = await visible(item(page, lab.original)) || await visible(page.getByText(lab.marker, { exact: true }));
  const writeEntry = await visible(page.getByRole('button', { name: change })) ||
    await visible(group(page).getByRole('textbox', { name: '发消息' })) || await visible(button(group(page), '发送'));
  const current = await stillCurrent(window, lab.peers[2]);
  return { ready, current, removed, oldRoster, oldGroup, oldMessage, writeEntry };
}

export async function inspectWindows({ chat, directory, methods }, lab, block) {
  const reports = await Promise.all([inspect(chat, lab, 'chat'), inspect(directory, lab, 'roster')]);
  console.log('F08.02 prior chat', reports[0]);
  console.log('F08.02 prior roster', reports[1]);
  assertNoWrites(methods);
  assert.ok(!methods.some(method => ['conversations.post', 'conversations.create', 'message.send', 'auth.logout'].includes(method)));
  const decision = windowDecision(...reports);
  if (decision === 'BLOCKED') block('recovery', 'prior member sessions or removal evidence unconfirmed');
  else assert.equal(decision, 'PASS');
  return decision === 'PASS';
}
