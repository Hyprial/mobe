import assert from 'node:assert/strict';
import test from 'node:test';
import { chatPage, launchBrowser, openContacts, openTargetChat, recentConversation } from '../support/browser.mjs';
import { startActualGui, stopChild, terminateGuiAndCheck } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { CONNECTED_READY, OWNER, driverEnabled, withRoot } from '../support/home.mjs';

const methods = [
  'avatar.list', 'avatar.set', 'avatar.image.read', 'avatar.image.upload.begin',
  'avatar.image.upload.append', 'avatar.image.upload.commit',
  'user.device.list', 'daemon.restart', 'autoupdate.history',
  'agent.library.list', 'conversations.find',
  'conversations.title.set',
];

async function checkAccountAndDevice(page) {
  await page.getByRole('button', { name: '我的账号', exact: true }).click();
  await page.getByRole('menu', { name: '账号' }).getByRole('button', { name: '用户设置' }).click();
  await page.getByRole('heading', { name: '用户设置', exact: true }).waitFor();
  await page.getByRole('region', { name: '账号', exact: true }).waitFor();
  await page.getByRole('button', { name: '更换头像' }).waitFor();
  await page.getByRole('button', { name: '显示名称' }).waitFor();
  assert.equal(await page.getByRole('textbox', { name: '显示名称' }).count(), 0);

  await page.locator('.app-sidebar').getByRole('button', { name: /^设备(?:：|$)/ }).click();
  const devices = page.getByRole('list', { name: '设备列表' });
  await devices.waitFor();
  assert.equal(await devices.getByRole('listitem').count(), 1);
  await devices.getByRole('button', { name: '这台设备 的设置' }).click();
  const device = page.locator('.device-page');
  await device.getByRole('button', { name: '服务更新与迁移记录' }).waitFor();
  await device.getByRole('button', { name: '重启 daemon' }).click();
  await page.getByText('重启服务暂不可用。', { exact: true }).waitFor();
  await device.getByRole('button', { name: '服务更新与迁移记录' }).click();
  await page.getByRole('heading', { name: '自动更新', exact: true }).waitFor();
  await page.getByRole('heading', { name: '迁移记录', exact: true }).waitFor();
  await page.getByRole('button', { name: '查看版本记录' }).click();
  await page.getByText('查看版本记录暂不可用。', { exact: true }).waitFor();
}

async function checkAgent(page, name) {
  await openContacts(page);
  const agents = page.locator('[data-contacts-group="agents"]');
  await agents.getByRole('button', { name: new RegExp('^' + name) }).click();
  const panel = page.getByRole('complementary', { name, exact: true });
  await panel.getByRole('button', { name: '编辑资料', exact: true }).waitFor();
  await panel.getByRole('tab', { name: '资料库' }).click();
  await page.getByText('资料库暂不可用。', { exact: true }).waitFor();
  assert.equal(await panel.getByRole('list', { name: '资料库' }).count(), 0);
  assert.equal(await panel.locator('.ui-avatar__image').count(), 0);
  assert.ok(await panel.locator('.ui-avatar').count() > 0);
  await panel.getByRole('button', { name: '编辑资料', exact: true }).click();
  const edit = page.getByRole('region', { name: '编辑 ' + name });
  await edit.getByRole('textbox', { name: '名字', exact: true }).waitFor();
  await edit.getByRole('button', { name: '更换头像' }).waitFor();
  assert.equal(await edit.locator('input[type="file"]').count(), 0);
  assert.equal(await edit.getByRole('button', { name: /上传图片|上传头像/ }).count(), 0);
}

async function seedGroup(socketPath) {
  const names = ['acc6-alpha', 'acc6-beta'];
  const agents = [];
  for (const name of names) {
    const created = await ipcCall(socketPath, 'agent.create', { name });
    assert.equal(created.created, true);
    agents.push(created.agent);
  }
  const group = await ipcCall(socketPath, 'conversations.create', {
    from: 'user:' + OWNER, title: 'ACC-6 测试群', members: agents.map(agent => agent.agentId),
    idempotencyKey: 'gui15-create-group',
  });
  const first = await ipcCall(socketPath, 'message.send', {
    from: agents[1].uri, conversationId: group.conversationId, message: 'GUI15 第一条历史消息',
    summary: 'GUI15 第一条历史消息', idempotencyKey: 'gui15-seed-first',
  });
  const sent = await ipcCall(socketPath, 'message.send', {
    from: agents[0].uri, conversationId: group.conversationId, message: 'GUI15 到达历史末尾',
    summary: 'GUI15 到达历史末尾', idempotencyKey: 'gui15-seed-message',
  });
  assert.ok(first.messageId && sent.messageId && first.messageId !== sent.messageId);
  return { groupId: group.conversationId, messageId: sent.messageId, firstId: first.messageId, name: names[0] };
}

