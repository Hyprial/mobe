/** F26.01. Two recaps have the same text. Trace the highlighted message ID and real animation timings. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { flashCount } from './reader-evidence.mjs';
import { verifyReader } from './shared-post.mjs';
import { openDraft, startDraft } from './draft-dialog.mjs';
import { button, postCard, product } from './journey.mjs';
import { item, text, verifySingle, writer } from './publication.mjs';
import { openList, room, thread } from './post-room.mjs';

async function locate(page, action, id, ...others) {
  await action.click();
  const row = item(page, id);
  const highlighted = page.locator('.chat-message--highlight');
  await row.and(highlighted).waitFor();
  const until = performance.now() + 4000;
  assert.equal(await highlighted.count(), 1);
  for (const other of others) {
    assert.notEqual(id, other);
    assert.equal(await item(page, other).and(highlighted).count(), 0);
  }
  const actual = await row.evaluate(async el => {
    const rect = el.getBoundingClientRect();
    const onScreen = rect.bottom > 0 && rect.top < innerHeight && rect.right > 0 && rect.left < innerWidth;
    const matches = el.getAnimations({ subtree: true }).map(async animation => {
      const { effect } = animation;
      const node = effect.target;
      const timing = effect.getTiming();
      const frames = effect.getKeyframes();
      const pseudo = effect.pseudoElement;
      const overlay = ['::before', '::after'].includes(pseudo);
      const background = !pseudo && frames.every(frame => frame.backgroundColor !== undefined);
      const target = node?.matches('.chat-message__bubble, .chat-recap') &&
        node.closest('[data-message-id]') === el && node.getClientRects().length > 0 &&
        node.checkVisibility({ visibilityProperty: true, opacityProperty: true }) &&
        (background || (overlay && !['none', 'normal'].includes(getComputedStyle(node, pseudo).content)));
      if (!target) return { target: false };
      const active = animation.playState === 'running' && animation.playbackRate > 0;
      const finished = active && await Promise.race([
        animation.finished.then(() => true, () => false),
        new Promise(resolve => setTimeout(() => resolve(false), 3500)),
      ]);
      return {
        target, active, finished, duration: timing.duration, repeats: timing.iterations,
        frames: frames.map(frame => background ? frame.backgroundColor : frame.opacity ?? frame.backgroundColor ?? ''),
        offsets: frames.map(frame => frame.computedOffset),
      };
    });
    return { id: el.dataset.messageId, onScreen, animations: await Promise.all(matches) };
  });
  assert.ok(actual.onScreen && actual.id === id);
  const pulses = flashCount(actual.animations);
  console.log('target matched', { effects: actual.animations.length, highlights: actual.animations.filter(a => a.target).length, pulses });
  assert.ok(performance.now() < until);
  await row.and(highlighted).waitFor({ state: 'detached', timeout: Math.max(1, until - performance.now()) });
  assert.ok(await row.isVisible());
  return pulses;
}

async function publishPair(session) {
  const { page, originals: [original], group } = session;
  const first = await openDraft(page);
  await first.body.fill(text);
  await button(first.dialog, '确认发布').click();
  await first.dialog.waitFor({ state: 'hidden' });
  const latest = async () => (await session.history()).filter(row => row.message === text);
  const initial = await latest();
  assert.equal(initial.length, 1);
  assert.ok(!initial[0].replyTo);
  const source = item(page, original.messageId);
  await source.hover();
  const quote = button(source, /引用到动态|引用发动态|发动态/);
  if (await quote.count()) await quote.click();
  else {
    await button(source, /更多|菜单/).click();
    await page.getByRole('menuitem', { name: /引用到动态|发动态/ }).click();
  }
  const dialog = page.getByRole('dialog').filter({ has: button(page, '确认发布') });
  await dialog.getByText(original.message, { exact: true }).waitFor();
  await dialog.getByRole('textbox', { name: /正文/ }).fill(text);
  await button(dialog, '确认发布').click();
  await dialog.waitFor({ state: 'hidden' });
  const rows = await latest();
  assert.equal(rows.length, 2);
  const direct = rows.find(row => row.messageId === initial[0].messageId);
  const quoted = rows.find(row => row.messageId !== initial[0].messageId);
  assert.ok(direct && !direct.replyTo);
  assert.equal(quoted?.replyTo?.messageId, original.messageId);
  const refs = [direct, quoted].map(row => ({ conversationId: group, blockId: row.messageId }));
  for (const ref of refs) assert.equal((await verifySingle(session, ref)).message, text);
  return refs;
}

async function fromCorner(page, ref, ...others) {
  await openList(page);
  const card = postCard(page, ref);
  await card.hover();
  const arrow = button(card, /^在对话中查看/);
  assert.equal(await arrow.count(), 1);
  await arrow.focus();
  const corner = await arrow.evaluate(node => {
    const target = node.getBoundingClientRect();
    const parent = node.closest('[data-block-key]').getBoundingClientRect();
    const style = getComputedStyle(node);
    return Number(style.opacity) > 0 && target.width > 0 && target.height > 0 &&
      target.left > parent.left + parent.width / 2 && target.top < parent.top + parent.height / 2;
  });
  assert.ok(corner);
  const trigger = button(card, /^(更多|动态菜单)/);
  await trigger.click();
  const menu = card.getByRole('menu');
  await menu.waitFor();
  assert.equal(await trigger.getAttribute('aria-expanded'), 'true');
  assert.equal(await menu.getByRole('menuitem', { name: /定位|查看对话|在对话中查看|回到群/ }).count(), 0);
  await page.keyboard.press('Escape');
  await menu.waitFor({ state: 'hidden' });
  return locate(page, arrow, ref.blockId, ...others);
}

async function realPublications(check, block) {
  await writer(async session => {
    const { page, originals: [original] } = session;
    if (!await startDraft(page).isVisible()) {
      block('action', 'Direct publication unavailable. Existing two-step cards are controls.');
      block('outcome', 'Cannot compare the direct and referenced posts before direct publication is available.');
      return;
    }
    let refs;
    const published = await check('action', async () => { refs = await publishPair(session); });
    if (!published) return block('outcome', 'The two original publications were not established');
    const [direct, quoted] = refs;
    let first;
    await check('action', async () => {
      first = await fromCorner(page, direct, quoted.blockId, original.messageId);
    });
    await check('outcome', async () => {
      const second = await fromCorner(page, quoted, original.messageId, direct.blockId);
      const citation = item(page, quoted.blockId).locator('[data-quote-id="' + original.messageId + '"]');
      const third = await locate(page, citation, original.messageId, quoted.blockId, direct.blockId);
      assert.deepEqual([first, second, third], [2, 2, 2]);
    });
  });
}

await product('F26.01', async ({ check, block }) => {
  await room(async session => {
    const { page, cards: [card], posts: [ref, other] } = session;
    const { parent, child } = await thread(session);
    let pulses;
    await check('action', async () => {
      pulses = await locate(page, button(card, /^在对话中查看/), ref.blockId, other.blockId);
    });
    await check('outcome', async () => {
      await delay(1200);
      const nested = await locate(page, item(page, child).locator('[data-quote-id]'), parent, child);
      await delay(1200);
      const root = await locate(page, item(page, parent).locator('[data-quote-id]'), ref.blockId, other.blockId);
      assert.deepEqual([pulses, nested, root], [2, 2, 2]);
    });
  }, { same: true });
  await realPublications(check, block);
  await verifyReader('locate', check, block);
});
