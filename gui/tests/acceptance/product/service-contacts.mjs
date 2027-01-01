/** Same display name, three independent accounts. Only the recipient owns their local Agent. */
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { DatabaseSync } from 'node:sqlite';
import { messageRows } from './dialogue-evidence.mjs';
import {
  adviceVisible, deliveries, lostService, onlyDelivery, originalBubble, probeText,
  sameConversation, sendingUnavailable, targetRefresh,
} from './service-proof.mjs';
import { join } from 'node:path';
import { chatPage, launchBrowser, openContacts, recentConversation } from '../support/browser.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { delay, PYTHON, REPO_ROOT, run, waitFor } from '../support/home.mjs';
import { bar, button, inBrowser, product } from './journey.mjs';

const title = 'shared-desk';
const socket = root => join(root, 'state', 'daemon.sock');
const ownerName = person => person.owner.replace(/^user:/, '');
const writes = ['service.grant', 'service.revoke', 'network.expose', 'agent.org.add', 'agent.org.remove'];

function delivery(root, id, text) {
  const db = new DatabaseSync(join(root, 'state', 'inbox.sqlite3'), { readOnly: true });
  try {
    return deliveries(db, id, text);
  } finally {
    db.close();
  }
}

async function originalSelected(page, original) {
  const active = page.getByRole('navigation', { name: '最近对话' }).locator('[data-conversation-id] [aria-current="true"]');
  return sameConversation(await active.evaluateAll(nodes => nodes.map(row => ({
    id: row.closest('[data-conversation-id]').dataset.conversationId,
    visible: row.getClientRects().length > 0 && row.checkVisibility({ visibilityProperty: true, opacityProperty: true }),
  }))), original);
}

async function hasGuidance(page) {
  const notices = chatPage(page).locator('[role="alert"],[role="status"],[role="note"]');
  return adviceVisible(await notices.evaluateAll(nodes => nodes.map(node => ({
    text: node.innerText, notice: true,
    visible: node.getClientRects().length > 0 && node.checkVisibility({ visibilityProperty: true, opacityProperty: true }),
    inContent: Boolean(node.closest('[data-message-id],textarea,[contenteditable="true"],.chat-quote-chip')),
  }))));
}

function observeTargets(page, state) {
  const url = new URL('/daemon/request/targets', page.url()).href;
  const observe = request => {
    if (request.url() !== url || request.method() !== 'POST' || request.frame() !== page.mainFrame()) return;
    if (request.postDataJSON()?.kind !== 'agent') return;
    const accept = state.begin();
    void request.response().then(response => response?.status() === 200 ? response.json() : null)
      .then(accept).catch(() => accept(null));
  };
  page.on('request', observe);
  return () => page.off('request', observe);
}

const messages = page => chatPage(page).locator('.chat-stream [data-message-id]').evaluateAll(messageRows);

function composerState(nodes) {
  const inputs = nodes.filter(node => node.matches('textarea,input,[role="textbox"],[contenteditable="true"]'));
  const disabled = node => node.matches(':disabled') || Boolean(node.closest('[aria-disabled="true"]'));
  return {
    editable: inputs.map(node => !disabled(node) && !node.readOnly && node.getAttribute('aria-readonly') !== 'true'),
    draft: inputs[0]?.value ?? inputs[0]?.innerText,
    enabled: nodes.filter(node => !inputs.includes(node)).map(node => !disabled(node)),
  };
}

async function verifyLostService(session, original, documentHandle, evidence, stable, lookup, targets) {
  const { page, count } = session;
  const chat = chatPage(page);
  const box = chat.getByRole('textbox', { name: '发消息', exact: true });
  const controls = () => box.or(button(chat, '发送')).evaluateAll(composerState);
  const { expected } = evidence;
  let probed;
  const sample = async request => {
    if (!await originalSelected(page, original) || !await hasGuidance(page) ||
        !originalBubble(await messages(page), expected)) return false;
    const initial = await controls();
    if (initial.editable.length === 1 && initial.editable[0] && request !== probed) {
      await box.fill(probeText, { timeout: 1500 });
      probed = request;
    }
    await delay(350);
    const rows = (await evidence.read()).filter(row => row.messageId === expected.id || row.message === expected.text);
    assert.equal(rows.length, 1);
    assert.equal(rows[0].messageId, expected.id);
    assert.equal(rows[0].message, expected.text);
    const conversations = await lookup();
    await stable();
    const view = {
      refreshed: targets.ready(),
      selected: await originalSelected(page, original),
      messages: await messages(page),
      guidance: await hasGuidance(page),
      sameDocument: await documentHandle.evaluate(node => node === document).catch(() => false),
      conversations, deliveries: evidence.onHosts(),
    };
    const { editable, enabled, draft } = await controls();
    return lostService({ ...view, disabled: sendingUnavailable(editable, enabled, draft),
      attempts: count('message.send') }, original, expected);
  };
  try {
    await waitFor(() => targets.confirm(sample), 'same refresh with original message, service notice and disabled send', 8500);
  } finally {
    assert.equal(count('message.send'), 1);
    for (const method of writes) assert.equal(count(method), 0);
  }
}

