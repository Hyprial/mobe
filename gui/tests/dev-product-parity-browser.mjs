/** WP6 dual-entry browser parity gate.
 *
 * Runs the SAME mock inputs, routes, interactions and viewports against the
 * development entry and the `dist-parity` test artifact, then asserts identical
 * normalized `#root` DOM, key layout and route. The product matrix compares the
 * product pages and interaction results. Failures are collected per page so one
 * run records every remaining parity problem.
 * Product actions use an authenticated archived fixture. Archive selectors
 * open a separate page and must not change the active empty journey.
 * The account-menu sequence watches the 用户设置 item.
 * Retired surfaces (GUI rework F-d1, 2026-12-08): the start page, the first-run
 * wizard and its `firstRun=true` matrix, the `mobeFirstRun` query, the Agent
 * 设置 menu destination and the first-run/organization scenario dimensions
 * (j1/j5) are deleted; the matrix covers the pages that remain.
 * Shell (GUI rework F, 2026-12-09): the same actions are driven through the new
 * shell. The rail buttons are gone: the shell starts on the chat page, the Agent
 * list is the ＋ menu's 通讯录 entry and 用户设置 is a button of the account
 * menu. A page is reached when the frame carries its `data-shell-page` (the pages keep `data-page` for their own roots). At or below
 * 820px the shell is two screens: every page but the chat home is full screen and
 * is left with 「返回」, the only way back to the ＋ and account entries. A
 * conversation is opened from the home list. P1 removes the archived fixture's
 * simulated conversation. This matrix checks the gated chat entry and return from
 * contacts. Connected chat parity is covered with the Contract Mock examples.
 * A ＋ entry's accessible name is its title plus its
 * description, as in 「通讯录Agent · 成员」, so an entry is chosen by a pattern on
 * its title. `goHome` returns to the home screen first: below the phone
 * breakpoint the ＋ and account entries live there only.
 */
import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import { chromium } from 'playwright-core';
import { browserExecutable } from './support/browser.mjs';
import {
  DEV_TOOLS_LAYER_SELECTOR,
  DEV_TOOLS_PANEL_SELECTOR,
  DEV_TOOLS_TOGGLE_SELECTOR,
  DEFAULT_FIXTURE_SCENARIO,
  assertFloatingToolsAbsent,
  assertNoPersistentDevChromeInProductRoot,
  captureParitySnapshot,
  openParityPage,
  parityUrl,
  probeDevTools,
  snapshotMismatches,
  startParityServers,
  waitForVisible,
} from './support/dev-parity-browser.mjs';

const VIEWPORT_WIDTHS = [375, 760, 1440];
const ACCOUNT_TRIGGER = '我的账号';
const PHONE_WIDTH = 820;
const PRODUCT_SCENARIO = 'j2=m04';

let browser;
let servers;

before(async () => {
  servers = await startParityServers();
  browser = await chromium.launch({ executablePath: browserExecutable(), headless: true });
});

after(async () => {
  await browser?.close();
  await servers?.dev?.close();
  await servers?.production?.close();
});

async function openBothEntries({ width, height = 900, scenario = DEFAULT_FIXTURE_SCENARIO }) {
  const viewport = { width, height };
  const dev = await openParityPage(browser, {
    url: parityUrl(servers.dev.url, { scenario }),
    viewport,
  });
  const production = await openParityPage(browser, {
    url: parityUrl(servers.production.url, { scenario }),
    viewport,
  });
  return { dev, production };
}

async function closeEntry(entry) {
  await entry.context.close();
}

async function onPage(page, pageId) {
  return page.waitForFunction(
    (id) => document.querySelector('.app-frame')?.getAttribute('data-shell-page') === id,
    pageId,
    { timeout: 5_000 },
  );
}

async function goHome(page) {
  if (page.viewportSize().width > PHONE_WIDTH) return;
  if (await page.locator('.app-frame--home').count()) return;
  await page.getByRole('button', { name: '返回', exact: true }).first().click({ timeout: 5_000 });
  await page.locator('.app-frame--home').waitFor({ timeout: 5_000 });
}

async function chooseFromAccountMenu(page, entry) {
  await goHome(page);
  await page.getByRole('button', { name: '我的账号', exact: true }).click({ timeout: 5_000 });
  const menu = page.getByRole('menu', { name: '账号' });
  await menu.waitFor({ timeout: 5_000 });
  await menu.getByRole('menuitem', { name: new RegExp(`^${entry}`) }).click({ timeout: 5_000 });
  await menu.waitFor({ state: 'hidden', timeout: 5_000 });
}

