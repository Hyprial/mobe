/** Same Chrome tab and launcher origin across A, B and A, each operator in its own isolated home. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { launchBrowser } from '../support/browser.mjs';
import { operator, source } from './reader-identity.mjs';
import { freePort } from '../support/ipc-proxy.mjs';
import { sidebarPill } from '../org/org-page.mjs';
import { close, commentScope, input, open } from './feed-comments.mjs';
import { inSameTab } from './feed-session.mjs';
import { postCard } from './journey.mjs';
import { openList } from './post-room.mjs';

const [writerRoot, readerRoot, conversationId, blockId, org] = process.argv.slice(2);
const target = { conversationId, blockId };
const note = '未提交的评论 ' + randomUUID();

async function exercise(page, port, writer, reader) {
  const writes = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname.endsWith('/conversations.post')) writes.push(true);
  });
  const audience = { ...target, org, owner: writer.from, member: reader.from };
  return commentScope(audience, note, async (who, enter) => {
    const actor = who === writer.from ? writer : reader;
    return inSameTab({ page, port, root: actor.root }, async () => {
      const item = await source(actor, target, org);
      if (!item) return null;
      await sidebarPill(page).click();
      const switcher = page.getByRole('group', { name: '切换组织' });
      await switcher.locator('[data-org="' + org + '"] button[aria-current="true"]').waitFor();
      if (await switcher.locator('button[aria-current="true"]').count() !== 1) return null;
      await page.keyboard.press('Escape');
      await openList(page);
      const card = postCard(page, item);
      await card.waitFor();
      await open(card);
      if (enter) {
        await input(card).fill(note);
        await close(card);
        await open(card);
      }
      const value = await input(card).inputValue();
      const leaked = await card.locator('.feed-reply__text').filter({ hasText: note }).count() > 0;
      await close(card);
      const { entries } = await actor.call('conversations.history', { conversationId, mode: 'tail', limit: 50 });
      const original = entries.filter(row => row.messageId === blockId && row.message === item.message);
      if (original.length !== 1 || !await source(actor, target, org)) return null;
      return {
        who: actor.from, origin: new URL(page.url()).origin, value, writes: writes.length,
        org: item.org, conversationId: item.conversationId, blockId: item.blockId,
        leaked: leaked || entries.some(row => row.message === note),
      };
    });
  });
}

const writer = await operator(writerRoot);
const reader = await operator(readerRoot);
const browser = await launchBrowser();
try {
  const page = await browser.newPage({ viewport: { width: 1366, height: 820 } });
  page.setDefaultTimeout(15000);
  const verified = await exercise(page, await freePort(), writer, reader);
  console.log(JSON.stringify({ verified }));
} finally {
  await browser.close();
}
