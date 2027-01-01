import { randomUUID } from 'node:crypto';
import assert from 'node:assert/strict';
import { chatPage, openContacts } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, button, input, token } from './support/chat.mjs';
import { preserved, question, state } from './support/agents.mjs';
import { desktop } from './journey.mjs';
import { fixtureFor, run, Unavailable } from './support/runtime.mjs';

const { fixture } = fixtureFor('3179', ['message.send', 'conversations.history']);
const twoChats = ({ step }) => fixture('worker', async ({ views: [view], control }) => {
  const agent = await state(control, 'Code');
  const { page, calls } = view;
  const box = input(page);
  const tabs = chatPage(page).getByRole('tab');
  const drafts = [token(), token()];
  const first = await step('action', () => question(view, agent));
  await box.fill(drafts[0]);
  await button(page, '与 Code 新建对话').click();
  await waitFor(async () => await box.inputValue() === '', 'independent composer');
  const second = await question(view, agent, token(), undefined, false);
  assert.notEqual(first.documentId, second.documentId);
  assert.notEqual(first.chat, second.chat);
  await box.fill(drafts[1]);
  const recents = page.getByRole('navigation', { name: '最近对话' }).locator('li[data-object-id]').filter({ hasText: 'Code' });
  const verify = async index => {
    await tabs.nth(index).click();
    await preserved(page, [first, second][index]);
    assert.equal(await bubble(page, [second, first][index].sent).count(), 0);
    assert.equal(await box.inputValue(), drafts[index]);
  };
  await step('drafts', async () => {
    await verify(0);
    await verify(1);
  });
  await step('outcome', async () => {
    await openContacts(page);
    await recents.getByRole('button').click();
    await verify(0);
    await verify(1);
  });
  await step('recovery', async () => {
    await page.reload({ waitUntil: 'domcontentloaded' });
    await recents.getByRole('button').click();
    await tabs.nth(0).click();
    await preserved(page, first);
    await tabs.nth(1).click();
    await preserved(page, second);
    assert.equal(calls.filter(c => c.method === 'message.send').length, 2);
  });
});

async function seed(ipc) {
  const { agent } = await ipc('agent.create', { name: 'Code' });
  const owner = (await ipc('targets', { kind: 'user' })).targets.find(t => t.status === 'local-inbox').targetUri;
  const sender = (await ipc('targets', { kind: 'agent' })).targets.find(t => t.agentId === agent.agentId).targetUri;
  const chats = [];
  for (const id of ['first', 'second']) {
    const message = token();
    const result = await ipc('message.send', {
      from: owner, to: [sender], conversationId: randomUUID(), message, summary: message, idempotencyKey: 'open-' + id,
    });
    chats.push(result.conversationId);
  }
  assert.ok(chats[0] && chats[1] && chats[0] !== chats[1]);
  return { chats, sender, owner };
}

async function aggregate({ step }) {
  if (!process.env.MOBE_BIN || process.env.MOBE_NETWORK_ISOLATED !== '1') throw new Unavailable();
  await desktop({ seed }, async ({ page, ipc, fixture: { chats, sender, owner } }) => {
    const recent = page.getByRole('navigation', { name: '最近对话' })
      .locator('li[data-object-id]').filter({ hasText: 'Code' });
    const incoming = await step('action', async () => {
      await openContacts(page);
      const sent = [];
      for (const conversationId of chats) {
        const message = token();
        const result = await ipc('message.send', {
          from: sender, to: [owner], conversationId, message, summary: message, idempotencyKey: 'answer-' + sent.length,
        });
        assert.equal(result.conversationId, conversationId);
        sent.push(result.messageId);
      }
      assert.notEqual(sent[0], sent[1]);
      return sent;
    });
    await step('aggregate', async () => {
      await recent.waitFor();
      assert.equal(await recent.count(), 1);
      const badge = recent.locator('.ui-list-row__badge > [aria-hidden="true"]');
      await waitFor(async () => await badge.isVisible() && (await badge.innerText()).trim() === '2', 'two pending replies');
    });
    await step('outcome', async () => {
      await recent.getByRole('button').click();
      await bubble(page, incoming[1]).waitFor();
    });
    await step('recovery', async () => {
      const path = '**/daemon/request/targets';
      await page.route(path, route => route.abort());
      try {
        await page.reload({ waitUntil: 'domcontentloaded' });
        await recent.getByRole('button').click();
        await bubble(page, incoming[1]).waitFor();
      } finally {
        await page.unroute(path);
      }
      await page.reload({ waitUntil: 'domcontentloaded' });
      await recent.getByRole('button').click();
      await chatPage(page).getByRole('tab').first().click();
      await bubble(page, incoming[0]).waitFor();
    });
  });
}

await run({ 'F10.01': aggregate, 'F10.04': twoChats });