function directoryAgent(page) {
  return page.locator('[data-contacts-group="agents"]').getByRole('button', { name: /^worker(?:\s|$)/ });
}

async function openContacts(page) {
  await chooseFromAccountMenu(page, '通讯录');
  await onPage(page, 'contacts');
  await directoryAgent(page).waitFor({ timeout: 5_000 });
}

async function openChatPage(page) {
  await goHome(page);
  await onPage(page, 'chat');
}

async function openAccountMenu(page) {
  await goHome(page);
  await page.getByRole('button', { name: ACCOUNT_TRIGGER, exact: true }).click({ timeout: 5_000 });
  const menu = page.getByRole('menu', { name: '账号' });
  await menu.waitFor({ timeout: 5_000 });
  return menu;
}

for (const viewport of [{ width: 1024, height: 653 }, { width: 1180, height: 792 }]) {
  test(`signed-out chat title clears the sidebar and title bar at ${viewport.width}×${viewport.height}`, async t => {
    const entries = await openBothEntries(viewport);
    for (const [name, entry] of Object.entries(entries)) {
      t.after(() => closeEntry(entry));
      await t.test(name, async child => {
        const { page } = entry;
        const menu = await openAccountMenu(page);
        await menu.getByRole('menuitem', { name: '退出本机登录' }).click();
        await page.getByRole('dialog').getByRole('button', { name: '退出登录' }).click();
        await page.getByRole('button', { name: '立即加入' }).waitFor();
        const title = page.getByRole('heading', { level: 1, name: '聊天', exact: true });
        await page.evaluate(() => document.fonts.ready);
        const bounds = await title.boundingBox();
        const sidebar = await page.locator('.app-sidebar').boundingBox();
        const inset = bounds.x - sidebar.x - sidebar.width;
        child.diagnostic(`sidebar inset ${inset}px, content top ${bounds.y}px`);
        assert.ok(inset >= 16, 'title needs at least 16px of sidebar clearance');
        assert.ok(bounds.y + 28 >= 44, 'title must clear the 44px title zone including 28px of native chrome');
      });
    }
  });
}

async function chatEntrySequence(page) {
  const compact = page.viewportSize().width <= PHONE_WIDTH;
  const chat = page.locator('[data-page="chat"]');
  const unavailable = chat.getByText('当前连接不能读取对话。', { exact: true });
  if (!compact) await unavailable.waitFor({ timeout: 5_000 });
  assert.equal(await chat.getByRole('textbox', { name: '发消息', exact: true }).count(), 0);
  await openContacts(page);
  await page.getByRole('button', { name: compact ? '返回' : '返回对话', exact: true }).first().click({ timeout: 5_000 });
  await onPage(page, 'chat');
  if (!compact) await unavailable.waitFor({ timeout: 5_000 });
  assert.equal(await chat.getByRole('textbox', { name: '发消息', exact: true }).count(), 0);
}

async function agentCreateSequence(page) {
  await page.getByRole('button', { name: '创建 Agent', exact: true }).click({ timeout: 5_000 });
  await onPage(page, 'agent-create');
  const editor = page.getByRole('region', { name: '创建 Agent', exact: true });
  await editor.getByRole('heading', { level: 1, name: '创建 Agent', exact: true }).waitFor({ timeout: 5_000 });
  await editor.getByRole('button', { name: /^返回(?:对话)?$/ }).click({ timeout: 5_000 });
  await editor.waitFor({ state: 'hidden', timeout: 5_000 });
  await onPage(page, 'chat');
  await openContacts(page);
}

async function accountMenuSequence(page) {
  const menu = await openAccountMenu(page);
  await menu.getByRole('button', { name: '用户设置', exact: true }).waitFor({ timeout: 5_000 });
  await page.keyboard.press('Escape');
  await menu.waitFor({ state: 'hidden', timeout: 5_000 });
}

async function openSettingsPage(page) {
  const menu = await openAccountMenu(page);
  await menu.getByRole('button', { name: '用户设置', exact: true }).click({ timeout: 5_000 });
  await menu.waitFor({ state: 'hidden', timeout: 5_000 });
  await onPage(page, 'settings');
}

