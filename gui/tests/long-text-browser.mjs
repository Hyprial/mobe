import assert from 'node:assert/strict';
import { join } from 'node:path';
import test from 'node:test';
import { chromium } from 'playwright-core';
import { withDigest } from '../contract-mock/contract.ts';
import { loadTable } from '../contract-mock/serve.ts';
import { browserExecutable } from './support/browser.mjs';
import { stoppedGuide, workspaceGuidance } from './acceptance/product/workspace-start.mjs';
import { withContractMockView } from './support/contract-mock-gui.mjs';

const deviceReads = ['user.device.list', 'daemon.status', 'agent.list'];
const cjk = '组织名称'.repeat(50);
const token = 'X'.repeat(300);
const mixed = '🧑🏽‍💻العربية🚀עברית'.repeat(18);

function longExamples() {
  const { digest, ...projection } = loadTable();
  const cases = {};
  function example(method, name) {
    cases[method] = name;
    return projection.methods[method].examples.find(entry => entry.name === name).result;
  }
  const orgs = example('org.list', 'multi-org-with-sub-org').orgs;
  [orgs[0].name, orgs[1].name, orgs[2].name] = [token, mixed, cjk];
  example('conversations.list', 'with-groups').conversations[0].title = cjk;
  const group = example('conversations.get', 'release-group');
  group.title = cjk;
  group.members[1].displayName = mixed;
  example('conversations.history', 'group-page').entries.at(-1).message = token + '.txt';
  const invite = example('org.invite', 'invite-verified');
  const longLink = invite.link + token;
  invite.command = invite.command.replace(invite.link, longLink);
  invite.invite += token;
  invite.deepLink = longLink;
  invite.link = longLink;
  invite.expiresAt = new Date(Date.now() + 3_600_000).toISOString();
  example('onboarding.status', 'authenticated-device-pending').username = mixed;
  example('user.profile.get', 'named').displayName = mixed;
  example('user.device.list', 'three-devices').devices[0].name = token;
  example('identity.users.list', 'listed').users[0].displayName = cjk;
  example('targets', 'multi-org-directory').targets[0].displayName = mixed;
  example('user.provider.list', 'accepted').providers[0].provider = token;
  example('notifications.list', 'three-kinds').items[0].text += token;
  example('adapter.list', 'one-online-adapter').adapters[0].name = token;
  example('user.provider.models', 'accepted').models[1].name = token;
  example('agent.library.list', 'three-items').items[0].title = token + '.md';
  example('feed.blocks.list', 'all-items').items[0].author.displayName = mixed;
  example('feed.blocks.recover', 'all-items').items[0].author.displayName = mixed;
  return { cases, table: withDigest(projection) };
}

async function assertTruncated(locator, expected) {
  await locator.waitFor();
  assert.equal(await locator.textContent(), expected);
  assert.equal(await locator.getAttribute('title'), expected);
  assert.ok(await locator.evaluate(el => {
    const style = getComputedStyle(el);
    return el.clientWidth > 0 && el.scrollWidth > el.clientWidth &&
      style.overflowX === 'hidden' && style.whiteSpace === 'nowrap' && style.textOverflow === 'ellipsis';
  }), String(locator) + ' should show an ellipsis');
}

async function inspect(page, label) {
  const issues = await page.evaluate(async () => {
    await document.fonts.ready;
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    const problems = [];
    const root = document.documentElement;
    if (root.scrollWidth > root.clientWidth) problems.push('horizontal page scroll');
    for (const el of document.querySelectorAll('body *')) {
      if (!(el instanceof HTMLElement) || !el.getClientRects().length) continue;
      const style = getComputedStyle(el);
      const rect = el.getBoundingClientRect();
      if (style.visibility !== 'visible' || style.clip !== 'auto' || !rect.width) continue;
      const name = el.classList[0] || el.localName;
      if (el.matches('span, strong') && el.parentElement.closest('.ui-truncate')) continue;
      const parent = el.parentElement;
      const bounds = parent.getBoundingClientRect();
      const outside = rect.left < -1 || rect.right > innerWidth + 1;
      if (outside || (['static', 'relative'].includes(style.position) && bounds.width &&
          (rect.left < bounds.left - 1 || rect.right > bounds.right + 1))) {
        problems.push(name + ' outside ' + (parent.classList[0] || parent.localName) + ' ' + Math.round(rect.width) + '/' + Math.round(bounds.width));
      }
      const overlay = style.overflowX === 'visible' && el.querySelector('.app-anchored__layer');
      if (el.clientWidth && el.scrollWidth > el.clientWidth + 1 && !overlay && !el.matches('input, textarea')) {
        if (style.textOverflow === 'ellipsis' && style.overflowX === 'hidden') {
          if (el.title !== el.textContent) problems.push(name + ' missing title');
        } else problems.push(name + ' scroll ' + el.scrollWidth + '/' + el.clientWidth);
      }
    }
    return [...new Set(problems)];
  });
  if (process.env.MOBE_LAYOUT_SHOTS) {
    await page.screenshot({ path: join(process.env.MOBE_LAYOUT_SHOTS, page.viewportSize().width + '-' + label + '.png') });
  }
  assert.deepEqual(issues, [], label + ' at ' + page.viewportSize().width + 'px: ' + issues.join(', '));
}

