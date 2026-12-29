/** Same Chrome tab and launcher origin across A, B and A, each operator in its own isolated home. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { launchBrowser } from '../support/browser.mjs';
import { ipcCall } from '../support/daemon.mjs';
import { freePort } from '../support/ipc-proxy.mjs';
import { sidebarPill } from '../org/org-page.mjs';
import { close, commentScope, input, open } from './feed-comments.mjs';
import { inSameTab } from './feed-session.mjs';
import { postCard } from './journey.mjs';
import { openList } from './post-room.mjs';

const [writerRoot, readerRoot, conversationId, blockId, org] = process.argv.slice(2);
const target = { conversationId, blockId };
const note = '未提交的评论 ' + randomUUID();

async function operator(root) {
  const ipc = (method, params = {}) => ipcCall(join(root, 'state', 'daemon.sock'), method, params);
  const login = await ipc('onboarding.status');
  assert.ok(login.authenticated && login.deviceReady && !login.loginExpired && login.owner);
  const from = 'user:' + login.owner;
  return { root, from, ipc, call: (method, params) => ipc(method, { ...params, from }) };
}

async function source(actor) {
  const { ipc, call, from } = actor;
  const [status, orgs, view, listing, detail] = await Promise.all([
    ipc('onboarding.status'), ipc('org.list'), call('conversations.get', { conversationId }),
    call('feed.blocks.list', { list: 'all', org }), call('feed.blocks.get', target),
  ]);
  const current = orgs.orgs.filter(row => row.current === true);
  const matching = row => row?.conversationId === conversationId && row.blockId === blockId && row.org === org;
  if (!status.authenticated || !status.deviceReady || status.loginExpired || 'user:' + status.owner !== from ||
      current.length !== 1 || current[0].org !== org || view.self !== from || view.conversationId !== conversationId ||
      listing.items.filter(matching).length !== 1 || !matching(detail.item)) return null;
  return detail.item;
}

async function exercise(page, port, writer, reader) {
  const writes = [];
  page.on('request', request => {
    if (new URL(request.url()).pathname.endsWith('/conversations.post')) writes.push(true);
  });
  const audience = { ...target, org, owner: writer.from, member: reader.from };
  return commentScope(audience, note, async (who, enter) => {
    const actor = who === writer.from ? writer : reader;
    return inSameTab({ page, port, root: actor.root }, async () => {
      const item = await source(actor);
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
      if (original.length !== 1 || !await source(actor)) return null;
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
