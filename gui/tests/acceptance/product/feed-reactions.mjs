/**
 * #3114 F25.03. The inline bookmark and filter let us measure independent
 * effects even when the specified menus are absent. A fallback path never
 * earns a PASS for the requested action.
 */
import assert from 'node:assert/strict';
import { waitFor } from '../support/home.mjs';
import { productFeed } from './feed-session.mjs';

const like = 'feed.blocks.like.set';
const save = 'feed.blocks.save.set';
const likeButton = card => card.getByRole('button', { name: /^(喜欢|点赞)/ });
const bookmark = card => card.getByRole('button', { name: /^(取消)?收藏/ });

async function setBookmark(page, card, saved) {
  await likeButton(card).hover();
  const more = card.getByRole('button', { name: /更多|动态菜单/ });
  if (await more.isVisible()) {
    await more.click();
    await page.getByRole('menuitem', { name: saved ? '收藏' : '取消收藏', exact: true }).click();
    const description = saved ? '已收藏' : '未收藏';
    await waitFor(async () => await more.isEnabled() && await more.getAttribute('aria-description') === description,
      'bookmark confirmed on the original post', 5000);
    return true;
  }
  await bookmark(card).click();
  return false;
}

async function checkList(page, feed, list, expected) {
  const label = { liked: /^(我赞过的|点赞)$/, saved: /^(我的收藏|收藏)$/, all: '全部' }[list];
  const header = page.locator('.app-main > .ui-shell-page');
  const mine = header.getByRole('button', { name: '我的', exact: true });
  const useMine = await mine.isVisible();
  if (useMine && list === 'all') {
    await header.getByRole('tab', { name: '全部', exact: true }).click();
  } else {
    const toggle = useMine ? mine : header.getByRole('button', { name: '筛选', exact: true });
    await toggle.click();
    await page.getByRole('menuitem', { name: label, exact: true }).click();
  }
  if (list !== 'all') await header.getByRole('heading', { name: label }).waitFor();
  if (!expected.length) await feed.getByText('暂无符合筛选的动态。', { exact: true }).waitFor();
  const keys = feed.locator('[data-block-key]');
  await waitFor(async () => await keys.count() === expected.length, 'filtered post count', 8000);
  const actual = await keys.evaluateAll(rows => rows.map(row => row.dataset.blockKey));
  assert.deepEqual(actual.sort(), expected.map(post => post.conversationId + '/' + post.blockId).sort());
  return useMine;
}

async function verifyPost(call, ref, card, liked, saved) {
  await waitFor(async () => await likeButton(card).getAttribute('aria-pressed') === String(liked),
    'like state on the original post', 5000);
  assert.equal(await likeButton(card).locator('.feed-card__count').innerText(), String(Number(liked)));
  if (await bookmark(card).isVisible()) {
    await waitFor(async () => await bookmark(card).getAttribute('aria-pressed') === String(saved),
      'bookmark state on the original post', 5000);
  }
  const { item } = await call('feed.blocks.get', ref);
  assert.equal(item.conversationId, ref.conversationId);
  assert.equal(item.blockId, ref.blockId);
  assert.deepEqual([item.liked, item.likeCount, item.saved], [liked, Number(liked), saved]);
}

async function verify({ page, feed, cards, posts, call, proxy }, check) {
  const [target, other] = cards;
  const [post, control] = posts;
  const matches = ({ params }) =>
    params.conversationId === post.conversationId && params.blockId === post.blockId;
  const writes = () => proxy.posts.filter(entry => entry.method === like || entry.method === save);
  const position = async () => (await target.boundingBox()).y;
  const scrollToTarget = async () => {
    await likeButton(target).scrollIntoViewIfNeeded();
    return position();
  };
  const state = async (liked, saved, top) => {
    await verifyPost(call, post, target, liked, saved);
    await verifyPost(call, control, other, false, false);
    assert.ok(Math.abs(await position() - top) < 2, 'post remained at the same scroll position');
    assert.equal(await feed.locator('[data-block-key]').count(), posts.length);
  };
  const menus = [];
  const lists = async (liked, saved) => {
    menus.push(await checkList(page, feed, 'liked', liked ? [post] : []));
    menus.push(await checkList(page, feed, 'saved', saved ? [post] : []));
    await checkList(page, feed, 'all', posts);
  };

  const top = await scrollToTarget();
  await state(false, false, top);
  const recovered = await check('recovery', async () => {
    await likeButton(target).click();
    await waitFor(() => proxy.dropped.length === 1, 'real like response lost', 5000);
    const { response, request } = proxy.dropped[0];
    assert.equal(response.result.liked, true);
    assert.ok(matches(request));
    const firstWrite = proxy.posts.findIndex(entry => entry.id === request.id && entry.method === like);
    assert.ok(firstWrite >= 0);
    await waitFor(() => proxy.posts.slice(firstWrite + 1)
      .some(entry => entry.method === 'feed.blocks.get' && matches(entry)), 'original post reread', 8000);
    await state(true, false, top);
    assert.equal(writes().length, 1);
  });
  if (!recovered) return;
  await check('outcome', async () => {
    menus.push(await setBookmark(page, target, true));
    await state(true, true, top);
    await lists(true, true);

    const beforeUnlike = await scrollToTarget();
    await likeButton(target).click();
    await state(false, true, beforeUnlike);
    await lists(false, true);

    const beforeUnsave = await scrollToTarget();
    menus.push(await setBookmark(page, target, false));
    await state(false, false, beforeUnsave);
    await lists(false, false);
    await state(false, false, await scrollToTarget());
    assert.ok(writes().every(matches));
    assert.deepEqual(writes().map(({ method, params }) => [method, params.liked ?? params.saved]),
      [[like, true], [save, true], [like, false], [save, false]]);
  });
  await check('action', async () => {
    assert.equal(menus.length, 8);
    assert.ok(menus.every(Boolean), 'bookmark in the post menu and lists under 我的');
  });
}

await productFeed('F25.03', (visit, check) =>
  visit({ count: 7, dropMethod: like }, session => verify(session, check)));
