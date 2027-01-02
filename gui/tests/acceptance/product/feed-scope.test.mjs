import assert from 'node:assert/strict';
import { test } from 'vitest';
import { watchOrganization } from './feed-scope.mjs';

function fixture() {
  const root = document.createElement('div');
  root.innerHTML = `<div class="app-sidebar"><span class="org-pill__name">甲</span></div>
    <div data-page="feed"><article data-block-key="a/1"></article></div>`;
  document.body.append(root);
  const label = root.querySelector('.org-pill__name');
  const card = root.querySelector('article');
  const feed = root.querySelector('[data-page]');
  const watch = watchOrganization([{ name: '甲', allowed: ['a/1', 'a/2'] }, { name: '乙', allowed: [] }]);
  return { label, card, feed, watch, root };
}

test('a late card from the previous organization fails even after the next refresh removes it', async () => {
  const { label, card, feed, watch, root } = fixture();
  try {
    card.remove();
    label.textContent = '乙';
    await Promise.resolve();
    feed.append(card);
    await Promise.resolve();
    card.remove();
    assert.equal(watch.valid('乙'), false);
  } finally {
    watch.stop();
    root.remove();
  }
});

test('the old organization can keep its own posts until the selector switches', async () => {
  const { label, card, feed, watch, root } = fixture();
  try {
    card.dataset.blockKey = 'a/2';
    await Promise.resolve();
    assert.equal(watch.valid('乙'), false);
    label.textContent = '乙';
    card.remove();
    await Promise.resolve();
    assert.equal(watch.valid('乙'), true);
    label.textContent = '甲';
    feed.append(card);
    assert.equal(watch.valid('甲'), true);
    card.dataset.blockKey = 'personal/1';
    assert.equal(watch.valid('甲'), false);
  } finally {
    watch.stop();
    root.remove();
  }
});
