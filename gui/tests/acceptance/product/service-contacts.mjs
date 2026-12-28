/** Same display name, three independent accounts. Only the recipient owns their local Agent. */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { join } from 'node:path';
import { chatPage, launchBrowser, openContacts, recentConversation } from '../support/browser.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { delay, PYTHON, REPO_ROOT, waitFor } from '../support/home.mjs';
import { bar, button, inBrowser, product } from './journey.mjs';

const title = 'shared-desk';
const socket = root => join(root, 'state', 'daemon.sock');
const ownerName = person => person.owner.replace(/^user:/, '');
const writes = ['service.grant', 'service.revoke', 'network.expose', 'agent.org.add', 'agent.org.remove'];

async function locate(session, people) {
  const { page } = session;
  await openContacts(page);
  const rows = page.locator('[data-contacts-group="agents"] .contacts__row').filter({ hasText: title });
  await rows.nth(2).waitFor();
  const records = new Map();
  for (let index = 0; index < await rows.count(); index++) {
    const row = rows.nth(index);
    await row.getByRole('button').first().click();
    const dialog = page.getByRole('dialog', { name: title, exact: true });
    const panel = page.getByRole('complementary', { name: title, exact: true });
    await dialog.or(panel).first().waitFor();
    if (await dialog.isVisible()) {
      const body = await dialog.innerText();
      const matches = people.filter(person => body.includes(ownerName(person)));
      assert.equal(matches.length, 1);
      assert.notEqual(matches[0].uri, people[1].uri);
      records.set(matches[0].uri, row);
      await page.keyboard.press('Escape');
      await dialog.waitFor({ state: 'hidden' });
    } else {
      await button(panel, '编辑资料').click();
      const editor = page.getByRole('region', { name: '编辑 ' + title, exact: true });
      await editor.getByText('个人归属', { exact: true }).waitFor();
      await button(editor, '返回对话').click();
      await openContacts(page);
      records.set(people[1].uri, row);
    }
  }
  assert.equal(records.size, 3);
  return records;
}

async function exercise(session, fixture, code, { check, block }) {
  const { page, ipc, count } = session;
  const { people, org } = fixture;
  const [first, local, second] = people;
  const sender = (await ipc('targets', { kind: 'user' })).targets.find(r => r.status === 'local-inbox').targetUri;
  const grants = async () => {
    const { received, granted } = await ipc('service.grants', { org });
    return { received, granted };
  };
  const initial = await grants();
  const targets = (await ipc('targets', { kind: 'agent' })).targets;
  const stable = async () => {
    assert.deepEqual(await grants(), initial);
    for (const method of writes) assert.equal(count(method), 0);
  };
  const text = '请核对测试服务所属账号';
  const lookup = async () => (await ipc('conversations.list', { from: sender })).conversations;
  let records, original;
  await check('action', async () => {
    for (const item of [first, second]) {
      const found = targets.filter(t => t.targetUri === item.uri && t.agentId === item.id);
      assert.equal(found.length, 1);
      assert.ok(found[0].orgs.includes(org));
    }
    records = await locate(session, people);
    const heading = page.locator('[data-contacts-group="members"] h2');
    const list = (await ipc('org.list')).orgs;
    const entry = list.find(item => item.org === org);
    assert.ok(entry?.name);
    assert.deepEqual(list.filter(item => item.current).map(item => item.org), [org]);
    await heading.getByText(entry.name, { exact: false }).or(heading.filter({ hasText: entry.name })).first().waitFor();
    await stable();
  });
  if (!records?.get(second.uri)) {
    block('outcome', 'cannot confirm the provider before sending');
    await check('recovery', async () => {
      await stable();
      assert.equal(count('message.send'), 0);
      block('recovery', 'no confirmed original thread for the loss-of-access check');
    });
    return;
  }
  await check('outcome', async () => {
    const row = records.get(second.uri);
    await button(row, '给 ' + title + ' 发消息').click();
    const chat = chatPage(page);
    await chat.getByRole('textbox', { name: '发消息', exact: true }).fill(text);
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith('/message.send')),
      button(chat, '发送').click(),
    ]);
    assert.equal(response.status(), 200);
    const { result } = await response.json();
    assert.ok(result.messageId);
    const list = (await lookup()).filter(r => r.legacyConversationId === result.conversationId);
    assert.equal(list.length, 1);
    assert.equal(list[0].peer, second.uri);
    original = list[0].conversationId;
    const read = async () => (await ipc('conversations.history', {
      from: sender, conversationId: original, mode: 'tail', limit: 30,
    })).entries;
    const exact = (await read()).filter(r => r.messageId === result.messageId && r.message === text);
    assert.equal(exact.length, 1);
    assert.equal((await lookup()).filter(r => [first.uri, local.uri].includes(r.peer) &&
      r.legacyConversationId === result.conversationId).length, 0);
    await button(bar(page), /^动态/).click();
    await recentConversation(page, original).click();
    await chat.getByText(text, { exact: true }).first().waitFor();
    assert.equal((await read()).filter(r => r.messageId === result.messageId).length, 1);
    assert.equal(count('message.send'), 1);
    await stable();
    console.log('same name, exact peer and original conversation verified');
  });
  if (!original) return block('recovery', 'original thread unavailable');
  await check('recovery', async () => {
    await button(bar(page), /^动态/).click();
    const remote = socket(fixture.others[1]);
    const preview = await ipcCall(remote, 'org.leave', { org });
    assert.equal(preview.phase, 'pending-confirmation');
    const { operationId, deviceIds } = preview;
    const result = await ipcCall(remote, 'org.leave', { org, confirmed: true, operationId, deviceIds });
    assert.equal(result.confirmed, true);
    console.log('original provider left the test organisation');
    await waitFor(async () => {
      const rows = (await ipc('targets', { kind: 'agent' })).targets;
      return rows.some(t => t.targetUri === first.uri && t.deliverable) &&
        !rows.some(t => t.targetUri === second.uri && t.deliverable);
    }, 'original provider unavailable and namesake retained', 40000);
    await recentConversation(page, original).click();
    await delay(700);
    assert.equal(count('message.send'), 1);
    await stable();
    assert.equal((await lookup()).find(item => item.conversationId === original)?.peer, second.uri);
    if (code === 'F21.01') assert.match(await chatPage(page).innerText(), /核对.*账号|检查.*账号|确认.*账号/);
  });
}

export async function verifyProvider(code, path, directory) {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  if (!process.argv[2]) {
    const driver = join(REPO_ROOT, 'contract/e2e/product/_service_people.py');
    const child = spawn(PYTHON, [driver, path], { cwd: REPO_ROOT, stdio: ['ignore', 'inherit', 'inherit'] });
    const [status] = await once(child, 'exit');
    assert.equal(status, 0);
    return;
  }
  assert.equal(process.argv[2], 'view');
  const chunks = [];
  for await (const data of process.stdin) chunks.push(data);
  const fixture = JSON.parse(Buffer.concat(chunks).toString());
  await product(code, async steps => {
    const browser = await launchBrowser();
    try {
      await inBrowser({
        browser, root: fixture.root, socket: socket(fixture.root),
        visit: session => directory ? directory(session, fixture, steps, browser) : exercise(session, fixture, code, steps),
      });
    } finally {
      await browser.close();
    }
  });
}
