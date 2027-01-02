/** F25.04. The visible organization and the tag must both match the source keys. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { sidebarPill } from '../org/org-page.mjs';
import { waitFor } from '../support/home.mjs';
import { bar, button, feedPage, inBrowser } from './journey.mjs';
import { joinedAccounts } from './notices.mjs';

const tag = '范围核对';
const keys = items => items.map(item => item.conversationId + '/' + item.blockId).sort();

async function control({ call }, filter) {
  const params = { limit: 20, ...filter };
  const list = await call('feed.blocks.list', { ...params, list: 'all' });
  const query = { ...params };
  let recovery;
  await waitFor(async () => {
    recovery = await call('feed.blocks.recover', query);
    if (recovery.ticket) query.ticket = recovery.ticket;
    return recovery.state !== 'syncing';
  }, 'feed coverage', 30000);
  if (!['complete', 'unpaired'].includes(recovery.state) || recovery.nextCursor || list.nextCursor) throw new Error('incomplete read');
  const expected = keys(list.items);
  assert.deepEqual(keys(recovery.items), expected);
  return expected;
}

async function seed(actor, orgs) {
  const { ipc, from } = actor;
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
  assert.deepEqual(await likes(actor), keys(personal.slice(0, 1)));
  for (const { org } of orgs) assert.deepEqual(await likes(actor, org), []);
  assert.equal(new Set(personal.map(post => post.conversationId)).size, 3);
  for (const filter of [{}, { tag }]) {
    assert.deepEqual(await control(actor, filter), available);
    for (const { org } of orgs) assert.deepEqual(await control(actor, { org, ...filter }), []);
  }
  console.log('scope seeded', available.length, orgs.length);
}

async function likes({ call }, org) {
  const list = await call('feed.blocks.list', { list: 'liked', limit: 20, ...(org ? { org } : {}) });
  if (list.nextCursor) throw new Error('incomplete likes');
  return keys(list.items);
}

async function publishGroup({ a, b, org }) {
  const { agent } = await a.ipc('agent.create', { name: 'shared-scope' });
  const { conversationId } = await a.call('conversations.create', {
    title: '组织讨论', members: [agent.agentId], idempotencyKey: randomUUID(),
  });
  await a.call('conversations.members.add', {
    conversationId, member: 'org/' + org + '/' + b.from, idempotencyKey: randomUUID(),
  });
  const posts = [];
  for (const label of [tag, '其他']) {
    const message = '已发布的群小结 ' + label;
    const { messageId: blockId } = await a.call('conversations.post', {
      conversationId, kind: 'recap', message, summary: message, tags: [label], idempotencyKey: randomUUID(),
    });
    const post = { conversationId, blockId };
    assert.equal((await a.call('feed.blocks.publish', { ...post, published: true })).published, true);
    assert.equal((await a.call('feed.blocks.get', post)).item.org, org);
    posts.push(post);
  }
  assert.equal((await a.call('feed.blocks.like.set', { ...posts[0], liked: true })).liked, true);
  assert.deepEqual(await control(a, { org }), keys(posts));
  assert.deepEqual(await control(a, { org, tag }), keys([posts[0]]));
  assert.deepEqual(await likes(a, org), keys([posts[0]]));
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

async function verifyVisible(page, expected, state) {
  const feed = feedPage(page);
  const cards = feed.locator('[data-block-key]');
  await feed.waitFor();
  const empty = state === 'unpaired' ? feed.getByText('当前仅显示本机动态。', { exact: true })
    : feed.getByText(/还没有动态|暂无动态|暂无符合筛选的动态/).first();
  await waitFor(async () => await cards.count() === expected.length &&
    (expected.length > 0 || await empty.isVisible()), 'scope results', 8000);
  assert.deepEqual(await cards.evaluateAll(rows => rows.map(row => row.dataset.blockKey).sort()), expected);
}

export function watchOrganization(scopes) {
  let leaked = false;
  const sample = () => {
    const labels = document.querySelectorAll('.app-sidebar .org-pill__name');
    const name = labels.length === 1 ? labels[0].textContent.trim() : null;
    const scope = scopes.find(row => row.name === name);
    const cards = document.querySelectorAll('[data-page="feed"] [data-block-key]');
    if (Array.from(cards).some(card => !scope?.allowed.includes(card.dataset.blockKey))) leaked = true;
    return name;
  };
  const observer = new MutationObserver(sample);
  observer.observe(document.body, { attributes: true, childList: true, characterData: true, subtree: true });
  sample();
  return { valid: name => sample() === name && !leaked, stop: () => observer.disconnect() };
}

async function run(page, actor, [first, second], usingTag) {
  assert.notEqual(first.name, second.name);
  const scopes = [];
  for (const { org, name } of [first, second]) scopes.push({ org, name, allowed: await control(actor, { org }) });
  const watch = await page.evaluateHandle(watchOrganization, scopes);
  let latest;
  const origin = new URL(page.url()).origin;
  const record = request => {
    const url = new URL(request.url());
    if (request.method() !== 'POST' || request.frame() !== page.mainFrame()) return;
    if (url.origin !== origin || !/^\/daemon\/request\/feed\.blocks\.(recover|list)$/.test(url.pathname)) return;
    const params = request.postDataJSON();
    if (params.cursor !== undefined || params.conversationId !== undefined || params.blockId !== undefined) return;
    const read = { method: url.pathname.split('/').at(-1), params };
    latest = read;
    request.response().then(async response => {
      if (response?.status() === 200) read.body = await response.json();
    }).catch(() => {});
  };
  const header = page.locator('.app-main > .ui-shell-page');
  const afterRead = async (act, { org, tag, list = 'all' }) => {
    const expected = list === 'liked' ? await likes(actor, org) : await control(actor, { org, tag });
    const before = latest;
    await act();
    const { name } = scopes.find(scope => scope.org === org);
    await waitFor(async () => {
      const read = latest;
      if (read === before || !read.body || read.params.org !== org || read.params.tag !== tag ||
        (read.params.list ?? 'all') !== list || read.body.result?.state === 'syncing') return false;
      const { method, body } = read;
      assert.ok(body.ok && body.method === method && body.schemaVersion === 1 && body.dispatch === 'dispatched');
      if (method === 'feed.blocks.recover') assert.ok(['complete', 'unpaired'].includes(body.result.state));
      assert.ok(!body.result.nextCursor && !body.result.partial && Array.isArray(body.result.items));
      assert.deepEqual(keys(body.result.items), expected);
      await verifyVisible(page, expected, body.result.state);
      assert.ok(await watch.evaluate((observer, name) => observer.valid(name), name), 'card outside the active organization');
      return latest === read;
    }, 'organization and filter request', 8000);
  };
  const filter = async name => {
    await button(header, '筛选').click();
    await page.getByRole('menuitem', { name, exact: true }).click();
  };
  page.on('request', record);
  try {
    await switchOrg(page, first, false);
    await afterRead(() => button(bar(page), /^动态/).click(), { org: first.org });
    await afterRead(() => filter('我赞过的'), { org: first.org, list: 'liked' });
    const scope = usingTag ? { tag } : {};
    const apply = usingTag ? () => button(feedPage(page), /只看 #范围核对/).click() : () => filter('全部');
    await afterRead(apply, { org: first.org, ...scope });
    for (const target of [second, first]) {
      await afterRead(() => switchOrg(page, target, true), { org: target.org, ...scope });
    }
    if (usingTag) {
      await afterRead(() => button(header, '退出筛选').click(), { org: first.org });
    }
  } finally {
    page.off('request', record);
    await watch.evaluate(observer => observer.stop());
    await watch.dispose();
  }
}

export async function scopeChecks(steps) {
  await joinedAccounts(steps, (lab, { check }) => check('outcome', async () => {
    const { a, browser, org } = lab;
    const second = await a.ipc('org.create', { name: '乙范围', spaceId: randomUUID() });
    assert.notEqual(org, second.org);
    assert.equal((await a.ipc('org.use', { org })).current, org);
    const { orgs } = await a.ipc('org.list');
    const targets = [org, second.org].map(id => {
      const rows = orgs.filter(row => row.org === id);
      assert.equal(rows.length, 1);
      return rows[0];
    });
    const visit = async (order, usingTag) => {
      assert.equal((await a.ipc('org.use', { org: order[0].org })).current, order[0].org);
      await inBrowser({ root: a.root, socket: a.socket, browser, visit: ({ page }) => run(page, a, order, usingTag) });
    };
    await seed(a, targets);
    await visit(targets, false);
    await publishGroup(lab);
    assert.deepEqual(await control(a, { org: second.org }), []);
    assert.deepEqual(await control(a, { org: second.org, tag }), []);
    assert.deepEqual(await likes(a, second.org), []);
    await visit(targets, true);
    await visit([targets[1], targets[0]], false);
  }));
}
