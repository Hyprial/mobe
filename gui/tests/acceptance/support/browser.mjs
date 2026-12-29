/**
 * Decision record (M1/PR 4b-C/S3/S4 browser acceptance, 2026-11-05..2026-11-22)
 * - Shared Playwright browser launcher (`launchBrowser`), HTTP `probe`,
 *   chat layout capture (`captureChatLayout`), ordinary App navigation checks
 *   (`runBrowser`), and developer-tools / API-docs checks (`runDevToolsBrowser`).
 * - `runBrowser` verifies the empty recent conversation list, the Contract Mock worker chat history, and
 *   single use of the launch grant (`403 LAUNCH_GRANT_INVALID`).
 * - `runDevToolsBrowser` observes the full browser context (covering both the
 *   main tab and the second `/docs` tab) to assert no `Authorization` header
 *   and no bearer leakage.
 * - Shell (GUI rework F, 2026-12-09): the rail is gone, so nothing is clicked to reach the chat page: the
 *   shell opens on it, and `runBrowser` asserts that instead of pressing a 「聊天」 button. Where
 *   `runDevToolsBrowser` needs the product to issue a request after the tools panel closes, it opens the ＋
 *   menu's 通讯录 entry.
 * - `openFromPlus`, `openContacts`, `openOrganisation` and `openChatPage` are the way the other acceptance
 *   scripts reach a destination through the new shell (GUI rework F, 2026-12-09). The main navigation tabs are
 *   gone: the Agent list (contacts) and the organisation page are entries of the ＋ menu, and the chat page is
 *   where the shell opens and where its way back leads. `openOrganisation` lands on the organisation page's
 *   邀请 tab through the ＋ menu; a script that needs another tab passes its id. Every helper waits until the
 *   shell frame carries the destination, so a script does not continue on the page it came from.
 * - The sidebar ＋ is looked up inside the sidebar, because a page may carry its own button with the same name.
 * - Organisation page (GUI rework P3, 2026-12-09): the page's tabs are the shared Tabs primitive inside the
 *   tablist 「组织页签」, so `openOrganisation` selects a tab by its `data-tab-id` there and waits for the panel's
 *   `data-org-section`. The 文件 tab is a read-only list (owner #23), so its 新建 button and
 *   `orgFilesNewButton` are gone.
 * - Contacts (GUI rework P3 follow-up, 2026-12-09): the old contacts page and its Agent detail with 「开始对话」 are
 *   gone. `openTargetChat` opens contacts through the ＋ menu and presses the row's own 「给 <名> 发消息」 in the
 *   Agent group, the only product control that opens a 1:1 chat from contacts; there is no fallback to the old path.
 * - SSE readiness (#1286, 2026-12-18): persistent `text/event-stream` subscriptions keep network activity open, so
 *   `page.goto`/`page.reload` use `domcontentloaded` plus DOM readiness markers (`CONNECTED_READY`), response body
 *   recorders skip `text/event-stream` responses, and `returnToForeground` dispatches `visibilitychange` for
 *   foreground reconciliation checks.
 */

import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { chromium } from 'playwright-core';
import { browserExecutable } from '../../support/browser.mjs';
import { builtToolPaths } from './assertions.mjs';
import { CONNECTED_READY, delay, exists, waitFor } from './home.mjs';

export function launchBrowser() {
  return chromium.launch({
    executablePath: browserExecutable(),
    headless: true,
    args: ['--no-sandbox'],
  });
}

const SHELL_PAGE = (page, name) => page.locator(`.app-frame[data-shell-page="${name}"]`);

export async function openFromPlus(page, entry, landing) {
  await page.locator('.app-frame').waitFor();
  await page.getByRole('toolbar', { name: '工具' }).getByRole('button', { name: '新建', exact: true }).click();
  const menu = page.getByRole('menu', { name: '新建' });
  await menu.waitFor();
  await menu.getByRole('menuitem', { name: entry }).click();
  await menu.waitFor({ state: 'hidden' });
  await SHELL_PAGE(page, landing).waitFor();
}

export async function openContacts(page) {
  await page.getByRole('button', { name: '我的账号' }).click();
  await page.getByRole('menuitem', { name: '通讯录' }).click();
  await SHELL_PAGE(page, 'contacts').waitFor();
}

export async function openOrganisation(page, tab) {
  await page.getByRole('button', { name: '当前组织，点击切换' }).click();
  await page.locator('.org-switcher__row--current').getByRole('button', { name: /^组织名册/ }).click();
  await SHELL_PAGE(page, 'org').waitFor();
  if (tab === undefined) return;
  await page.getByRole('tablist', { name: '组织页签' }).locator(`[data-tab-id="${tab}"]`).click();
  await page.locator(`[data-org-section="${tab}"]`).waitFor();
}

