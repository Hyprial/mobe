/** F18 and F21. Verify original questions and replies on an installed terminal worker. */
import assert from 'node:assert/strict';
import { chatPage, openTargetChat, recentConversation } from '../support/browser.mjs';
import { delay } from '../support/home.mjs';
import { bar, button, product } from './journey.mjs';
import { sameExchange } from './dialogue-evidence.mjs';
import { fillPage, replyLocations } from './question-locate.mjs';
import { name, writeMethods } from './agent-setup.mjs';
import { visitWorker } from './chat-worker.mjs';

export async function dialogue(code, pairs) {
  await product(code, async ({ check, block }) => {
    await visitWorker(name, block, async ({ page, ipc, fixture: { target, inbox }, reply: answer, count }) => {
      await openTargetChat(page, name);
      const chat = chatPage(page);
      const box = chat.getByRole('textbox', { name: '发消息', exact: true });
      const ids = [];
      let thread, document, recheckLocations;
      const entries = async () => (await ipc('conversations.history', {
        from: inbox, conversationId: document, mode: 'tail', limit: code === 'F21.03' ? 100 : 40,
      })).entries;
      const submit = async ([question, answer]) => {
        await box.fill(question);
        const [response] = await Promise.all([
          page.waitForResponse(r => new URL(r.url()).pathname === '/daemon/request/message.send'),
          button(chat, '发送').click(),
        ]);
        assert.equal(response.status(), 200);
        const { ok, result } = await response.json();
        assert.equal(ok, true);
        assert.ok(result.messageId && result.conversationId);
        thread ??= result.conversationId;
        assert.equal(result.conversationId, thread);
        const matches = (await ipc('conversations.list', { from: inbox })).conversations
          .filter(row => row.legacyConversationId === thread && row.peer === target);
        assert.equal(matches.length, 1);
        document ??= matches[0].conversationId;
        assert.equal(document, matches[0].conversationId);
        ids.push(result.messageId);
        return { mid: result.messageId, question, answer };
      };
      const record = async item => {
        const reply = await answer(item);
        ids.push(reply.id);
        const receipt = { ...item, reply };
        const history = await entries();
        assert.ok(sameExchange({ thread, inbox, target }, history, receipt));
        assert.equal(new Set(ids).size, ids.length);
        assert.deepEqual(history.filter(row => ids.includes(row.messageId)).map(row => row.messageId), ids);
        return receipt;
      };
      const row = id => chat.locator('[data-message-id="' + id + '"]');
      const received = async item => {
        await row(item.reply.id).getByText(item.answer, { exact: true }).first().waitFor();
        assert.equal(await row(item.reply.id).count(), 1);
        assert.equal(await row(item.mid).count(), 1);
      };
      const exchange = async pair => {
        const receipt = await record(await submit(pair));
        await received(receipt);
        console.log('reply pairs', ids.length / 2, 'verified using isolated worker delivery');
      };
      if (code === 'F18.03') {
        await check('action', async () => {
          await button(bar(page), /^动态/).click();
          await openTargetChat(page, name);
          await box.waitFor();
          assert.equal(count('message.send'), 0);
          for (const method of writeMethods) assert.equal(count(method), 0);
        });
      }
      if (!await check('action', () => exchange(pairs[0]))) return;
      await button(bar(page), /^动态/).click();
      await recentConversation(page, document).click();
      await check('outcome', async () => {
        await chat.getByText(pairs[0][1], { exact: true }).first().waitFor();
        for (const pair of pairs.slice(1)) await exchange(pair);
        assert.equal(count('message.send'), pairs.length);
        for (const method of writeMethods) assert.equal(count(method), 0);
      });
      if (code === 'F21.03') await check('outcome', async () => {
        const startRows = await entries();
        assert.ok(startRows.some(row => row.messageId === ids[0]));
        const initial = count('message.send');
        const prefix = '这是同一项工作进展的准备材料，先按已确认的报告范围核对。'.repeat(5);
        const length = await submit([prefix + '这份报告的篇幅是多少？', '采用三页正文。']);
        const work = await submit([prefix + '另一个问题，初稿怎样分工？', '由编辑撰写，审阅人复核。']);
        const actors = { inbox, target, thread };
        const padding = await fillPage(ipc, actors);
        const last = await record(work);
        const first = await record(length);
        recheckLocations = await replyLocations({ page, ipc, actors, id: document, prompts: [first, last], padding });
        assert.equal(count('message.send'), initial + 2);
        block('outcome', 'Only the recipient can confirm actual use of an answer');
      });
      if (code === 'F21.02') await check('recovery', async () => {
        const initial = count('message.send');
        const item = await submit(['接上题，再说一遍排第一的饮品。', '排第一的是咖啡。']);
        const offline = page.context();
        let receipt;
        await offline.setOffline(true);
        try {
          await page.waitForFunction(() => !navigator.onLine);
          receipt = await record(item);
          assert.equal(await row(receipt.reply.id).count(), 0);
        } finally {
          await offline.setOffline(false);
        }
        await page.waitForFunction(() => navigator.onLine);
        await received(receipt);
        await delay(2500);
        assert.equal(count('message.send'), initial + 1);
        assert.ok(sameExchange({ thread, inbox, target }, await entries(), receipt));
        console.log('sent before disconnect', { deliveries: 1, replies: 1, autoResends: 0 });
      });
      await check('recovery', async () => {
        const before = (await entries()).map(row => row.messageId);
        const text = '断线时请检查这条消息';
        const originalPage = recheckLocations && await page.evaluateHandle(() => window.document);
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
        await page.waitForFunction(() => navigator.onLine);
        await delay(5000);
        if (recheckLocations) {
          try {
            await recheckLocations();
            assert.ok(await originalPage.evaluate(node => node === window.document).catch(() => false));
            console.log('both original questions located after reconnect in the same document');
          } finally {
            await originalPage.dispose();
          }
        } else if (code === 'F21.03') {
          block('recovery', 'Question locations were not confirmed before the interruption');
        }
        assert.equal(count('message.send'), sendCount + 1);
        assert.deepEqual((await entries()).map(row => row.messageId), before);
        for (const method of writeMethods) assert.equal(count(method), 0);
      });
      if (code === 'F18.03') block('outcome', 'controlled worker only, model inference requires a designated provider');
    });
  });
}
