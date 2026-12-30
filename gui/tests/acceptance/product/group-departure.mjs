import assert from 'node:assert/strict';
import { openContacts } from '../support/browser.mjs';
import { secondWindow, verifyOldWindow } from './group-old-window.mjs';

const leavePath = '/daemon/request/conversations.members.leave';
const textbox = scope => scope.getByRole('textbox', { name: '发消息', exact: true });
const message = (view, text) => view.locator('[data-message-id]').filter({ hasText: text }).first();

function departureWrites(page) {
  const writes = [];
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (path === leavePath || path === leavePath + '.cancel') writes.push(request);
  });
  return writes;
}

async function confirmIdentity(panel, button, page, title, org, account) {
  await button(panel(page), '退出群聊').click();
  const dialog = page.getByRole('dialog', { name: '退出群聊？' });
  await dialog.waitFor();
  await dialog.getByText(title, { exact: true }).waitFor();
  await dialog.getByText('协作测试', { exact: true }).or(dialog.getByText(org, { exact: true })).first().waitFor();
  await dialog.getByText('user:' + account, { exact: true }).waitFor();
  await dialog.getByText(/退出后无法继续查看和发送群消息.*仍保留组织与私聊/).waitFor();
  await dialog.getByText(/本机会先停止访问.*其他设备可能仍在群里/).waitFor();
  return dialog;
}

async function checkEntry(owner, member, { panel, button, roster, openGroup, verify }) {
  await verify('G26', 'action', async () => {
    await openGroup(member, 3);
    const leave = button(panel(member), '退出群聊');
    await leave.waitFor();
    assert.ok(await leave.isEnabled());
    const controls = panel(member).locator('.chat-panel__content');
    assert.equal(await controls.locator(':scope > :last-child').and(leave).count(), 1);
    assert.equal(await roster(member).getByRole('button', { name: '退出群聊' }).count(), 0);
    const listBounds = await roster(member).boundingBox();
    const leaveBounds = await leave.boundingBox();
    assert.ok(listBounds && leaveBounds && leaveBounds.y >= listBounds.y + listBounds.height - 1);
  });
  await verify('G26', 'outcome', async () => {
    await openGroup(owner, 3);
    await button(panel(owner), '管理成员').waitFor();
    assert.equal(await button(panel(owner), '退出群聊').count(), 0);
  });
}

async function checkCancel(owner, member, context) {
  const { chat, group, panel, button, names, members, closePanel, verify, title, org, withoutGroup } = context;
  const writes = departureWrites(member);
  const prompt = () => confirmIdentity(panel, button, member, title, org, names[1]);
  const marker = '取消退出后仍可发言-' + group;
  await verify('G27', 'action', async () => {
    await member.bringToFront();
    const dialog = await prompt();
    await button(dialog, '取消').click();
    await dialog.waitFor({ state: 'hidden' });
    await members(member, 3);
    assert.equal(writes.length, 0);
  });
  await verify('G27', 'outcome', async () => {
    await closePanel(member);
    await textbox(chat(member)).fill(marker);
    await button(chat(member), '发送').click();
    await message(chat(member), marker).waitFor();
    await message(chat(owner), marker).waitFor({ timeout: 45_000 });
    await members(owner, 3);
    await members(member, 3);
    assert.equal(writes.length, 0);
  });
  await verify('G27', 'recovery', async () => {
    const stale = await prompt();
    await owner.bringToFront();
    await button(panel(owner), '管理成员').click();
    await button(panel(owner), '移除 ' + names[1]).click();
    const confirmation = owner.getByRole('dialog');
    await confirmation.getByText('@' + names[1], { exact: true }).waitFor();
    await button(confirmation, '确认移除').click();
    await members(owner, 2);
    await member.bringToFront();
    await withoutGroup(member).waitFor({ timeout: 60_000 });
    await stale.waitFor({ state: 'hidden' });
    assert.equal(await button(member, '确认退出').count(), 0);
    assert.equal(writes.length, 0);
  });
}

async function checkOnline(owner, member, old, context) {
  const { chat, group, panel, button, names, members, closePanel, verify, title, org, withoutGroup, openGroup, facts } = context;
  const writes = departureWrites(member);
  const oldWrites = departureWrites(old);
  const draft = '退出前未发-' + group;
  const probe = '退出后旧窗口-' + group;
  const direct = '退出后仍可私聊-' + group;
  const oldBox = textbox(chat(old));
  await verify('G28', 'action', async () => {
    await openGroup(old, 3);
    await closePanel(old);
    await oldBox.fill(draft);
    await member.bringToFront();
    const dialog = await confirmIdentity(panel, button, member, title, org, names[1]);
    assert.equal(writes.length, 0);
    const [request] = await Promise.all([
      member.waitForRequest(r => new URL(r.url()).pathname === leavePath),
      button(dialog, '确认退出').click(),
    ]);
    const { conversationId, joinId, version } = request.postDataJSON();
    assert.equal(conversationId, group);
    assert.ok(joinId && version);
    facts.departure = { joinId, version };
  });
  await verify('G28', 'outcome', async () => {
    await withoutGroup(member).waitFor({ timeout: 60_000 });
    await owner.bringToFront();
    await closePanel(owner);
    await members(owner, 2);
    assert.equal(writes.length, 1);
  });
  await verify('G28', 'recovery', async () => {
    await old.bringToFront();
    await verifyOldWindow(old, oldBox, group, { departed: true, probe, draft });
    for (const [page, target] of [[owner, names[1]], [member, names[0]]]) {
      await page.bringToFront();
      await closePanel(page);
      await openContacts(page);
      await button(page.locator('[data-contacts-group="members"]'), '给 ' + target + ' 发消息').click();
      await textbox(chat(page)).waitFor();
    }
    await textbox(chat(member)).fill(direct);
    await button(chat(member), '发送').click();
    await message(chat(owner), direct).waitFor({ timeout: 45_000 });
    await withoutGroup(member).waitFor();
    assert.equal(writes.length, 1);
    assert.equal(oldWrites.length, 0);
  });
}

export async function departureViews(owner, member, context) {
  const { cases, openGroup } = context;
  if (cases.G26) await checkEntry(owner, member, context);
  else {
    await openGroup(owner, 3);
    await openGroup(member, 3);
  }
  if (cases.G27) await checkCancel(owner, member, context);
  if (cases.G28) {
    const old = await secondWindow(member, context);
    try {
      await checkOnline(owner, member, old, context);
    } finally {
      await old.close();
    }
  }
}
