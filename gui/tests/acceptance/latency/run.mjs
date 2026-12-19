// Standalone, opt-in. Run against the actual checkout and fixtures, including
// when copied to a pre-subscription checkout for the polling control.
import assert from 'node:assert/strict';
import { copyFile, mkdir, readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { chatPage, launchBrowser, openChatPage, recentConversation } from '../support/browser.mjs';
import { startActualGui, stopChild } from '../support/cli.mjs';
import { ipcCall, startRealDaemon } from '../support/daemon.mjs';
import { delay, OWNER, prepareRoot, withRoot } from '../support/home.mjs';
import { observe } from './observe.mjs';
import { report } from './report.mjs';

const options = process.argv.slice(2);
assert.ok(options.every(o => ['--polling', '--smoke', '--replay'].includes(o)));
const polling = options.includes('--polling');
const smoke = options.includes('--smoke');
const count = smoke ? 1 : 14;
const extra = smoke || options.includes('--replay') ? 0 : 100;
const idleMs = smoke ? 4500 : 60000;
process.env.MOBE_ACCEPTANCE_ACTOR_BACKEND = 'reference-abi';

await withRoot('sse-', async root => {
  let daemon, gui, browser;
  const directory = join(root, 'probe');
  const oldPath = process.env.PYTHONPATH;
  try {
    await prepareRoot(root);
    await mkdir(directory, { mode: 0o700 });
    await copyFile(new URL('probe.py', import.meta.url), join(directory, 'sitecustomize.py'));
    process.env.PYTHONPATH = directory;
    daemon = await startRealDaemon(root, { env: { MOBE_SENDER_AUTH_MODE: 'observe' } });
    const ipc = (method, params) => ipcCall(daemon.socketPath, method, params);
    const names = ['latency-one', 'latency-two'];
    for (const name of names) assert.equal((await ipc('agent.create', { name })).created, true);
    const { targets } = await ipc('targets', { kind: 'agent' });
    const agents = names.map(name => targets.find(t => t.displayName === name));
    assert.ok(agents.every(a => a?.agentId && a.targetUri));
    const from = `user:${OWNER}`;
    const { conversationId } = await ipc('conversations.create', {
      from, title: '时延验收', members: agents.map(a => a.agentId), idempotencyKey: 'latency-create',
    });
    assert.ok(conversationId);
    gui = await startActualGui({ root, driver: 'daemon', ttlMs: 180000, sessionTtlMs: 1800000 });
    browser = await launchBrowser();
    const page = await browser.newPage({ viewport: { width: 1360, height: 900 } });
    page.setDefaultTimeout(15000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.name));
    await page.addInitScript(observe, conversationId);
    await page.goto(gui.launchUrl, { waitUntil: 'domcontentloaded' });
    await page.locator('.app-frame').waitFor();
    await openChatPage(page);
    await recentConversation(page, conversationId).click();
    const chat = chatPage(page);
    const state = () => page.evaluate(() => window.measure.state());
    await page.waitForFunction(control => {
      const s = window.measure.state();
      return s.visible && s.completed && (control || s.resets);
    }, polling);
    const rows = [];
    const seen = new Set();
    async function finish(id, text, method) {
      assert.ok(id && !seen.has(id));
      seen.add(id);
      const row = chat.locator(`li[data-message-id="${id}"]`);
      await row.getByText(text, { exact: true }).waitFor();
      assert.equal(await row.count(), 1);
      assert.equal(await chat.getByText(text, { exact: true }).count(), 1);
      const timing = await page.evaluate(arg => window.measure.finish(arg), { id, method });
      assert.ok(timing, `no matching ${method} response and DOM row`);
      assert.equal(timing.status, 200);
      return { method, ...timing };
    }
    let sends = 0;
    async function outgoing(phase) {
      const text = `out-${++sends}-sample`;
      await chat.getByRole('textbox', { name: '发消息', exact: true }).fill(text);
      await page.evaluate(t => window.measure.arm(t), text);
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/conversations.post')),
        chat.getByRole('button', { name: '发送', exact: true }).click(),
      ]);
      const { result } = await response.json();
      assert.equal(result?.conversationId, conversationId);
      const timing = await finish(result.messageId, text, 'conversations.post');
      assert.equal(timing.requests, 1);
      assert.ok(timing.click);
      if (!polling) assert.ok(timing.pending, 'missing pending message');
      if (phase) rows.push({ phase, ...timing });
      return timing.end ?? timing.headers;
    }
    async function nextRead() {
      const { reads } = await state();
      await page.waitForFunction(n => window.measure.state().completed > n, reads);
    }
    async function incoming(phase, n, varied) {
      for (let i = 0; i < n; i++) {
        const offset = varied ? 127 + Math.round(((i * 5) % 14) * 1724 / 13) : 0;
        let { previous } = await state();
        if (polling && varied && Date.now() - previous > offset) {
          await nextRead();
          previous = (await state()).previous;
        }
        if (varied) await delay(polling ? Math.max(0, previous + offset - Date.now()) : offset);
        const text = `in-${phase}-${i}-sample`;
        await page.evaluate(t => window.measure.arm(t), text);
        const params = { from: agents[i % 2].targetUri, conversationId, message: text, summary: text, idempotencyKey: text };
        const sent = Date.now();
        const { messageId } = await ipc('message.send', params);
        const receipt = Date.now();
        const timing = await finish(messageId, text, 'conversations.history');
        if (!polling) assert.ok(timing.notice, 'no subscription event before useful history read');
        rows.push({ phase, sent, receipt, previous: polling ? previous : undefined, ...timing });
      }
    }
    const intervals = [];
    let offset = 0;
    async function mark() {
      const { after } = await state();
      const current = after.slice(offset);
      intervals.push(current.slice(1).map((x, i) => x - current[i]));
      offset = after.length;
    }
    await outgoing(null);
    for (let i = 0; i < count; i++) await outgoing('A.out');
    await incoming('A.in', count, true);
    await mark();
    for (let i = 0; i < count; i++) {
      if (polling) await nextRead();
      const responseAt = await outgoing('B.out');
      await delay(Math.max(0, responseAt + 1200 - Date.now()));
      await outgoing('B.out');
    }
    await incoming('B.in', count, true);
    await mark();
    for (let i = 0; i < extra; i++) await outgoing('C.out');
    await incoming('C.in', extra, false);
    await delay(750);
    const before = await state();
    const start = Date.now();
    await delay(idleMs);
    const after = await state();
    const idle = { elapsedMs: Date.now() - start, reads: after.reads - before.reads };
    assert.ok(after.visible && !after.hidden);
    assert.equal(after.posts, sends);
    assert.equal(after.resets === 0, polling);
    assert.ok(polling ? idle.reads > 0 : idle.reads === 0, `idle history reads ${idle.reads}`);
    assert.deepEqual(errors, []);
    const trace = await readFile(join(directory, 'spans.jsonl'), 'utf8');
    try {
      const data = report(rows, trace, idle, intervals);
      console.log(JSON.stringify({ polling, smoke, extra, backend: 'reference-abi', ...data }));
    } catch (error) {
      console.log(JSON.stringify({ failed: true, rows, trace, idle, intervals }));
      throw error;
    }
  } finally {
    if (oldPath === undefined) delete process.env.PYTHONPATH;
    else process.env.PYTHONPATH = oldPath;
    try { await browser?.close(); } finally {
      try { if (gui) await stopChild(gui.child); } finally { if (daemon) await stopChild(daemon.child); }
    }
  }
});