const PARITY_PAGES = [
  { name: '聊天', open: openChatPage, interact: chatEntrySequence },
  { name: '通讯录', open: openContacts, interact: agentCreateSequence },
  { name: '用户设置', open: openSettingsPage, interact: accountMenuSequence },
];

async function runProductMatrix({ width, scenario = PRODUCT_SCENARIO }) {
  const label = `width=${width}`;
  const failures = [];
  const { dev, production } = await openBothEntries({ width, scenario });
  try {
    for (const parityPage of PARITY_PAGES) {
      const pageLabel = `${parityPage.name} ${label}`;
      try {
        await parityPage.open(dev.page);
        await parityPage.open(production.page);
        const devSnapshot = await captureParitySnapshot(dev.page);
        const productionSnapshot = await captureParitySnapshot(production.page);
        failures.push(...snapshotMismatches(devSnapshot, productionSnapshot, `${pageLabel} initial view`));
        if (!(await dev.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))) {
          failures.push(`${pageLabel}: dev entry overflows horizontally`);
        }
        if (!(await production.page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))) {
          failures.push(`${pageLabel}: production entry overflows horizontally`);
        }
        if (parityPage.interact) {
          const devResult = await parityPage.interact(dev.page);
          const productionResult = await parityPage.interact(production.page);
          if (JSON.stringify(productionResult) !== JSON.stringify(devResult)) {
            failures.push(`${pageLabel}: interaction result differs — dev=${JSON.stringify(devResult)} production=${JSON.stringify(productionResult)}`);
          }
          const devAfter = await captureParitySnapshot(dev.page);
          const productionAfter = await captureParitySnapshot(production.page);
          failures.push(...snapshotMismatches(devAfter, productionAfter, `${pageLabel} after interaction`));
        }
      } catch (error) {
        failures.push(`${pageLabel}: ${error.message?.split('\n').slice(0, 3).join(' | ') ?? error}`);
      }
    }
  } finally {
    await closeEntry(dev);
    await closeEntry(production);
  }
  assert.deepEqual(failures, [], `${label}: ${failures.length} parity problems\n${failures.join('\n-----\n')}`);
}

async function expandTools(page) {
  await page.locator(DEV_TOOLS_TOGGLE_SELECTOR).click({ timeout: 5_000 });
  await page.locator(DEV_TOOLS_PANEL_SELECTOR).waitFor({ state: 'visible', timeout: 5_000 });
}

async function collapseTools(page) {
  await page.locator(DEV_TOOLS_PANEL_SELECTOR).waitFor({ state: 'hidden', timeout: 5_000 });
}

async function productRootRect(page) {
  return page.evaluate(() => {
    const element = document.getElementById('root');
    const rect = element.getBoundingClientRect();
    return [Math.round(rect.left), Math.round(rect.top), Math.round(rect.width), Math.round(rect.height)];
  });
}