export async function openChatPage(page) {
  await SHELL_PAGE(page, 'chat').waitFor();
}

export const chatPage = page => page.locator('section[data-page="chat"]');

export const recentConversation = (page, id) => page.getByRole('navigation', { name: '最近对话' })
  .locator(`[data-conversation-id="${id}"]`).getByRole('button');

export function isEventStreamResponse(response) {
  return (response.headers()['content-type'] ?? '').toLowerCase().startsWith('text/event-stream');
}

export async function evictGuiSession(page, origin, session) {
  const resume = Promise.withResolvers();
  const host = url => url.origin === origin;
  const pauseOriginalTab = async route => {
    if (route.request().headers()['x-mobe-generation'] === session.generation) await resume.promise;
    await route.fallback();
  };
  await page.route(host, pauseOriginalTab);
  try {
    await replaceIdleSession(page, origin, session);
  } finally {
    resume.resolve();
    await page.unroute(host, pauseOriginalTab);
  }
}

async function replaceIdleSession(page, origin, session) {
  const view = { origin, 'x-mobe-view': session.view };
  const generations = new Set();
  for (let tab = 0; tab < 8; tab += 1) {
    const reply = await page.request.post(`${origin}/daemon/session`, {
      data: {}, headers: { ...view, 'x-mobe-session-contract': '2' },
    });
    assert.equal(reply.status(), 200);
    const next = await reply.json();
    assert.ok(next.view === session.view && next.generation && next.generation !== session.generation);
    generations.add(next.generation);
  }
  assert.equal(generations.size, 8);
  const status = await page.request.post(`${origin}/daemon/session/status`, {
    data: {}, headers: { ...view, 'x-mobe-generation': session.generation },
  });
  assert.equal(status.status(), 200);
  const state = await status.json();
  assert.equal(state.current, false);
  assert.equal(state.reason, 'evicted');
}

export async function returnToForeground(page) {
  await page.evaluate(() => {
    const descriptor = Object.getOwnPropertyDescriptor(Document.prototype, 'visibilityState');
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
    document.dispatchEvent(new Event('visibilitychange'));
    if (descriptor) Object.defineProperty(document, 'visibilityState', descriptor);
    else delete document.visibilityState;
    document.dispatchEvent(new Event('visibilitychange'));
  });
}

export async function openTargetChat(page, name) {
  await openContacts(page);
  await page.locator('[data-contacts-group="agents"]')
    .getByRole('button', { name: `给 ${name} 发消息`, exact: true })
    .click();
  await chatPage(page).getByRole('heading', { name, exact: true }).waitFor();
}

export async function probe(origin, path) {
  const response = await fetch(`${origin}${path}`, { redirect: 'manual' });
  return { status: response.status, body: await response.text() };
}

export async function captureChatLayout(page, name) {
  const layout = chatPage(page);
  await layout.waitFor();
  await delay(300);
  const chatText = await layout.innerText();
  assert.equal(chatText.includes('READ_FAILED'), false);
  assert.equal(chatText.includes('历史会话目录读取失败'), false);
  const focus = await page.evaluate(() => {
    const active = document.activeElement;
    return {
      tag: active?.tagName ?? null,
      label: active?.getAttribute('aria-label') ?? active?.textContent?.trim().slice(0, 60) ?? null,
      insideChat: Boolean(active?.closest('[data-page="chat"]')),
    };
  });
  const directory = process.env.MOBE_CHAT_EVIDENCE_DIR;
  if (directory) {
    await mkdir(directory, { recursive: true });
    await page.screenshot({ path: join(directory, `${name}-desktop.png`), fullPage: true });
    await page.setViewportSize({ width: 420, height: 900 });
    await delay(200);
    await page.screenshot({ path: join(directory, `${name}-narrow.png`), fullPage: true });
    await page.setViewportSize({ width: 1366, height: 900 });
    await delay(200);
  }
  return { focus, chatText };
}

