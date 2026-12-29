/** F18 and F21. Use the real inbox and reply relationship with a controlled E2E-031 worker. */
import assert from 'node:assert/strict';
import { delimiter, join } from 'node:path';
import { chatPage, openTargetChat, recentConversation } from '../support/browser.mjs';
import {
  cleanEnvironment, delay, prepareDaemonHome, prepareRoot, PYTHON, REPO_ROOT, run,
} from '../support/home.mjs';
import { bar, button, desktop, product } from './journey.mjs';
import { name, writeMethods } from './agent-setup.mjs';

async function control(root, action, ...params) {
  const env = cleanEnvironment(root);
  delete env.MOBE_USER_ID;
  const path = join(REPO_ROOT, 'contract/e2e/product/_conversation_member.py');
  const result = await run(PYTHON, [path, root, action, name, ...params], { cwd: REPO_ROOT, env, timeout: 85000 });
  return JSON.parse(result.stdout);
}

async function visitWorker(visit) {
  const env = { MOBE_USER_ID: undefined };
  await desktop({
    options: { env },
    prepare: async root => {
      await prepareRoot(root);
      await prepareDaemonHome(root);
      await control(root, 'install');
      env.PATH = join(root, 'bin') + delimiter + process.env.PATH;
      env.CODEX_HOME = join(root, 'codex-home');
      env.FAKE_CODEX_MODE = 'complete';
      return root;
    },
    seed: async (ipc, root) => {
      await control(root, 'start');
      const { agents } = await ipc('agent.list');
      const agent = agents.find(row => row.actor === name);
      assert.ok(agent);
      const target = (await ipc('targets', { kind: 'agent' })).targets.find(t => t.agentId === agent.agentId).targetUri;
      const inbox = (await ipc('targets', { kind: 'user' })).targets.find(t => t.status === 'local-inbox').targetUri;
      return { agent, target, inbox };
    },
  }, async session => {
    try {
      await visit(session);
    } finally {
      await control(session.root, 'stop');
    }
  });
}

export async function dialogue(code, pairs) {
  await product(code, async ({ check, block }) => {
    await visitWorker(async ({ page, ipc, fixture: { agent, target, inbox }, root, count }) => {
      await openTargetChat(page, name);
      const chat = chatPage(page);
      const box = chat.getByRole('textbox', { name: '发消息', exact: true });
      const ids = [];
      let thread, document;
      const entries = async () => (await ipc('conversations.history', {
        from: inbox, conversationId: document, mode: 'tail', limit: 40,
      })).entries;
      const exchange = async ([question, answer]) => {
        await box.fill(question);
        const [response] = await Promise.all([
          page.waitForResponse(r => new URL(r.url()).pathname === '/daemon/request/message.send'),
          button(chat, '发送').click(),
        ]);
        assert.equal(response.status(), 200);
        const { result } = await response.json();
        assert.ok(result.messageId && result.conversationId);
        thread ??= result.conversationId;
        assert.equal(result.conversationId, thread);
        const matches = (await ipc('conversations.list', { from: inbox })).conversations
          .filter(row => row.legacyConversationId === thread && row.peer === target);
        assert.equal(matches.length, 1);
        document ??= matches[0].conversationId;
        assert.equal(document, matches[0].conversationId);
        const reply = await control(root, 'reply', agent.uri, result.messageId, answer);
        await chat.getByText(answer, { exact: true }).first().waitFor();
        ids.push(result.messageId, reply.id);
        const history = await entries();
        const rows = history.filter(row => ids.includes(row.messageId));
        assert.equal(new Set(ids).size, ids.length);
        assert.deepEqual(rows.map(row => row.messageId), ids);
        assert.equal(reply.original, result.messageId);
        assert.equal(reply.ack, true);
        assert.equal(rows.at(-1).intent, 'reply');
        assert.equal(rows.at(-1).message, answer);
        assert.equal(rows.at(-2).message, question);
        console.log('reply pairs', ids.length / 2, 'verified using worker delivery, external model calls 0');
      };
      if (!await check('action', () => exchange(pairs[0]))) return;
      await button(bar(page), /^动态/).click();
      await recentConversation(page, document).click();
      await check('outcome', async () => {
        await chat.getByText(pairs[0][1], { exact: true }).first().waitFor();
        for (const pair of pairs.slice(1)) await exchange(pair);
        assert.equal(count('message.send'), pairs.length);
        for (const method of writeMethods) assert.equal(count(method), 0);
      });
      await check('recovery', async () => {
        const before = (await entries()).map(row => row.messageId);
        const text = '断线时请检查这条消息';
        const sendCount = count('message.send');
        await box.fill(text);
        await page.context().setOffline(true);
        try {
          await Promise.all([
            page.waitForEvent('requestfailed', { predicate: r => r.url().endsWith('/message.send') }),
            button(chat, '发送').click(),
          ]);
        } finally {
          await page.context().setOffline(false);
        }
        await delay(5000);
        assert.equal(count('message.send'), sendCount + 1);
        assert.deepEqual((await entries()).map(row => row.messageId), before);
        for (const method of writeMethods) assert.equal(count(method), 0);
      });
      if (code === 'F18.03') block('outcome', 'controlled worker only, model inference requires a designated provider');
    });
  });
}