async function checkChat(page, { groupId, messageId, firstId, name }) {
  await openTargetChat(page, name);
  await chatPage(page).getByRole('textbox', { name: '发消息' }).waitFor();
  const recent = recentConversation(page, groupId);
  await recent.waitFor();
  await recent.locator('.ui-list-row__badge').getByText('2', { exact: true }).waitFor();
  await recent.click();
  const chat = chatPage(page);
  const row = chat.locator('li[data-message-id="' + messageId + '"]');
  await chat.locator('li[data-message-id="' + firstId + '"]').waitFor();
  await row.waitFor();
  await row.scrollIntoViewIfNeeded();
  assert.match(await row.innerText(), /GUI15 到达历史末尾/);
  await recent.locator('.ui-list-row__badge').waitFor({ state: 'detached' });
  assert.equal(await chat.getByRole('article', { name: 'Recap' }).count(), 0);
  assert.equal(await chat.getByRole('button', { name: '总结新消息' }).count(), 0);
  assert.equal(await chat.getByRole('button', { name: '＋ 标签' }).count(), 0);
  await chat.getByRole('button', { name: '打开对象面板' }).click();
  const panel = page.getByRole('complementary', { name: 'ACC-6 测试群' });
  await panel.getByRole('list', { name: '群聊成员' }).waitFor();
  assert.ok(await panel.getByText('群聊名称', { exact: true }).isVisible());
  await panel.getByRole('button', { name: '编辑', exact: true }).click();
  await panel.getByRole('textbox', { name: '群聊名称' }).fill('编辑中的名称');
  await panel.getByRole('button', { name: '保存', exact: true }).click();
  await page.getByText('修改群聊名称暂不可用。', { exact: true }).waitFor();
  assert.equal(await panel.getByRole('textbox', { name: '群聊名称' }).inputValue(), '编辑中的名称');
}

test('ACC-6 remaining 12 methods are unavailable on the real GUI surfaces', {
  timeout: 240000, skip: !driverEnabled('daemon') && 'requires the daemon driver',
}, async () => {
  await withRoot('mobe-gui-acc6-', async root => {
    const daemon = await startRealDaemon(root, { env: { MOBE_SENDER_AUTH_MODE: 'observe' } });
    let gui;
    let browser;
    try {
      const catalog = await ipcCall(daemon.socketPath, 'daemon.catalog', {});
      const declared = catalog.methods.filter(row => row.reason === 'DECLARED_ONLY');
      assert.deepEqual(declared.map(row => row.name).filter(name => !/^(feed|notifications|conversations\.recaps?)\./.test(name)).sort(),
        [...methods].sort(), 'update the acceptance matrix when the runtime catalog changes');
      for (const row of declared.filter(row => methods.includes(row.name))) {
        assert.equal(row.state, 'unsupported', row.name);
        assert.equal(row.callable, false, row.name);
      }
      const fixture = await seedGroup(daemon.socketPath);
      gui = await startActualGui({ root, driver: 'daemon' });
      browser = await launchBrowser();
      const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
      const requests = [];
      const errors = [];
      page.on('pageerror', err => errors.push(err.message));
      page.on('request', request => {
        const url = new URL(request.url());
        if (url.origin === gui.origin && url.pathname.startsWith('/daemon/request/')) {
          requests.push(decodeURIComponent(url.pathname.slice('/daemon/request/'.length)));
        }
      });
      const session = page.waitForResponse(response => new URL(response.url()).pathname === '/daemon/session');
      await page.goto(gui.launchUrl);
      await page.locator(CONNECTED_READY).waitFor();
      const { catalog: sessionCatalog } = await (await session).json();
      const served = sessionCatalog.methods.filter(row => row.callable).map(row => row.name);
      assert.ok(served.includes('conversations.history'));
      for (const name of ['user.profile.get', 'user.profile.set', 'conversations.unread.list', 'conversations.read.mark']) {
        assert.ok(served.includes(name), name);
      }
      assert.deepEqual(served.filter(name => methods.includes(name)), []);
      await checkAccountAndDevice(page);
      assert.equal(requests.includes('user.profile.set'), false);
      await checkAgent(page, fixture.name);
      await checkChat(page, fixture);
      assert.deepEqual(requests.filter(name => methods.includes(name)), []);
      for (const positive of ['onboarding.status', 'agent.list', 'agent.cell.get', 'conversations.history',
        'user.profile.get', 'conversations.unread.list', 'conversations.read.mark']) {
        assert.ok(requests.includes(positive), positive);
      }
      assert.deepEqual(errors, []);
      console.log('PASS ACC-6 remaining: %d declared-only, zero dispatches; exercised settings, device, Agent, direct and group chats.', methods.length);
      await browser.close();
      browser = undefined;
      await terminateGuiAndCheck(gui, { daemon });
    } finally {
      await browser?.close();
      if (gui?.child.exitCode === null) await stopChild(gui.child);
      await stopChild(daemon.child);
    }
  });
});