async function floatingToolJourney(page, width) {
  const label = `floating tools width=${width}`;
  const failures = [];
  await page.locator(DEV_TOOLS_TOGGLE_SELECTOR).waitFor({ state: 'visible', timeout: 5_000 });
  await assertNoPersistentDevChromeInProductRoot(page, label);
  const collapsed = await probeDevTools(page);
  if (!collapsed.toolsRootPresent) failures.push(`${label}: dev entry must mount ${DEV_TOOLS_LAYER_SELECTOR}`);
  if (collapsed.toolsOutsideProductRoot !== true) failures.push(`${label}: tools layer must stay outside #root`);
  if (!collapsed.toggleVisible) failures.push(`${label}: floating ball must be visible when collapsed`);
  if (collapsed.panelVisible) failures.push(`${label}: tools panel must be collapsed by default`);
  if (collapsed.toggleAriaExpanded !== 'false') failures.push(`${label}: toggle aria-expanded must be false when collapsed (got ${JSON.stringify(collapsed.toggleAriaExpanded)})`);
  const collapsedProductRect = await productRootRect(page);
  const viewport = page.viewportSize();
  const toggleRect = await page.locator(DEV_TOOLS_TOGGLE_SELECTOR).evaluate((element) => {
    const rect = element.getBoundingClientRect();
    return [Math.round(rect.left), Math.round(rect.top), Math.round(rect.right), Math.round(rect.bottom)];
  });
  if (!(toggleRect[0] >= 0 && toggleRect[1] >= 0 && toggleRect[2] <= viewport.width && toggleRect[3] <= viewport.height)) {
    failures.push(`${label}: floating ball must stay inside the viewport (rect ${JSON.stringify(toggleRect)})`);
  }

  await page.locator(DEV_TOOLS_TOGGLE_SELECTOR).focus();
  await page.keyboard.press('Enter');
  await page.locator(DEV_TOOLS_PANEL_SELECTOR).waitFor({ state: 'visible', timeout: 5_000 });
  const expanded = await probeDevTools(page);
  if (!expanded.panelVisible) failures.push(`${label}: keyboard activation must expand the panel`);
  if (expanded.toggleAriaExpanded !== 'true') failures.push(`${label}: toggle aria-expanded must be true when expanded`);
  if (JSON.stringify(await productRootRect(page)) !== JSON.stringify(collapsedProductRect)) {
    failures.push(`${label}: expanding the tools must not move or resize the product #root`);
  }

  await page.keyboard.press('Escape');
  await collapseTools(page);
  const afterEscape = await probeDevTools(page);
  if (afterEscape.panelVisible) failures.push(`${label}: Escape must collapse the panel`);
  if (!afterEscape.toggleFocused) failures.push(`${label}: focus must return to the floating ball after Escape`);

  await expandTools(page);
  await page.mouse.click(5, 5);
  await collapseTools(page);
  const afterOutsideClick = await probeDevTools(page);
  if (afterOutsideClick.panelVisible) failures.push(`${label}: clicking outside must collapse the panel`);
  if (JSON.stringify(await productRootRect(page)) !== JSON.stringify(collapsedProductRect)) {
    failures.push(`${label}: tool expansion cycles must not change the product #root layout`);
  }
  assert.deepEqual(failures, [], `${label}: ${failures.length} problems\n${failures.join('\n')}`);
}

for (const width of VIEWPORT_WIDTHS) {
  test(`dual-entry parity ${width}px product matrix`, async () => {
    await runProductMatrix({ width });
  });
}

test('floating dev tools default collapsed, expand, Escape, outside click, focus restore at 375px', async () => {
  const dev = await openParityPage(browser, {
    url: parityUrl(servers.dev.url),
    viewport: { width: 375, height: 900 },
  });
  try {
    await floatingToolJourney(dev.page, 375);
  } finally {
    await dev.context.close();
  }
});

test('floating dev tools default collapsed, expand, Escape, outside click, focus restore at 1440px', async () => {
  const dev = await openParityPage(browser, {
    url: parityUrl(servers.dev.url),
    viewport: { width: 1440, height: 900 },
  });
  try {
    await floatingToolJourney(dev.page, 1440);
  } finally {
    await dev.context.close();
  }
});

test('archived tools open the same mock input separately and preserve the active journey', async () => {
  const dev = await openParityPage(browser, {
    url: parityUrl(servers.dev.url, { scenario: 'j2=baseline' }),
    viewport: { width: 1440, height: 900 },
  });
  try {
    await openChatPage(dev.page);
    const before = await captureParitySnapshot(dev.page);
    const originalUrl = dev.page.url();
    await expandTools(dev.page);
    const scenarioSelect = dev.page.locator(DEV_TOOLS_PANEL_SELECTOR).getByLabel('J2 场景');
    await waitForVisible(
      dev.page,
      scenarioSelect,
      5_000,
      `floating tools panel must expose the J2 场景 scenario select inside ${DEV_TOOLS_PANEL_SELECTOR}`,
    );
    await scenarioSelect.selectOption('m04');
    const archiveLink = dev.page.getByRole('link', { name: '打开归档场景 ↗', exact: true });
    const archiveUrl = new URL(await archiveLink.getAttribute('href'), originalUrl);
    assert.equal(archiveUrl.searchParams.get('mobeScenario'), 'j2=m04');
    const opened = dev.context.waitForEvent('page');
    await archiveLink.click();
    const archived = await opened;
    await archived.waitForLoadState('networkidle');
    await dev.page.keyboard.press('Escape');
    await collapseTools(dev.page);
    assert.equal(dev.page.url(), originalUrl);
    assert.deepEqual(
      snapshotMismatches(before, await captureParitySnapshot(dev.page), 'active journey after archive selection'),
      [],
      'archived selections must not replace the active journey',
    );
    await openContacts(archived);
    const after = await captureParitySnapshot(archived);
    const productionUrl = new URL(servers.production.url);
    productionUrl.search = archiveUrl.search;
    const production = await openParityPage(browser, {
      url: productionUrl.toString(),
      viewport: { width: 1440, height: 900 },
    });
    try {
      await openContacts(production.page);
      assert.deepEqual(
        snapshotMismatches(after, await captureParitySnapshot(production.page), 'scenario j2=m04 Agent page'),
        [],
        'the archived dev entry must equal the production entry loaded with the same scenario id',
      );
    } finally {
      await production.context.close();
    }
  } finally {
    await dev.context.close();
  }
});

