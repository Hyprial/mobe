/** F25.04. The visible organization and the tag must both match the source keys. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { sidebarPill } from '../org/org-page.mjs';
import { waitFor } from '../support/home.mjs';
import { bar, button, desktop, feedPage, from } from './journey.mjs';
import { prepareNotices } from './notices.mjs';

const tag = '范围核对';
const keys = items => items.map(item => item.conversationId + '/' + item.blockId).sort();

async function control(ipc, filter) {
  const params = { from, limit: 20, ...filter };
  const list = await ipc('feed.blocks.list', { ...params, list: 'all' });
  const query = { ...params };
  let recovery;
  await waitFor(async () => {
    recovery = await ipc('feed.blocks.recover', query);
    if (recovery.ticket) query.ticket = recovery.ticket;
    return recovery.state !== 'syncing';
  }, 'feed coverage', 30000);
  if (!['complete', 'unpaired'].includes(recovery.state) || recovery.nextCursor || list.nextCursor) throw new Error('incomplete read');
  const expected = keys(list.items);
  assert.deepEqual(keys(recovery.items), expected);
  return expected;
}

async function seed(ipc, orgs) {
  const { agent } = await ipc('agent.create', { name: 'feed-scope' });
  const personal = [];
  for (let index = 0; index < 3; index++) {
    const { conversationId } = await ipc('conversations.create', {
      from, title: '可读讨论 ' + index, members: [agent.agentId], idempotencyKey: randomUUID(),
    });
    const message = '同标签的个人内容 ' + index;
    const { messageId: blockId } = await ipc('conversations.post', {
      from, conversationId, kind: 'recap', message, summary: message, tags: [tag], idempotencyKey: randomUUID(),
    });
    const post = { from, conversationId, blockId };
    assert.equal((await ipc('feed.blocks.publish', { ...post, published: true })).published, true);
    const { item } = await ipc('feed.blocks.get', post);
    assert.equal(item.org, null);
    assert.equal(item.message, message);
    personal.push(post);
  }
  assert.equal((await ipc('feed.blocks.like.set', { ...personal[0], liked: true })).liked, true);
  const available = keys(personal);
  assert.deepEqual(await likes(ipc), keys(personal.slice(0, 1)));
  for (const { org } of orgs) assert.deepEqual(await likes(ipc, org), []);
  assert.equal(new Set(personal.map(post => post.conversationId)).size, 3);
  for (const filter of [{}, { tag }]) {
    assert.deepEqual(await control(ipc, filter), available);
    for (const { org } of orgs) assert.deepEqual(await control(ipc, { org, ...filter }), []);
  }
  console.log('scope seeded', available.length, orgs.length);
  return { orgs, available };
}

async function likes(ipc, org) {
  const list = await ipc('feed.blocks.list', { from, list: 'liked', limit: 20, ...(org ? { org } : {}) });
  if (list.nextCursor) throw new Error('incomplete likes');
  return keys(list.items);
}

async function switchOrg(page, target, change) {
  const switcher = page.getByRole('group', { name: '切换组织' });
  const selected = switcher.locator('[data-org="' + target.org + '"]');
  if (change) {
    await sidebarPill(page).click();
    await button(selected, target.name).click();
    await switcher.waitFor({ state: 'hidden' });
  }
  await sidebarPill(page).click();
  await selected.locator('button[aria-current="true"]').waitFor();
  assert.equal(await switcher.locator('[data-org] button[aria-current="true"]').count(), 1);
  await page.keyboard.press('Escape');
  await switcher.waitFor({ state: 'hidden' });
}

async function visible(page) {
  const feed = feedPage(page);
  const cards = feed.locator('[data-block-key]');
  await feed.waitFor();
  await waitFor(async () => (await cards.count()) > 0 ||
    await feed.getByText(/当前仅显示本机动态|还没有动态|暂无动态|暂无符合筛选的动态/).first().isVisible(), 'scope results', 8000);
  return cards.evaluateAll(rows => rows.map(row => row.dataset.blockKey).sort());
}

async function run(session, check) {
  const { page, ipc, fixture: { orgs, available } } = session;
  const requests = [];
  page.on('requestfinished', request => {
    if (request.method() !== 'POST') return;
    if (!/\/feed\.blocks\.(recover|list)$/.test(request.url())) return;
    const params = request.postDataJSON();
    requests.push({ org: params.org ?? null, tag: params.tag ?? null, list: params.list ?? 'all' });
  });
  const header = page.locator('.app-main > .ui-shell-page');
  const afterRead = async (act, match) => {
    const before = requests.length;
    await act();
    await waitFor(() => requests.slice(before).some(match), 'read after changing the filter', 8000);
    return visible(page);
  };
  const filter = async name => {
    await button(header, '筛选').click();
    await page.getByRole('menuitem', { name, exact: true }).click();
  };
  await switchOrg(page, orgs[0], false);
  const initial = await afterRead(() => button(bar(page), /^动态/).click(), row => !row.tag);
  const liked = await afterRead(() => filter('我赞过的'), row => row.list === 'liked');
  const tagButton = button(feedPage(page), /只看 #范围核对/).first();
  const usingTag = await tagButton.isVisible();
  const matches = row => usingTag ? row.tag === tag : !row.tag && row.list !== 'liked';
  const first = await afterRead(() => usingTag ? tagButton.click() : filter('全部'), matches);
  const expected = await control(ipc, { org: orgs[0].org });
  const likedScope = await likes(ipc, orgs[0].org);
  await check('outcome', async () => {
    assert.deepEqual({ initial, liked }, { initial: expected, liked: likedScope });
  });
  for (const [index, target] of [orgs[0], orgs[1], orgs[0]].entries()) {
    const ids = !index ? first : await afterRead(() => switchOrg(page, target, true), matches);
    const selected = requests.filter(matches).at(-1);
    const selectedKeys = await control(ipc, { org: target.org, ...(usingTag ? { tag } : {}) });
    console.log('scope comparison', target.name, index, selected.org === target.org, usingTag,
      ids.length, ids.every(id => available.includes(id)), selectedKeys.length);
    await check('outcome', async () => assert.deepEqual(ids, selectedKeys));
  }
  if (usingTag) {
    const cleared = await afterRead(() => button(header, '退出筛选').click(), row => !row.tag);
    await check('outcome', async () => assert.deepEqual(cleared, expected));
  }
}

export async function scopeChecks(check) {
  for (const names of [['甲范围', '乙范围'], ['乙范围', '甲范围']]) {
    await desktop({
      prepare: root => prepareNotices(root, 0, names),
      seed,
    }, session => run(session, check));
  }
}
