/** F26.01. Two recaps have the same text. Trace the highlighted message ID and real animation timings. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { button, product } from './journey.mjs';
import { item } from './publication.mjs';
import { room, thread } from './post-room.mjs';

async function locate(page, action, id, other) {
  await action.click();
  const row = item(page, id);
  await row.and(page.locator('.chat-message--highlight')).waitFor();
  const actual = await row.evaluate(el => ({
    id: el.dataset.messageId,
    onScreen: el.getBoundingClientRect().bottom > 0 && el.getBoundingClientRect().top < innerHeight,
    animations: el.getAnimations({ subtree: true }).map(a => ({
      repeats: a.effect.getTiming().iterations,
      opacity: a.effect.getKeyframes().map(frame => frame.backgroundColor ?? frame.opacity ?? ''),
    })),
  }));
  assert.ok(actual.onScreen && actual.id === id);
  assert.equal(await item(page, other).and(page.locator('.chat-message--highlight')).count(), 0);
  const pulses = actual.animations.filter(a => a.opacity.some(v => /rgba|^0\./.test(v)))
    .reduce((n, a) => n + a.repeats, 0);
  console.log('target matched', { effects: actual.animations.length, pulses });
  return pulses;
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
    block('recovery', 'Unavailable source and referenced publication require the other participant and F24.02');
  }, { same: true });
});
