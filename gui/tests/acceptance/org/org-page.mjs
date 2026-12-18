/**
 * Decision record (GUI rework P3, 2026-12-09)
 * - Shared steps for the organisation acceptance scripts on the new organisation page (P3-plan §1): open the
 *   App on a real daemon, record every `org.*` / `orgfs.*` request the page makes, and reach the page through
 *   the sidebar organisation pill or the ＋ menu.
 * - The page's requests are read from the browser, so a count means what the product sent, not what a
 *   proxy saw. Invite and join operations including preview and confirmation keep only request counts,
 *   response status and error codes. Their payloads may carry credentials.
 * - Selectors are the accessible names measured on the daemon driver on 2026-12-09 (P3-report, 真 daemon 探查).
 * - `withOrgApp` takes a Contract Mock `scenario` for the preview entry: the same `mobe gui` launcher with the
 *   `contract-mock` driver and no daemon, so both entries run the same page and the same recording.
 */

import assert from 'node:assert/strict';
import { isEventStreamResponse, launchBrowser } from '../support/browser.mjs';
import { startActualGui, stopChild, terminateGuiAndCheck } from '../support/cli.mjs';
import { startRealDaemon } from '../support/daemon.mjs';
import { CONNECTED_READY, exists, prepareRoot, waitFor, withRoot } from '../support/home.mjs';

const CREDENTIAL_METHODS = new Set(['org.invite', 'org.join', 'org.join.preview', 'org.join.confirm']);

function methodOf(url, origin) {
  const parsed = new URL(url);
  if (parsed.origin !== origin || !parsed.pathname.startsWith('/daemon/request/')) return null;
  const method = decodeURIComponent(parsed.pathname.slice('/daemon/request/'.length));
  return /^(org|orgfs)\./.test(method) ? method : null;
}

export async function withOrgApp({ prefix, mode = 'dev', daemonOptions, prepare, seed, scenario }, body) {
  await withRoot(prefix, async (root) => {
    let daemon;
    let gui;
    let browser;
    try {
      await prepareRoot(root);
      if (scenario === undefined) {
        await prepare?.(root);
        daemon = await startRealDaemon(root, { registryDouble: !daemonOptions?.membershipDouble, ...daemonOptions });
        await seed?.(daemon);
        gui = await startActualGui({ root, driver: 'daemon', mode });
      } else {
        gui = await startActualGui({ root, driver: 'contract-mock', mode, scenario });
      }
      browser = await launchBrowser();
      const app = await openApp(browser, gui);
      await body({ daemon, gui, app });
      await browser.close();
      browser = undefined;
      await terminateGuiAndCheck(gui, daemon ? { daemon } : undefined);
    } finally {
      await browser?.close();
      if (gui?.child.exitCode === null) await stopChild(gui.child);
      await daemon?.proxy?.close();
      if (daemon) await stopChild(daemon.child);
    }
  });
}

async function openApp(browser, gui) {
  const page = await browser.newPage({ viewport: { width: 1366, height: 900 } });
  page.setDefaultTimeout(20_000);
  const errors = [];
  const requests = [];
  const responses = [];
  let sentAuthorization = false;
  page.context().on('request', (request) => {
    sentAuthorization ||= 'authorization' in request.headers();
  });
  page.on('pageerror', () => errors.push('uncaught browser error'));
  page.on('request', (request) => {
    const method = methodOf(request.url(), gui.origin);
    if (method === null) return;
    const credential = CREDENTIAL_METHODS.has(method);
    requests.push({ method, params: credential ? null : JSON.parse(request.postData() ?? '{}') });
  });
  page.on('response', async (response) => {
    const method = methodOf(response.url(), gui.origin);
    if (method === null || isEventStreamResponse(response)) return;
    const body = await response.json().catch(() => null);
    const kept = CREDENTIAL_METHODS.has(method) ? { ok: body?.ok ?? null, code: body?.code ?? null } : body;
    responses.push({ method, status: response.status(), body: kept });
  });
  await page.goto(gui.launchUrl, { waitUntil: 'domcontentloaded' });
  await page.locator(CONNECTED_READY).waitFor();
  await waitFor(async () => !(await exists(gui.handoffPath)), 'consumed handoff removal', 10_000);
  const sent = (method) => requests.filter((entry) => entry.method === method);
  const answered = (method) => responses.filter((entry) => entry.method === method);
  return { page, errors, sent, answered, sentAuthorization: () => sentAuthorization };
}

/** Waits for the next response to `method` and returns its status and JSON body. */
export async function nextResponse(page, method, action) {
  const [response] = await Promise.all([
    page.waitForResponse((response) => new URL(response.url()).pathname === `/daemon/request/${encodeURIComponent(method)}`),
    action(),
  ]);
  return { status: response.status(), body: await response.json().catch(() => null) };
}

export function sidebarPill(page) {
  return page.locator('.app-sidebar').getByRole('button', { name: /^(加入 \/ 创建组织|当前组织，点击切换)$/ });
}

/** Opens the join-or-create dialog from the pill (no organisation) or from the switcher (with one). */
export async function openOrgDialog(page) {
  const pill = sidebarPill(page);
  await pill.waitFor();
  const label = await pill.getAttribute('aria-label');
  await pill.click();
  if (label === '当前组织，点击切换') {
    await page.getByRole('group', { name: '切换组织' }).getByRole('button', { name: '加入或创建组织', exact: true }).click();
  }
  const dialog = page.getByRole('dialog', { name: '加入或创建组织' });
  await dialog.waitFor();
  return dialog;
}

export function orgTabs(page) {
  return page.getByRole('tablist', { name: '组织页签' });
}

export async function orgTabNames(page) {
  return orgTabs(page).getByRole('tab').allInnerTexts();
}

export function manageTabs(page) {
  return page.getByRole('tablist', { name: '管理组织页签' });
}

export function mainArea(page) {
  return page.locator('.app-main');
}

export async function shellPage(page) {
  return page.locator('.app-frame').getAttribute('data-shell-page');
}

/** No Bearer header left the page, and no credential reached the URL or browser storage. */
export async function assertNoCredentialLeak(app, secrets = []) {
  assert.equal(app.sentAuthorization(), false, 'no Authorization header from the browser context');
  const state = await app.page.evaluate(() => ({
    href: location.href,
    hasReadableCookies: document.cookie !== '',
    stored: [localStorage, sessionStorage].flatMap((store) =>
      Array.from({ length: store.length }, (_, index) => `${store.key(index)}=${store.getItem(store.key(index) ?? '')}`)),
  }));
  assert.equal(state.hasReadableCookies, false, 'no cookies readable by page scripts');
  const cookies = await app.page.context().cookies();
  assert.equal([state.href, ...state.stored].some((value) => value.includes('Bearer ')), false, 'no bearer in page state');
  for (const secret of secrets) {
    assert.equal(state.href.includes(secret), false, 'credential in the URL');
    assert.equal(state.stored.some((value) => value.includes(secret)), false, 'credential in browser storage');
    assert.equal(cookies.some((cookie) => cookie.value.includes(secret)), false, 'credential in a cookie');
  }
}