export async function checkAccess(session, ports) {
  const { stdout } = await run(PYTHON, ['contract/e2e/product/_grant_checks.py', 'directory'], {
    cwd: REPO_ROOT, timeout: 20000, env: {
      MOBE_NETWORK_ISOLATED: process.env.MOBE_NETWORK_ISOLATED,
      MOBE_TEST_GRANT_MAPPINGS: JSON.stringify(ports),
      HOME: session.root, PATH: process.env.PATH, PYTHONDONTWRITEBYTECODE: '1',
    },
  });
  assert.deepEqual(JSON.parse(stdout), [true, true]);
}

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
  const text = '请告知共享项目的时间表';
  const lookup = async () => (await ipc('conversations.list', { from: sender })).conversations;
  let evidence;
  let records, original;
  await check('action', async () => {
    for (const item of [first, second]) {
      const found = targets.filter(t => t.targetUri === item.uri && t.agentId === item.id);
      assert.equal(found.length, 1);
      assert.ok(found[0].orgs.includes(org));
    }
    if (code === 'F19.06') {
      assert.ok(!initial.received.some(row => row.effective));
      await checkAccess(session, fixture.sourceMappings);
    }
    records = await locate(session, people);
    if (code === 'F19.06') {
      await checkAccess(session, fixture.sourceMappings);
      console.log('namesake directory view did not grant access, separate approved recipient retained');
    }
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
    const onHosts = () => [fixture.others[0], fixture.root, fixture.others[1]].map(root => delivery(root, result.messageId, text));
    await waitFor(() => onHosts()[2].length > 0, 'selected provider received message', 16000);
    const expected = { id: result.messageId, text, sender, peer: second.uri, legacy: result.conversationId };
    evidence = { onHosts, expected, read };
    const stores = onHosts();
    console.log('deliveries by ID or body at namesake, local and target', stores.map(rows => rows.length),
      'question matches', stores[2][0]?.message === text,
      'matching sender, recipient, thread', stores[2][0]?.sender === sender, stores[2][0]?.recipient === second.uri,
      stores[2][0]?.conversation_id === result.conversationId);
    assert.ok(onlyDelivery(stores, expected));
    const exact = (await read()).filter(r => r.messageId === result.messageId && r.message === text);
    assert.equal(exact.length, 1);
    assert.equal((await lookup()).filter(r => [first.uri, local.uri].includes(r.peer) &&
      r.legacyConversationId === result.conversationId).length, 0);
    await button(bar(page), /^动态/).click();
    await recentConversation(page, original).click();
    if (code === 'F21.01') {
      await waitFor(async () => originalBubble(await messages(page), expected), 'original message in the reopened conversation');
    } else {
      await chat.getByText(text, { exact: true }).first().waitFor();
    }
    assert.equal((await read()).filter(r => r.messageId === result.messageId).length, 1);
    assert.ok(await originalSelected(page, original));
    assert.ok(onlyDelivery(onHosts(), expected));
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
    const refreshed = targetRefresh(first, second, org);
    const handle = code === 'F21.01' ? await page.evaluateHandle(() => document) : null;
    const stop = handle && observeTargets(page, refreshed);
    try {
      await recentConversation(page, original).click();
      await delay(700);
      assert.equal(count('message.send'), 1);
      await stable();
      assert.equal((await lookup()).find(item => item.conversationId === original)?.peer, second.uri);
      if (!handle) {
        assert.ok(await originalSelected(page, original));
        return;
      }
      const verify = () => verifyLostService(session, original, handle, evidence, stable, lookup, refreshed);
      const reopened = await check('recovery', verify);
      await page.context().setOffline(true);
      try {
        await page.waitForFunction(() => !navigator.onLine);
        assert.equal(count('message.send'), 1);
      } finally {
        refreshed.reset();
        await page.context().setOffline(false);
      }
      await page.waitForFunction(() => navigator.onLine);
      const reconnected = await check('recovery', verify);
      console.log('original service after loss', { reopened, reconnected, sends: count('message.send') });
    } finally {
      stop?.();
      await handle?.dispose();
    }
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