export async function runBrowser(handoffPath, launchUrl, origin, secrets = [], driver = 'contract-mock', scenario = 'empty') {
  const browser = await launchBrowser();
  const requests = [];
  const receipts = [];
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
    page.setDefaultTimeout(20_000);
    page.on('pageerror', (error) => errors.push(error.message));
    page.on('request', (request) => {
      if (!request.url().startsWith('http')) return;
      requests.push({
        url: request.url(),
        path: new URL(request.url()).pathname,
        headers: request.headers(),
        body: request.postData() ?? '',
      });
    });
    page.on('response', (response) => {
      const url = new URL(response.url());
      if (url.origin !== origin || !url.pathname.startsWith('/daemon/request/')) return;
      if (isEventStreamResponse(response)) return;
      receipts.push(response.json().then((body) => ({ path: url.pathname, body })).catch(() => null));
    });
    await page.goto(launchUrl, { waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    await waitFor(async () => !(await exists(handoffPath)), 'consumed handoff removal', 10_000);
    assert.equal(new URL(page.url()).hash, '');
    assert.equal(page.url().includes(launchUrl.split('#')[1]), false);
    assert.equal(await page.locator('.app-frame').getAttribute('data-shell-page'), 'chat', 'the shell must open on the chat page');
    const chat = await captureChatLayout(page, `ordinary-${driver}-${scenario}`);
    await waitFor(async () => {
      const settled = (await Promise.all(receipts)).filter(Boolean);
      return settled.filter((entry) => entry.path === '/daemon/request/message.query').length >= 2;
    }, 'both message.query receipts', 10_000);
    const chatReceipts = (await Promise.all(receipts)).filter(Boolean);
    const queryReceipts = chatReceipts.filter((entry) => entry.path === '/daemon/request/message.query');
    assert.equal(queryReceipts.length, 2, 'the page must read both message.query views');
    const queryRequests = requests.filter((entry) => entry.path === '/daemon/request/message.query');
    const requestedViews = queryRequests.map((entry) => {
      const body = JSON.parse(entry.body);
      assert.equal(typeof body === 'object' && body !== null && !Array.isArray(body), true);
      return body.view;
    });
    assert.deepEqual(requestedViews.slice().sort(), ['inbox', 'outbox'],
      'the page must ask for both inbox and outbox');
    assert.deepEqual(
      queryReceipts.map((entry) => entry.body.result.view).sort(),
      requestedViews.slice().sort(),
      'each answer must carry the view its request asked for',
    );
    for (const entry of queryReceipts) {
      assert.equal(entry.body.ok, true);
      assert.equal(entry.body.dispatch, 'dispatched');
    }
    let chatState;
    if (driver === 'contract-mock' && scenario === 'success') {
      await recentConversation(page, 'c.defaultconversationaaaaaaa').click();
      await chatPage(page).getByText('hello', { exact: true }).waitFor();
      chatState = 'selectable-history';
    } else {
      const sidebar = page.getByRole('navigation', { name: '侧栏', exact: true });
      await sidebar.getByText('还没有对话', { exact: true }).waitFor();
      assert.equal(await sidebar.locator('[data-conversation-id]').count(), 0);
      chatState = 'empty-directory';
    }
    await delay(500);
    const resolvedReceipts = (await Promise.all(receipts)).filter(Boolean);
    assert.ok(resolvedReceipts.some((entry) => entry.path === '/daemon/request/message.query'));
    for (const entry of resolvedReceipts) {
      assert.match(String(entry.body.requestId), /^(http|mock)-/);
      assert.notEqual(entry.body.dispatch, 'unknown');
    }
    assert.ok(requests.some((entry) => entry.path === '/daemon/session'));
    assert.ok(requests.some((entry) => entry.path.startsWith('/daemon/request/')));
    assert.equal(requests.every((entry) => new URL(entry.url).origin === origin), true);
    assert.equal(requests.every((entry) => entry.url.includes('#grant=') === false), true);
    assert.equal(requests.every((entry) => (entry.headers.authorization ?? null) === null), true);
    const headers = JSON.stringify(requests.map((entry) => entry.headers));
    for (const secret of secrets) {
      assert.equal(headers.includes(secret), false);
      assert.equal(headers.includes(`Bearer ${secret}`), false);
    }
    assert.equal(headers.includes('Bearer '), false);
    const storage = await page.evaluate(() => ({
      local: Object.entries(localStorage),
      session: Object.entries(sessionStorage),
      cookie: document.cookie,
      text: document.body.textContent ?? '',
    }));
    assert.equal(storage.cookie, '');
    assert.equal(JSON.stringify(storage).includes('Bearer '), false);
    for (const secret of secrets) assert.equal(JSON.stringify(storage).includes(secret), false);
    assert.deepEqual(errors, []);
    const repeat = await fetch(`${origin}/daemon/session`, {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-mobe-session-contract': '2', origin },
      body: JSON.stringify({ grant: new URLSearchParams(new URL(launchUrl).hash.slice(1)).get('grant') }),
    });
    assert.equal(repeat.status, 403);
    assert.equal((await repeat.json()).code, 'LAUNCH_GRANT_INVALID');
    return {
      requestCount: requests.length,
      receiptCount: resolvedReceipts.length,
      title: await page.title(),
      path: new URL(page.url()).pathname,
      requestPaths: [...new Set(requests.map((entry) => entry.path))].sort(),
      chatBlocked: false,
      chatBlockedDetail: null,
      chatState,
      focus: chat.focus,
    };
  } finally {
    await browser.close();
  }
}

export async function runDevToolsBrowser(gui, { layer, apiDocs, live = false }) {
  const browser = await launchBrowser();
  const requests = [];
  const bodies = [];
  const errors = [];
  try {
    const context = await browser.newContext({ viewport: { width: 1366, height: 900 } });
    context.on('request', (request) => {
      if (!request.url().startsWith('http')) return;
      requests.push(request.allHeaders().catch(() => request.headers()).then((headers) => ({
        url: request.url(),
        path: new URL(request.url()).pathname,
        headers,
      })));
    });
    context.on('response', (response) => {
      if (isEventStreamResponse(response)) return;
      const path = new URL(response.url()).pathname;
      bodies.push(response.text().then((text) => ({ path, text })).catch(() => ({ path, text: '' })));
    });
    const page = await context.newPage();
    page.setDefaultTimeout(20_000);
    page.on('pageerror', (error) => errors.push(error.message));
    const activeStreams = new Set();
    page.on('response', (response) => {
      if (!isEventStreamResponse(response)) return;
      const request = response.request();
      activeStreams.add(request);
      void response.finished().then(() => activeStreams.delete(request), () => activeStreams.delete(request));
    });
    await page.goto(gui.launchUrl, { waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    await waitFor(async () => !(await exists(gui.handoffPath)), 'consumed handoff removal', 10_000);
    const shell = await probe(gui.origin, '/');
    assert.equal(shell.status, 200);
    const result = { layer, apiDocs, docsStatus: null, docsHandshakes: 0 };
    if (!layer) {
      await delay(1_500);
      assert.equal(await page.locator('[data-dev-tools]').count(), 0, 'no tool layer without the flag');
      assert.equal(await page.locator('#mobe-dev-tools').count(), 0);
      for (const path of await builtToolPaths()) {
        const answer = await probe(gui.origin, path);
        assert.equal(answer.status, 404, `${path} must be 404 without the flag`);
        assert.equal(JSON.parse(answer.body).code, 'NOT_FOUND');
      }
      for (const path of ['/docs-assets/mobe-docs.js', '/docs-assets/swagger-ui-bundle.js']) {
        assert.equal((await probe(gui.origin, path)).status, 404, path);
      }
      const docs = await probe(gui.origin, '/docs');
      assert.equal(docs.status, 200);
      assert.equal(docs.body, shell.body, '/docs is the app shell without the flag');
    } else {
      const mounted = page.locator('[data-dev-tools][data-dev-tools-source="backend"]');
      await mounted.waitFor({ state: 'attached' });
      assert.equal(await page.locator('[data-dev-tools]').count(), 1);
      await page.locator('[data-dev-tools-toggle]').click();
      await page.locator('[data-dev-tools-panel]').waitFor();
      await page.locator('.dev-module-index').waitFor();
      assert.ok(await page.locator('[data-dev-module]').count() > 0, 'the module index lists modules');
      assert.equal(await page.locator('[data-dev-tools-api-docs]').count(), apiDocs ? 1 : 0);
    }
    if (layer && !apiDocs) {
      const docs = await probe(gui.origin, '/docs');
      assert.equal(docs.body, shell.body, '/docs is the app shell when the host serves no API docs');
      assert.equal((await probe(gui.origin, '/docs-assets/mobe-docs.js')).status, 404);
    }
    if (apiDocs) {
      await waitFor(() => activeStreams.size === 1, 'the opener subscription', 10_000);
      const [openerStream] = activeStreams;
      const handshake = context.waitForEvent('response', response => new URL(response.url()).pathname === '/daemon/session' && response.ok());
      const [docs] = await Promise.all([
        context.waitForEvent('page'),
        page.locator('[data-dev-tools-api-docs]').click(),
      ]);
      docs.setDefaultTimeout(30_000);
      docs.on('pageerror', (error) => errors.push(error.message));
      await docs.locator('.opblock').first().waitFor();
      assert.equal(new URL(docs.url()).origin, gui.origin);
      assert.equal(new URL(docs.url()).pathname, '/docs');
      assert.equal(await docs.locator('.btn.authorize').count(), 0, 'the docs page offers no credential entry');
      const operation = docs.locator('.opblock').filter({
        has: docs.locator('.opblock-summary-path[data-path="/daemon/request/agent.list"]'),
      });
      assert.equal(await operation.count(), 1, 'the projected schema lists agent.list once');
      await operation.locator('.opblock-summary').click();
      await operation.locator('.try-out__btn').click();
      const body = operation.locator('textarea.body-param__text');
      if (await body.count() > 0) await body.fill('{}');
      await operation.locator('.btn.execute').click();
      const status = operation.locator('.live-responses-table tr.response td.response-col_status');
      await status.first().waitFor();
      result.docsStatus = (await status.first().textContent()).trim().slice(0, 3);
      assert.equal(result.docsStatus, '200', 'one read method answers 200 through Try it out');
      const opened = await (await handshake).json();
      const docsStorage = await docs.evaluate(() => JSON.stringify({
        local: Object.entries(localStorage),
        cookie: document.cookie,
        text: document.body.textContent ?? '',
      }));
      const examples = await docs.locator('.curl-command, .request-url, .highlight-code').allTextContents();
      assert.ok(examples.length > 0, 'Try it out renders request and response examples');
      for (const secret of [opened.view, opened.generation, opened.csrf, ...gui.secrets]) {
        assert.equal(docsStorage.includes(secret), false);
        assert.equal(examples.some(example => example.includes(secret)), false);
      }
      assert.equal(activeStreams.has(openerStream), true, 'the docs refresh keeps the opener subscription open');
      const [next] = await Promise.all([
        page.waitForResponse((response) => new URL(response.url()).pathname.startsWith('/daemon/request/') && !isEventStreamResponse(response)),
        page.locator('[data-dev-tools-toggle]').click().then(async () => {
          const back = page.getByRole('button', { name: /^(返回|返回对话)$/ });
          if (await back.count()) await back.first().click();
          await openContacts(page);
        }),
      ]);
      assert.equal(next.status(), 200, "the main tab's next call still succeeds");
      assert.equal((await next.json()).ok, true);
    }
    await delay(500);
    const seen = await Promise.all(requests);
    const answers = await Promise.all(bodies);
    const texts = answers.map((entry) => entry.text);
    const sessions = answers.filter((entry) => entry.path === '/daemon/session').map((entry) => JSON.parse(entry.text));
    assert.ok(sessions.length >= 1, 'the page opened a session');
    for (const session of sessions) {
      if (layer) assert.deepEqual(session.devTools, { apiDocs });
      else assert.equal(Object.hasOwn(session, 'devTools'), false, 'no devTools in the session body without the flag');
    }
    const toolRequests = seen.filter((entry) => entry.path.startsWith('/dev-tools/'));
    if (layer && live) {
      assert.ok(seen.some((entry) => entry.path.startsWith('/src/dev/tools/')), 'live source serves the layer as source');
    } else if (layer) assert.ok(toolRequests.length > 0, 'the layer is loaded from the gated prefix');
    else assert.deepEqual(toolRequests.map((entry) => entry.path), [], 'no request under /dev-tools/ without the flag');
    assert.equal(seen.every((entry) => new URL(entry.url).origin === gui.origin), true);
    assert.deepEqual(seen.filter((entry) => Object.hasOwn(entry.headers, 'authorization')).map((entry) => entry.path), []);
    const headerText = JSON.stringify(seen.map((entry) => entry.headers));
    assert.equal(headerText.includes('Bearer '), false);
    for (const secret of gui.secrets) {
      assert.equal(headerText.includes(secret), false);
      assert.equal(texts.some((text) => text.includes(secret)), false, 'the bearer occurs in no response body');
    }
    assert.equal(seen.some((entry) => entry.path === '/daemon/session/attach'), false);
    if (apiDocs) {
      const [opener, docs] = sessions;
      result.docsHandshakes = sessions.length - 1;
      assert.equal(result.docsHandshakes, 1, 'docs refresh once and reuse the generation');
      for (const field of ['view', 'principal', 'catalog']) assert.deepEqual(docs[field], opener[field]);
      for (const field of ['generation', 'csrf']) assert.notEqual(docs[field], opener[field]);
      const schema = seen.find((entry) => entry.path === '/daemon/openapi.json');
      assert.equal(schema.headers['x-mobe-generation'], docs.generation);
      assert.ok(seen.some((entry) => entry.path === '/daemon/request/agent.list'
        && entry.headers['x-mobe-generation'] === docs.generation));
    }
    assert.deepEqual(errors, []);
    result.requestCount = seen.length;
    result.toolRequests = toolRequests.length;
    return result;
  } finally {
    await browser.close();
  }
}