test('long text stays inside the shell and page actions remain reachable', { timeout: 180_000 }, async t => {
  const browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
  t.after(() => browser.close());
  const selection = longExamples();
  for (const [width, height] of [[1440, 900], [760, 900], [390, 844], [375, 812]]) {
    await t.test(String(width), async () => withContractMockView(selection, async view => {
      const page = await browser.newPage({
        viewport: { width, height }, reducedMotion: 'reduce', colorScheme: width === 375 || width === 760 ? 'dark' : 'light',
      });
      page.setDefaultTimeout(15_000);
      if (width === 1440) {
        const session = await page.context().newCDPSession(page);
        await session.send('Network.emulateNetworkConditionsByRule', {
          offline: false,
          matchedNetworkConditions: deviceReads.map(method => ({
            urlPattern: view.origin + '/daemon/request/' + method,
            latency: 150, downloadThroughput: -1, uploadThroughput: -1,
          })),
        });
      }
      let currentView = 'home';
      const startedIn = new WeakMap();
      const failures = [];
      const counts = { views: 0, consoleErrors: 0, pageErrors: 0, failed: 0, external: 0, sameOrigin: 0 };
      page.on('pageerror', () => counts.pageErrors++);
      page.on('console', message => { if (message.type() === 'error') counts.consoleErrors++; });
      const subscription = view.origin + '/daemon/request/daemon.subscribe';
      let catalogStream;
      let catalogCancelled = false;
      page.on('response', response => {
        if (response.url() === subscription && response.status() === 200
          && response.headers()['content-type']?.startsWith('text/event-stream')
          && response.request().postData() === '{"agents":true,"groups":true}') catalogStream = response.request();
      });
      const failureDetails = request => {
        const url = new URL(request.url());
        return {
          view: currentView,
          startedIn: startedIn.get(request) ?? 'unknown',
          method: request.method(),
          url: url.origin === view.origin ? url.pathname : '[external]' + (url.protocol.startsWith('http') ? url.pathname : ''),
          reason: request.failure()?.errorText ?? 'unknown',
        };
      };
      page.on('requestfailed', request => {
        if (request === catalogStream && currentView === 'chat' && !catalogCancelled
          && request.failure()?.errorText === 'net::ERR_ABORTED') {
          catalogCancelled = true;
          return;
        }
        failures.push(failureDetails(request));
        counts.failed++;
      });
      page.on('request', request => {
        startedIn.set(request, currentView);
        const url = new URL(request.url());
        if (url.origin === view.origin) counts.sameOrigin++;
        else if (url.protocol !== 'data:') counts.external++;
      });
      const open = async (label, control, reads = []) => {
        currentView = label;
        const ready = reads.map(async method => {
          const url = view.origin + '/daemon/request/' + method;
          const request = await page.waitForRequest(req => req.method() === 'POST' && req.url() === url);
          const response = await request.response();
          if (!response || await response.finished() || request.failure()) {
            assert.fail(JSON.stringify(failureDetails(request)));
          }
        });
        await Promise.all([...ready, control.click()]);
      };
      const check = async () => {
        counts.views++;
        await inspect(page, currentView);
      };
      const button = name => page.getByRole('button', { name, exact: true });
      const toolbarButton = name => page.getByRole('toolbar', { name: '工具' })
        .getByRole('button', { name, exact: true });
      const back = () => open('home', button(width <= 820 ? '返回' : '返回对话'));
      try {
        await page.goto(view.launchUrl());
        await page.locator('.org-pill__name').waitFor();
        await page.locator('.recents .ui-list-row').first().waitFor();
        await check();
        await assertTruncated(page.locator('.org-pill__name'), token);
        await assertTruncated(page.locator('.recents .ui-list-row__title').first(), cjk);
        await open('search', button('搜索'));
        await page.locator('.chat-search__input').fill('组织');
        await page.locator('[data-search-conversation-id]').first().waitFor();
        await check();
        await page.keyboard.press('Escape');
        await open('notifications', button(/^通知/).first());
        await page.locator('.notifications-row').filter({ hasText: token }).first().waitFor();
        await check();
        await page.keyboard.press('Escape');
        await open('switcher', button('当前组织，点击切换'));
        await assertTruncated(page.locator('.org-switcher__name').filter({ hasText: mixed }), mixed);
        await check();
        await open('manage', button(/^管理 /).first());
        await page.locator('[data-page="org-manage"]').waitFor();
        await check();
        await open('org', button('返回组织'));
        await page.locator('.org-overview__name').waitFor();
        await page.getByRole('tab', { name: '文件' }).waitFor();
        await check();
        await open('files', page.getByRole('tab', { name: '文件' }));
        await page.locator('[data-org-section="files"] .ui-list-row').first().waitFor();
        await check();
        await open('invite', page.locator('.ui-shell-page__header').getByRole('button', { name: '邀请成员' }));
        await check();
        const card = page.getByRole('region', { name: /^邀请成员加入/ });
        await open('link', card.getByRole('button', { name: '生成邀请链接' }));
        await card.locator('code').waitFor();
        assert.ok((await card.locator('code').textContent()).endsWith(token));
        await check();
        await card.getByRole('button', { name: '复制链接' }).click({ trial: true });
        await card.getByRole('button', { name: '关闭', exact: true }).click();
        await back();
        await open('devices', button(/^设备/).first());
        await page.locator('.device-row').first().waitFor();
        await check();
        await assertTruncated(page.locator('.device-row .ui-list-row__title').first(), token);
        await open('device', page.locator('.device-row button').first(), deviceReads);
        await button('本机模型账号').waitFor();
        await check();
        await open('account-consent', button('本机模型账号'));
        await button('允许并读取服务商').waitFor();
        await check();
        await open('providers', button('允许并读取服务商'), ['user.provider.list', 'user.provider.catalog']);
        await page.locator('.model-providers').getByText(token, { exact: true }).first().waitFor();
        await check();
        await open('device', button('返回设备页'), deviceReads);
        await open('platforms', button('平台接入'));
        await page.locator('.platform-row__title').filter({ hasText: token }).first().waitFor();
        await check();
        await open('device', button('返回设备页'), deviceReads);
        await back();
        await open('account', button('我的账号'));
        await check();
        await open('settings', button('用户设置'), ['user.device.list', 'user.profile.get']);
        await page.locator('[data-shell-page="settings"]').waitFor();
        await button('更换头像').waitFor();
        await check();
        await back();
        await open('new', toolbarButton('新建'));
        await check();
        await page.keyboard.press('Escape');
        await open('service-consent', button('服务'), [
          'user.provider.tools.inspect', 'network.modelGateway', 'network.exposures', 'service.list', 'service.grants',
        ]);
        await page.getByRole('tab', { name: '本机服务' }).waitFor();
        await button('允许并读取服务商').waitFor();
        await check();
        await open('services', button('允许并读取服务商'), ['user.provider.list', 'user.provider.catalog']);
        await page.getByText(/已配置 \d+ 个服务商的本机模型账号/).waitFor();
        await check();
        await back();
        await open('account', button('我的账号'));
        await open('contacts', page.getByRole('menuitem', { name: '通讯录' }));
        await page.locator('[data-contacts-group="agents"]').getByText(mixed, { exact: true }).waitFor();
        await page.locator('[data-contacts-group="local-users"] .ui-list-row').first().waitFor();
        await check();
        await button('创建 Agent').click({ trial: true });
        await button('新增本地用户').click({ trial: true });
        await open('agent', page.locator('.contacts__row .ui-list-row').filter({ hasText: 'worker' }).first());
        await open('library', page.getByRole('tab', { name: '资料库' }));
        await page.getByText(token + '.md', { exact: true }).waitFor();
        await check();
        await open('edit', button('编辑资料'));
        await open('editor', page.getByRole('tab', { name: '运行', exact: true }));
        await check();
        await open('harness', page.locator('.agent-edit__group .ui-list-row').first());
        await check();
        await open('model-consent', page.locator('.member-model__trigger'));
        await button('允许并读取模型').waitFor();
        await check();
        await open('model', button('允许并读取模型'), ['user.provider.models']);
        await page.locator('.member-model__item').filter({ hasText: token }).first().waitFor();
        await check();
        await open('edited', button('完成'));
        await check();
        await back();
        await open('feed', button(/^动态/).first());
        await page.locator('.feed-card').filter({ hasText: mixed }).first().waitFor();
        await check();
        await button('筛选').click({ trial: true });
        await back();
        const [selectedStream] = await Promise.all([
          page.waitForResponse(response => response.url() === subscription && response.request().postDataJSON().conversationId),
          open('chat', page.locator('.recents .ui-list-row').first()),
        ]);
        assert.equal(selectedStream.status(), 200);
        assert.match(selectedStream.headers()['content-type'], /^text\/event-stream\b/);
        await page.locator('.chat-view__subject-name').waitFor();
        await page.locator('.chat-message__bubble').filter({ hasText: token }).first().waitFor();
        assert.equal(await button('刷新消息').count(), 0);
        const subject = await page.locator('.chat-view__subject').boundingBox();
        assert.ok(subject && subject.x >= 0 && subject.x + subject.width <= width);
        await check();
        await open('members', button('打开对象面板'));
        await page.locator('.chat-panel__member-row').filter({ hasText: mixed }).first().waitFor();
        await check();
        await button('编辑').click({ trial: true });
        await open('chat', button('关闭面板'));
        assert.equal(counts.consoleErrors + counts.pageErrors + counts.failed + counts.external, 0, JSON.stringify({ ...counts, failures }));
      } finally {
        t.diagnostic(JSON.stringify({ width, ...counts, failures }));
        await page.close();
      }
    }));
  }
});

