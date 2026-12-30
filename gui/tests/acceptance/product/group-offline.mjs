/** #3177. The parent controls only the disposable daemon and the selected local save fault. */
import assert from 'node:assert/strict';
import { createInterface } from 'node:readline';
import { launchBrowser, recentConversation } from '../support/browser.mjs';

const input = createInterface({ input: process.stdin });
const lines = input[Symbol.asyncIterator]();
const { url, code, group, title, marker, account, org, joinId, version } = JSON.parse((await lines.next()).value);
const button = (within, name) => within.getByRole('button', { name, exact: true });
const leave = '/daemon/request/conversations.members.leave';
const writes = [];
let inspecting = false;

async function checkpoint(name) {
  process.stdout.write(name + '\n');
  assert.equal((await lines.next()).value, 'continue');
}

async function run(browser) {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
  page.setDefaultTimeout(20_000);
  page.setDefaultNavigationTimeout(40_000);
  const origin = new URL(url).origin;
  await page.route('**/*', route => {
    const target = new URL(route.request().url());
    return target.origin === origin || ['data:', 'blob:'].includes(target.protocol) ? route.continue() : route.abort();
  });
  page.on('request', request => {
    const path = new URL(request.url()).pathname;
    if (path === leave || path === leave + '.cancel') {
      const params = request.postDataJSON();
      writes.push({ path, group: params.conversationId, joinId: params.joinId, version: params.version });
    }
  });
  const chat = page.locator('section[data-page="chat"]');
  const panel = page.locator('aside.ui-object-panel');
  const state = chat.locator('.group-departure');
  const messages = chat.locator('[data-message-id]');
  const saved = messages.filter({ hasText: marker });
  const editor = chat.getByRole('textbox', { name: '发消息', exact: true });
  const recent = recentConversation(page, group);
  const dialog = page.getByRole('dialog', { name: '退出群聊？' });
  const waiting = '本机已停止访问，等待连接后退出';
  const verifying = '本机已停止访问，正在核实退出结果';

  async function readable() {
    await saved.waitFor({ timeout: 65_000 });
    inspecting = true;
    await editor.waitFor();
    assert.equal(await editor.isEditable(), true);
    assert.equal(await state.count(), 0);
  }

  async function prepare() {
    await readable();
    if (!await panel.isVisible()) {
      await button(chat, '打开对象面板').filter({ hasText: title }).click();
    }
    await button(panel, '退出群聊').click();
    await dialog.getByText(account, { exact: true }).waitFor();
    await dialog.getByText(title, { exact: true }).waitFor();
  }

  async function confirm() {
    await button(dialog, '确认退出').click();
    await dialog.waitFor({ state: 'hidden' });
  }

  async function restricted(heading) {
    await state.getByText(heading, { exact: true }).waitFor({ timeout: 80_000 });
    await page.getByText(marker, { exact: true }).first().waitFor({ state: 'detached' });
    assert.equal(await messages.count(), 0);
    assert.equal(await editor.count(), 0);
    assert.equal(await button(chat, '发送').count(), 0);
    assert.equal(await page.getByText(marker, { exact: true }).count(), 0);
    assert.equal(await button(state, '取消等待').count(), heading === waiting ? 1 : 0);
  }

  async function reopen(heading) {
    await restricted(heading);
    await page.reload({ waitUntil: 'domcontentloaded' });
    await recent.filter({ hasText: '退出处理中' }).click();
    assert.ok((await recent.innerText()).includes(group));
    await restricted(heading);
  }

  const attempt = { path: leave, group, joinId, version };
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  await button(page.locator('.app-sidebar'), '当前组织，点击切换').click();
  const menu = page.getByRole('group', { name: '切换组织' });
  const choice = menu.locator(`[data-org="${org}"]`).getByRole('button').first();
  if (await choice.getAttribute('aria-current') === 'true') await page.keyboard.press('Escape');
  else await choice.click();
  await menu.waitFor({ state: 'hidden' });
  await recent.click({ timeout: 65_000 });
  await prepare();
  await checkpoint('ready');
  const [response] = await Promise.all([
    page.waitForResponse(reply => new URL(reply.url()).pathname === leave),
    confirm(),
  ]);
  if (code === 'G29') {
    assert.equal((await response.json()).code, 'DAEMON_UNAVAILABLE');
    await page.getByText('未能保存退出请求，请重试', { exact: true }).first().waitFor();
    await readable();
    assert.deepEqual(writes, [attempt]);
    await checkpoint('unsaved');
    await prepare();
    await confirm();
  } else if (code === 'G30') {
    await reopen(waiting);
    assert.deepEqual(writes, [attempt]);
    await checkpoint('reopened');
    await button(state, '取消等待').click();
    await restricted('暂时无法访问');
    assert.deepEqual(writes, [attempt, { ...attempt, path: leave + '.cancel' }]);
    await checkpoint('cancelled');
    await prepare();
    await checkpoint('again');
    await confirm();
    await restricted(waiting);
    await checkpoint('retained');
  } else if (code === 'G31') {
    const submitted = await response.json();
    assert.equal(submitted.ok, true);
    const operationId = submitted.result.item.operationId;
    assert.ok(operationId);
    await restricted(verifying);
    await checkpoint('verifying');
    await reopen(verifying);
    const rechecked = page.waitForResponse(response =>
      new URL(response.url()).pathname === leave + '.status'
      && response.request().postDataJSON()?.recheck === true
      && response.request().postDataJSON()?.conversationId === group);
    await button(state, '重新核实').click();
    const reply = await rechecked;
    assert.ok(reply.ok());
    const payload = await reply.json();
    assert.equal(payload.ok, true);
    assert.equal(payload.result.items.length, 1);
    const [item] = payload.result.items;
    assert.deepEqual(
      [item.conversationId, item.account, item.organization, item.joinId, item.version, item.operationId, item.phase, item.available],
      [group, account, org, joinId, version, operationId, 'verifying', false],
    );
    await restricted(verifying);
    assert.equal(await state.getByRole('alert').count(), 0);
    assert.deepEqual(writes, [attempt]);
    await checkpoint('checked');
  } else {
    assert.equal(code, 'G32');
    await restricted(waiting);
    await checkpoint('waiting');
  }
  await restricted(code === 'G32' ? '你已被移出该群' : '已退出群聊');
  await recent.waitFor({ state: 'detached' });
  if (code === 'G30') {
    assert.equal(writes.length, 3);
    assert.ok(writes[2].version && writes[2].version !== version);
    assert.deepEqual(writes[2], { ...attempt, version: writes[2].version });
  } else {
    assert.deepEqual(writes, code === 'G29' ? [attempt, attempt] : [attempt]);
  }
}

let browser;
let result = 'done';
try {
  browser = await launchBrowser();
  await run(browser);
} catch (error) {
  const failed = error.code === 'ERR_ASSERTION' || error.name === 'TimeoutError'
    || error.message?.includes('strict mode violation');
  result = inspecting && failed ? 'failed' : 'blocked';
} finally {
  input.close();
  await browser?.close();
}
process.stdout.write(result + '\n');
