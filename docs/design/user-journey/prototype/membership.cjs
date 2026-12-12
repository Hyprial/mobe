'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const {pathToFileURL} = require('node:url');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');

const file = pathToFileURL(path.join(__dirname, 'current.html')).href;
const button = (root, name) => root.getByRole('button', {name, exact: true});

async function expectOwner(page, name) {
  const row = page.locator('.row').filter({has: page.getByText('个人归属', {exact: true})});
  await row.getByText(name, {exact: true}).waitFor();
}

async function writerMembership(page) {
  await page.goto(file + '?viewer=alice');
  await button(page, '加入 / 创建组织').click();
  await button(page.getByRole('dialog'), '创建组织').click();
  await button(page, '和 mobe 对话').click();
  await page.getByRole('button', {name: /^Writer/}).click();
  await button(page, '打开对象面板').click();
  await button(page, '编辑').click();

  await expectOwner(page, '小周');
  for (const [choice, diff, revision] of [['不加入', '不加入', 8], ['Acme', '加入 Acme', 9]]) {
    await button(page, choice).click();
    await button(page, '检查并发布').click();
    await page.getByText('发布前确认', {exact: true}).waitFor();
    await page.getByText('所属组织', {exact: true}).waitFor();
    await page.getByText(diff, {exact: true}).waitFor();
    await button(page, '发布').click();
    await page.getByText('已发布 · cell 版本 r' + revision, {exact: true}).waitFor();
    await page.reload();
    await page.getByRole('button', {name: /^Writer/}).click();
    await button(page, '打开对象面板').click();
    await button(page, '编辑').click();
    await expectOwner(page, '小周');
    await button(page, choice).click();
    await button(page, '检查并发布').click();
    await page.getByText('没有改动', {exact: true}).waitFor();
    await button(page, '返回').last().click();
  }

  await page.reload();
  await page.getByRole('button', {name: /^设计评审群/}).click();
  await button(page, '打开对象面板').click();
  await page.getByText('4 位成员', {exact: true}).waitFor();
  await page.getByRole('button', {name: /添加成员/}).click();
  const writer = page.getByRole('switch', {name: 'Writer · Agent', exact: true});
  assert.equal(await writer.getAttribute('aria-checked'), 'false');
  await writer.click();
  await button(page, '添加').click();
  await page.getByText('5 位成员', {exact: true}).waitFor();
  await page.getByRole('button', {name: /添加成员/}).click();
  assert.equal(await writer.count(), 0);
}

async function memberAgentOwnership(page) {
  await page.goto(file + '?viewer=zhou&org=Acme');
  await page.getByRole('button', {name: /^设计评审群/}).click();
  await button(page, '打开对象面板').click();
  await page.getByRole('button', {name: /添加成员/}).click();
  await page.getByRole('switch', {name: 'Writer · Agent', exact: true}).click();
  await button(page, '添加').click();
  await page.getByText('5 位成员', {exact: true}).waitFor();
  await page.reload();
  await button(page, '新建').click();
  await button(page, '创建 Agent').click();
  await expectOwner(page, '小周');
  await page.getByPlaceholder('例如：Ops').fill('归属验收');
  await button(page, '创建').click();
  await page.reload();
  await page.getByRole('button', {name: /^归属验收/}).click();
  await button(page, '打开对象面板').click();
  await button(page, '编辑').click();
  await expectOwner(page, '小周');
}

async function groupMemberReply(page) {
  await page.goto(file + '?viewer=zhou&org=Acme');
  await button(page, '动态').click();
  const post = page.locator('article.feedcard').filter({hasText: '对比了直连、中继和 CDN'}).first();
  await button(post, '评论').click();
  const composer = post.getByRole('textbox', {name: '续写这段对话'});
  const message = '明早看原型时，也看一下共享记忆怎么更新。';
  await composer.fill(message);
  await composer.press('Enter');
  await post.getByRole('button', {name: /^在对话中查看/}).click();
  await page.getByText(message, {exact: true}).first().waitFor();
}

async function feedReader(page) {
  const roleURL = file + '?viewer=zhou&org=Acme';
  await page.goto(roleURL);
  await button(page, '动态').click();
  const post = page.locator('article.feedcard').filter({hasText: '对比了直连、中继和 CDN'}).first();
  await post.waitFor();
  const id = await post.getAttribute('data-post-id');
  const roleKey = await page.evaluate(() => window.MobeDec8Unread.status().roleKey);
  const fixture = await page.evaluate(key => JSON.parse(localStorage.getItem(key)), roleKey);
  assert.equal(fixture.state.org, 'Acme');
  const group = fixture.state.ents.design;
  assert.ok(group.members.includes('me'));
  assert.ok(fixture.state.posts.some(p => p.id === id && p.conv === 'design'));
  group.members = group.members.filter(member => member !== 'me');
  await page.goto('about:blank');
  await page.addInitScript(({key, data, url}) => {
    if (location.href === url) localStorage.setItem(key, JSON.stringify(data));
  }, {key: roleKey, data: fixture, url: roleURL});
  await page.goto(roleURL);
  await button(page, '动态').click();
  const samePost = page.locator('article.feedcard').filter({hasText: '对比了直连、中继和 CDN'}).first();
  assert.equal(await samePost.getAttribute('data-post-id'), id);
  await samePost.getByRole('button', {name: /^在对话中查看/}).click();
  await page.getByText('当前账号无法查看这段对话。', {exact: true}).waitFor();
  assert.ok(await samePost.isVisible());
  await button(samePost, '评论').click();
  await page.getByText('只有来源群成员可以续写。', {exact: true}).waitFor();
  assert.equal(await samePost.getByRole('textbox', {name: '续写这段对话'}).count(), 0);
}

(async () => {
  const browser = await chromium.launch(process.env.PLAYWRIGHT_CHANNEL ? {channel: process.env.PLAYWRIGHT_CHANNEL} : {});
  try {
    for (const run of [writerMembership, memberAgentOwnership, groupMemberReply, feedReader]) {
      const page = await browser.newPage({offline: true, viewport: {width: 1440, height: 900}});
      page.setDefaultTimeout(5000);
      const errors = [];
      page.on('pageerror', e => errors.push(e.message));
      await run(page);
      assert.deepEqual(errors, []);
      console.log('PASS ' + run.name);
      await page.close();
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