test('workspace guidance follows painted content across clipping and pointer settings', async t => {
  const browser = await chromium.launch({
    executablePath: browserExecutable(), headless: true, ignoreDefaultArgs: ['--hide-scrollbars'],
  });
  t.after(() => browser.close());
  const guide = '若要更改工作目录，请先停止 Agent。';
  const conflict = '当前 Agent 必须继续运行。';
  const full = 'polygon(0 0, 100% 0, 100% 100%, 0 100%)';
  const partial = 'polygon(0 0, 40% 0, 40% 100%, 0 100%)';
  const clipped = 'polygon(0 0, 0 0, 0 100%, 0 100%)';
  const field = '<dl><dt>工作目录</dt><dd>/work</dd></dl><p role="status">' + guide + '</p>';
  const control = '<input type="checkbox" aria-label="下一项">';
  for (const width of [390, 1366]) {
    const page = await browser.newPage({ viewport: { width, height: 780 } });
    const check = async (markup, expected) => {
      await page.setContent('<style>p,input{margin:0}section{font:16px/24px sans-serif}input{width:24px;height:24px}</style>' +
        '<section>' + field + markup + '</section>');
      const text = await page.locator('section').evaluate(workspaceGuidance);
      assert.ok(text.includes(guide));
      assert.equal(text.includes(conflict), !expected, markup);
      assert.equal(stoppedGuide(text), expected, markup);
    };
    for (const pointer of ['auto', 'none']) {
      for (const [shape, visible] of [['inset(0)', true], [full, true], [clipped, false]]) {
        await check(`<p style="pointer-events:${pointer};clip-path:${shape}">${conflict}</p>`, !visible);
      }
      for (const [shape, visible] of [[partial, true], ['inset(0 60% 0 0)', true], [clipped, false], ['inset(50%)', false]]) {
        const style = `pointer-events:${pointer};clip-path:${shape}`;
        await check(`<input type="checkbox" style="${style}"><p>${conflict}</p>`, visible);
        await check(`<label class="ui-field" style="display:block;width:24px;${style}">${control}</label>${conflict}`, visible);
      }
    }
    for (const [overflow, margin, visible] of [['clip', 0, false], ['clip', 32, true], ['hidden', 32, false]]) {
      const style = `height:0;overflow:${overflow};overflow-clip-margin:${margin}px`;
      await check(`<div style="${style}">${conflict}</div>`, !visible);
      await check(`<div style="${style}"><span>${conflict}</span></div>`, !visible);
      await check(`<div style="${style}">${control}</div>${conflict}`, visible);
    }
    const triangle = 'position:relative;width:100px;height:80px;clip-path:polygon(0 0,100% 0,0 100%)';
    for (const [position, visible] of [['top:0;left:0', true], ['right:0;bottom:0', false]]) {
      const checkBox = `<input type="checkbox" style="position:absolute;${position};pointer-events:none">`;
      await check(`<div style="${triangle}">${checkBox}</div>${conflict}`, visible);
      await check(`<div style="${triangle}"><div class="ui-field">${checkBox}</div></div>${conflict}`, visible);
    }
    for (const [frame, visible] of [
      ['border-bottom:32px solid transparent;overflow-clip-margin:border-box', true],
      ['padding-bottom:32px;overflow-clip-margin:content-box', false],
      ['padding-bottom:32px;overflow-clip-margin:content-box 32px', true],
    ]) {
      const style = `height:0;overflow:clip;${frame}`;
      await check(`<div style="${style}"><span>${conflict}</span></div>`, !visible);
      await check(`<div style="${style}">${control}</div>${conflict}`, visible);
    }
    const box = 'position:relative;width:160px;height:160px;transform-origin:0 0;pointer-events:none';
    const at = (left, top) => `<input type="checkbox" style="position:absolute;left:${left}px;top:${top}px;width:12px;height:12px">`;
    for (const clip of ['circle()', 'circle(50%)', 'circle(80px at 80px 80px)', 'ellipse(80px 80px)', 'inset(0 round 80px)']) {
      for (const zoom of [1, 2]) {
        const style = `${box};transform:scaleX(${zoom});clip-path:${clip}`;
        for (const [x, y, visible] of [[0, 0, false], [145, 146, false], [74, 74, true], [137, 74, true], [16, 16, true]]) {
          await check(`<div style="${style}">${at(x, y)}</div>${conflict}`, visible);
          await check(`<div style="${style}"><div class="ui-field">${at(x, y)}</div></div>${conflict}`, visible);
        }
      }
    }
    for (const zoom of [0.5, 2]) {
      for (const extent of ['160px', '100%']) {
        const shape = `polygon(0 0, ${extent} 0, ${extent} ${extent}, 0 ${extent})`;
        const style = `${box};transform:scaleX(${zoom});clip-path:${shape}`;
        await check(`<div style="${style}">${at(131, 30)}</div>${conflict}`, true);
        await check(`<div style="transform:scaleX(${zoom});transform-origin:left"><div style="${box};clip-path:${shape}">${at(131, 30)}</div></div>${conflict}`, true);
      }
      for (const clip of ['polygon(0 0,80px 0,80px 160px,0 160px)', 'inset(0 80px 0 0)', 'circle(40px at 40px 40px)']) {
        const style = `${box};transform:scaleX(${zoom});clip-path:${clip}`;
        await check(`<div style="${style}">${at(125, 30)}</div>${conflict}`, false);
        await check(`<div style="${style}">${at(50, 30)}</div>${conflict}`, true);
      }
    }
    const extended = 'position:relative;overflow:visible;width:300px;height:32px;pointer-events:none';
    for (const [path, visible] of [
      ['inset(0 0 -40px 0)', true], ['inset(0 0 -40px 0 round 8px)', true], ['inset(0 round 8px)', false],
      ['polygon(0 0,100% 0,100% 72px,0 72px)', true],
    ]) {
      const line = `<p style="position:absolute;left:12px;top:40px">${conflict}</p>`;
      const content = `<div style="${extended};clip-path:${path}">${line}</div>`;
      await check(content, !visible);
      await check(`<div style="height:32px;overflow:hidden">${content}</div>`, true);
    }
    for (const scale of ['transform:scaleX(1.2)', 'zoom:2', 'zoom:0.8', 'transform:scaleX(2)',
      'transform:scaleX(0.5)', 'transform:scaleX(-1);transform-origin:center top', 'transform:none']) {
      for (const [x, visible] of [[80, false], [80.0625, false], [79, true]]) {
        for (const path of ['inset(0 80.75px 0 0)', 'inset(0 80.75px 0 0 round 2px)', 'polygon(0 0,80px 0,80px 100%,0 100%)']) {
          const style = `position:relative;width:160.75px;height:48px;clip-path:${path};transform-origin:left top;${scale}`;
          await check(`<div style="${style}">${at(x, 12)}</div>${conflict}`, visible);
        }
        const clip = `position:relative;width:80px;height:48px;overflow:hidden;transform-origin:left top;${scale}`;
        await check(`<div style="${clip}">${at(x, 12)}</div>${conflict}`, visible);
      }
    }
    for (const clip of ['content-box', 'inset(0) content-box', 'padding-box', 'border-box']) {
      const frame = `position:relative;height:32px;width:320px;overflow:visible;clip-path:${clip}`;
      const hidden = 'position:absolute;top:40px;left:0';
      const label = '<dl><dt>工作目录</dt><dd>/work</dd></dl>';
      for (const [top, visible] of [[40, false], [0, true]]) {
        await page.setContent(`<section>${label}<div style="${frame}">` +
          `<p role="status" style="position:absolute;margin:0;top:${top}px">${guide}</p></div></section>`);
        const captured = await page.locator('section').evaluate(workspaceGuidance);
        assert.equal(captured.includes(guide), visible, clip);
        assert.equal(stoppedGuide(captured), visible, clip);
      }
      await check(`<div style="${frame}"><h3 style="${hidden};margin:0">凭据</h3></div>${conflict}`, false);
      await check(`<div style="${frame}">${at(10, 40)}</div>${conflict}`, false);
    }
    for (const clip of ['content-box', 'padding-box', 'border-box', 'inset(0) content-box']) {
      const frame = `${box};border-radius:50%;clip-path:${clip}`;
      await check(`<div style="${frame}">${at(0, 0)}</div>${conflict}`, clip.startsWith('inset'));
      await check(`<div style="${frame}">${at(74, 74)}</div>${conflict}`, true);
    }
    for (const degrees of [0, 90, -90, 45]) {
      for (const rotation of ['transform:rotate(ANGLEdeg)', 'rotate:ANGLEdeg']) {
        const turn = value => `transform-origin:0 0;${rotation.replace('ANGLE', value)}`;
        const pair = `<div style="${turn(degrees)}">` +
          `<div style="${turn(-degrees)};clip-path:inset(0)">${conflict}</div></div>`;
        await check(pair, false);
      }
    }
    const gutter = '<style>.scrollbox::-webkit-scrollbar{width:20px;height:20px}</style>';
    for (const overflow of ['hidden', 'clip', 'scroll']) {
      const frame = `${box};border-radius:80px;overflow-x:${overflow === 'scroll' ? 'hidden' : overflow};overflow-y:${overflow}`;
      for (const [x, y, visible] of [[0, 0, false], [74, 74, true]]) {
        await check(`${gutter}<div class="scrollbox" style="${frame}">${at(x, y)}</div>${conflict}`, visible);
      }
    }
    for (const radius of [80, 9999]) {
      const frame = `${box};border-left:40px solid transparent;border-radius:${radius}px`;
      const corner = '<input style="position:absolute;left:0;top:0;width:20px;height:20px;padding:0;border:0;appearance:none;background:red">';
      for (const clip of ['overflow:hidden', 'overflow:clip', 'clip-path:content-box', 'overflow-x:hidden;overflow-y:scroll']) {
        await check(`${gutter}<div class="scrollbox" style="${frame};${clip}">${corner}</div>${conflict}`, true);
      }
    }
    const status = '<dt style="clip-path:inset(calc(50% - 200px))">状态</dt>';
    await check(`<dl><dt>凭据</dt><dd>已设置</dd>${status}<dd>${conflict}</dd></dl>`, true);
    for (const direction of ['ltr', 'rtl']) {
      for (const [x, visible] of [[144, false], [140, false], [139, true]]) {
        const frame = `position:relative;width:160px;height:48px;overflow-x:hidden;overflow-y:scroll;direction:${direction}`;
        const input = direction === 'ltr' ? at(x, 12) : at(x, 12).replace('left:', 'right:');
        await check(`${gutter}<div class="scrollbox" style="${frame}">${input}<div style="height:120px"></div></div>${conflict}`, visible);
        assert.equal(await page.locator('.scrollbox').evaluate(node => node.clientWidth), 140);
      }
    }
    for (const [y, visible] of [[64, false], [60, false], [59, true]]) {
      const frame = 'position:relative;width:160px;height:80px;overflow-x:scroll;overflow-y:hidden';
      await check(`${gutter}<div class="scrollbox" style="${frame}">${at(12, y)}</div>${conflict}`, visible);
      assert.equal(await page.locator('.scrollbox').evaluate(node => node.clientHeight), 60);
    }
    for (const angle of [30, 45, 90]) {
      for (const [x, visible] of [[161, false], [160, false], [159, true]]) {
        const frame = `position:relative;width:160px;height:80px;transform:rotate(${angle}deg)`;
        for (const clip of ['overflow:hidden', 'clip-path:inset(0)', `clip-path:${full}`]) {
          await check(`<div style="${frame};${clip}">${at(x, 14)}</div>${conflict}`, visible);
        }
      }
    }
    await page.close();
  }
});