test('production parity entry honors the canonical mobeScenario parameter', async () => {
  const viewport = { width: 1440, height: 900 };
  const production = await openParityPage(browser, {
    url: parityUrl(servers.production.url, { scenario: PRODUCT_SCENARIO }),
    viewport,
  });
  try {
    await waitForVisible(
      production.page,
      production.page.locator('.app-frame[data-shell-page="chat"]'),
      8_000,
      'mobeScenario must drive the parity composition on the dist-parity entry; gui/src/main.tsx (WP1) must read mobeScenario and gate the mock entry behind __MOBE_PARITY__',
    );
    await openContacts(production.page);
    assert.equal(await directoryAgent(production.page).count(), 1, 'mobeScenario=j2=m04 must select the Contract Mock Agent directory on the parity entry');
    const bootstrapVisible = await production.page.locator('.bootstrap-page').isVisible().catch(() => false);
    assert.equal(bootstrapVisible, false, 'the parity entry must not render the bootstrap failure page');
  } finally {
    await production.context.close();
  }
});

test('dist-parity production entry mounts no development tools', async () => {
  const production = await openParityPage(browser, {
    url: parityUrl(servers.production.url),
    viewport: { width: 1440, height: 900 },
  });
  try {
    await assertFloatingToolsAbsent(production.page, 'dist-parity 1440px');
  } finally {
    await production.context.close();
  }
});

test('persistent dev chrome is removed from the product tree on both entries', async () => {
  const { dev, production } = await openBothEntries({ width: 1440 });
  try {
    await assertNoPersistentDevChromeInProductRoot(dev.page, 'dev entry');
    await assertNoPersistentDevChromeInProductRoot(production.page, 'dist-parity entry');
    const devProbe = await probeDevTools(dev.page);
    assert.equal(devProbe.toolsRootPresent, true, 'dev entry must keep the floating tools layer outside #root');
  } finally {
    await closeEntry(dev);
    await closeEntry(production);
  }
});

for (const width of [375, 1440]) {
  test(`dev tools ball stays the topmost clickable element over a shown toast at ${width}px`, async () => {
    const dev = await openParityPage(browser, {
      url: parityUrl(servers.dev.url),
      viewport: { width, height: 900 },
    });
    try {
      await dev.page.evaluate(() => {
        const host = document.createElement('div');
        host.className = 'toast-host';
        host.innerHTML = `<div class="toast-float" data-test-toast-host>${'<div class="toast toast-warning"><span class="toast-text">导出暂不可用。</span></div>'.repeat(4)}</div>`;
        (document.querySelector('.app') ?? document.getElementById('root')).appendChild(host);
      });
      const geometry = await dev.page.evaluate(({ ball, host }) => {
        const fab = document.querySelector(ball).getBoundingClientRect();
        const toasts = document.querySelector(host).getBoundingClientRect();
        const x = fab.left + fab.width / 2;
        const y = fab.top + fab.height / 2;
        const top = document.elementFromPoint(x, y);
        return {
          overlaps: fab.left < toasts.right && fab.right > toasts.left && fab.top < toasts.bottom && fab.bottom > toasts.top,
          topIsBall: top?.closest(ball) !== null,
          topDescription: top ? `${top.tagName}.${top.className}` : null,
        };
      }, { ball: DEV_TOOLS_TOGGLE_SELECTOR, host: '[data-test-toast-host]' });
      assert.equal(geometry.overlaps, true, 'the toast must cover the ball position for this check to mean anything');
      assert.equal(geometry.topIsBall, true, `the ball must be topmost at its centre, found ${geometry.topDescription}`);
      await dev.page.locator(DEV_TOOLS_TOGGLE_SELECTOR).click({ timeout: 2_000 });
      await dev.page.locator(DEV_TOOLS_PANEL_SELECTOR).waitFor({ state: 'visible', timeout: 5_000 });
    } finally {
      await dev.context.close();
    }
  });
}
