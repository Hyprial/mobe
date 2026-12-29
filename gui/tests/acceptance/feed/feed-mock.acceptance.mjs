/**
 * Decision record (GUI rework P5 browser acceptance, 2026-12-09; P5-plan §6):
 * - Drives the actual `mobe gui` CLI on the Contract Mock `success` preset at 1440 and 390 wide and walks the
 *   feed and notifications flows through the shell's own controls: the sidebar 动态 entry and the 通知 bell,
 *   the page's 筛选 menu and the card buttons. Nothing is answered by the test: every reply comes from the
 *   contract examples through the session host.
 * - The launch grant is single-use, so one browser context carries both widths: the viewport is resized and the
 *   page reloaded, which keeps the session and starts the app again on the chat page.
 * - The current route is read from `.app-frame[data-shell-page]`; page controls are looked up inside the page
 *   root `.app-main > .ui-shell-page` with exact names, shell controls inside `.app-sidebar`. On the phone the
 *   sidebar is the home screen, so a flow that needs it goes back first; the way back is looked up in
 *   `.app-main`, because a page without its own frame (the device page) gets the shell's 「返回」 bar outside
 *   `.ui-shell-page`.
 * - A notification that names this machine opens a device section (平台接入), a sub-page whose visible way back is
 *   「返回设备页」 while a hidden 「返回」 stays in `.app-main`. Going home on the phone therefore presses the visible
 *   back control one level at a time, at most three levels, until the sidebar shows.
 * - 我赞过的 becomes empty by unliking its only post (B09): the `liked` example holds the liked release post and
 *   the `unlike` example answers the write.
 * - Share copies with clipboard permission granted and reads the clipboard back. The refused leg revokes the
 *   permission; when the headless browser still allows the write, the leg reports which way it went instead of
 *   faking a refusal.
 * - Pasting a whole feed reference into the sidebar search opens its post through the shared feed route.
 * - Screenshots go to MOBE_FEED_EVIDENCE_DIR when it is set.
 * - TST-4 (2026-12-10): the device page keeps a hidden shell 「返回」 next to its
 *   visible 「返回设备页」. `toSidebar` waits for the visible `.ui-shell-back` to
 *   mount, then falls back to any visible `.app-main` back control; a role/name
 *   locator alone could resolve the hidden button and time out.
 */

import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import test from 'node:test';
import { launchBrowser } from '../support/browser.mjs';
import { startActualGui, stopChild, terminateGuiAndCheck } from '../support/cli.mjs';
import {
  CONNECTED_READY,
  delay,
  driverEnabled,
  exists,
  prepareRoot,
  recordNotRun,
  waitFor,
  withRoot,
} from '../support/home.mjs';

const WIDTHS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'phone', width: 390, height: 844 },
];
const GROUP_ID = 'g.5nwm5tv7i6fkxiryphjufinzvu';
const DIRECT_ID = 'c.conversationoneaaaaaaaaaaa';
const RELEASE_BLOCK = '5d0b7c1e-2f4a-5b8c-9d3e-6a1f0b2c4d5e';
const DIRECT_BLOCK = 'recap-direct-design-01';
const RELEASE = `${GROUP_ID}/${RELEASE_BLOCK}`;
const DESIGN = `${DIRECT_ID}/${DIRECT_BLOCK}`;
const RELEASE_REF = `mobe://feed/${GROUP_ID}/${RELEASE_BLOCK}`;
const REAUTH = 'Lark on studio needs authorizing again.';

const shellPage = (page, name) => page.locator(`.app-frame[data-shell-page="${name}"]`);
const pageRoot = (page) => page.locator('.app-main > .ui-shell-page');
const feedPage = (page) => page.locator('[data-page="feed"]');
const card = (page, blockKey) => feedPage(page).locator(`[data-block-key="${blockKey}"]`);
const sidebar = (page) => page.locator('.app-sidebar');
const BACK = /^(返回对话|返回|返回设备页)$/;

async function snap(page, name) {
  const directory = process.env.MOBE_FEED_EVIDENCE_DIR;
  if (!directory) return;
  await mkdir(directory, { recursive: true });
  await delay(250);
  await page.screenshot({ path: join(directory, `${name}.png`), fullPage: true });
}

async function visibleBack(page) {
  const shellBack = page.locator('.app-main .ui-shell-back:visible').first();
  await shellBack.waitFor({ state: 'visible', timeout: 5_000 }).catch(() => {});
  if (await shellBack.count() > 0) {
    const label = await shellBack.getAttribute('aria-label');
    if (label !== null && BACK.test(label)) return { back: shellBack, label };
  }
  const candidates = page.locator('.app-main button[aria-label]:visible');
  for (let index = 0; index < await candidates.count(); index += 1) {
    const candidate = candidates.nth(index);
    const label = await candidate.getAttribute('aria-label');
    if (label !== null && BACK.test(label)) return { back: candidate, label };
  }
  throw new Error('no visible back control in .app-main');
}

async function toSidebar(page) {
  for (let level = 0; level < 3 && !(await sidebar(page).isVisible()); level += 1) {
    const { back, label } = await visibleBack(page);
    await back.click();
    const same = page.locator('.app-main').getByRole('button', { name: label, exact: true }).filter({ visible: true });
    await waitFor(async () => (await sidebar(page).isVisible()) || (await same.count()) === 0, `left the page behind ${label}`, 10_000);
  }
  await sidebar(page).waitFor();
}

async function openFeed(page) {
  await toSidebar(page);
  await sidebar(page).getByRole('button', { name: /^动态/ }).click();
  await shellPage(page, 'feed').waitFor();
  await feedPage(page).waitFor();
}

async function selectList(page, label) {
  await pageRoot(page).getByRole('button', { name: '筛选', exact: true }).click();
  await page.getByRole('menu', { name: '筛选' }).getByRole('menuitem', { name: label, exact: true }).click();
}

function watchRequests(page, origin) {
  const calls = [];
  page.on('request', (request) => {
    const url = new URL(request.url());
    if (url.origin !== origin || !url.pathname.startsWith('/daemon/request/')) return;
    calls.push({ method: decodeURIComponent(url.pathname.slice('/daemon/request/'.length)), body: request.postData() ?? '' });
  });
  return {
    all: () => calls.map((call) => call.method),
    of: (method) => calls.filter((call) => call.method === method).map((call) => JSON.parse(call.body || '{}')),
  };
}

async function feedFlows(page, requests, label) {
  const result = {};
  await openFeed(page);
  await card(page, RELEASE).waitFor();
  result.cards = await feedPage(page).locator('[data-block-key]').count();
  await snap(page, `${label}-06-feed`);

  await card(page, DESIGN).getByRole('button', { name: '只看 #design 的动态', exact: true }).click();
  const clear = pageRoot(page).getByRole('button', { name: '退出筛选', exact: true });
  await clear.waitFor();
  result.tagRequest = requests.of('feed.blocks.recover').at(-1)?.tag ?? null;
  result.tagTitle = (await pageRoot(page).locator('h1').first().innerText()).includes('design');
  await snap(page, `${label}-153-tag-filter`);
  await clear.click();
  await clear.waitFor({ state: 'hidden' });
  result.clearedRequestHasTag = Object.hasOwn(requests.of('feed.blocks.recover').at(-1) ?? {}, 'tag');

  await card(page, RELEASE).getByRole('button', { name: /^评论/ }).click();
  const composer = card(page, RELEASE).getByLabel('续写这段对话', { exact: true });
  await composer.waitFor();
  await snap(page, `${label}-41-comment`);
  const postsBefore = requests.of('conversations.post').length;
  await composer.fill('please tag the release');
  await card(page, RELEASE).getByRole('button', { name: '续写', exact: true }).click();
  await waitFor(async () => requests.of('conversations.post').length === postsBefore + 1, 'one conversations.post', 10_000);
  await waitFor(async () => (await composer.count()) === 0 || (await composer.inputValue()) === '', 'composer cleared', 10_000);
  await delay(500);
  result.posts = requests.of('conversations.post').length - postsBefore;
  result.postedTo = requests.of('conversations.post').at(-1)?.conversationId ?? null;

  await selectList(page, '与我有关');
  const relatedRow = feedPage(page).locator('.feed-related__row').first();
  await relatedRow.waitFor();
  await snap(page, `${label}-related`);
  await relatedRow.click();
  await card(page, RELEASE).waitFor();
  await waitFor(async () => ((await card(page, RELEASE).getAttribute('class')) ?? '').includes('feed-card--target'),
    'related row focuses its post', 10_000);
  result.relatedFocused = true;

  await selectList(page, '我赞过的');
  await feedPage(page).getByRole('link', { name: /^查看原动态：/ }).first().waitFor();
  result.likedCards = await feedPage(page).locator('[data-block-key]').count();
  await snap(page, `${label}-154-liked`);
  await card(page, RELEASE).getByRole('button', { name: /^喜欢/ }).click();
  await waitFor(async () => (await feedPage(page).locator('[data-block-key]').count()) === 0, 'liked list emptied', 10_000);
  result.likedEmpty = await feedPage(page).locator('[data-block-key]').count();
  result.unlike = requests.of('feed.blocks.like.set').at(-1) ?? null;
  await feedPage(page).getByText('暂无符合筛选的动态。').waitFor();
  const showAll = feedPage(page).getByRole('button', { name: '查看全部动态' });
  result.likedShowAll = await showAll.isVisible();
  await snap(page, `${label}-liked-empty`);
  await showAll.click();
  await waitFor(async () => (await feedPage(page).locator('[data-block-key]').count()) > 0, 'show all lists posts again', 10_000);
  result.showAllCards = await feedPage(page).locator('[data-block-key]').count();
  return result;
}

async function notificationFlows(page, label) {
  const result = {};
  await toSidebar(page);
  const bell = () => sidebar(page).getByRole('button', { name: /^通知/ });
  await bell().click();
  await page.getByText(REAUTH, { exact: true }).waitFor();
  await snap(page, `${label}-04-notifications`);
  await page.getByRole('button', { name: '全部', exact: true }).click();
  await shellPage(page, 'notifications').waitFor();
  result.page = true;
  await snap(page, `${label}-notifications-page`);

  await toSidebar(page);
  await bell().click();
  const row = page.locator('.app-popover, [role="dialog"]').getByText(REAUTH, { exact: true });
  await (await row.count() > 0 ? row.first() : page.getByText(REAUTH, { exact: true }).last()).click();
  await shellPage(page, 'device').waitFor();
  result.device = true;
  await snap(page, `${label}-150-notif-device`);
  return result;
}

async function shareFlows(page, context, origin, label) {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'], { origin });
  await openFeed(page);
  await card(page, RELEASE).getByRole('button', { name: /^分享/ }).click();
  await card(page, RELEASE).getByText('链接已复制。', { exact: true }).waitFor();
  const copied = await page.evaluate(() => navigator.clipboard.readText());
  await snap(page, `${label}-42-share-copied`);

  await context.clearPermissions();
  await page.waitForTimeout(2_200);
  await card(page, RELEASE).getByRole('button', { name: /^分享/ }).click();
  const dialog = page.getByRole('dialog');
  const copiedAgain = card(page, RELEASE).getByText('链接已复制。', { exact: true });
  await waitFor(async () => (await dialog.count()) > 0 || (await copiedAgain.count()) > 0, 'share outcome', 10_000);
  let refused = 'write-allowed';
  let dialogLink = null;
  if (await dialog.count() > 0) {
    refused = 'dialog';
    dialogLink = (await dialog.innerText()).includes(RELEASE_REF);
    await snap(page, `${label}-180-share-dialog`);
    await dialog.getByRole('button', { name: '关闭分享' }).click();
  }
  return { copied, refused, dialogLink };
}

async function runViewport(page, context, origin, requests, viewport) {
  await page.setViewportSize({ width: viewport.width, height: viewport.height });
  await page.reload({ waitUntil: 'domcontentloaded' });
  await page.locator(CONNECTED_READY).waitFor();
  await toSidebar(page);
  await sidebar(page).getByRole('button', { name: '搜索', exact: true }).click();
  const search = page.getByRole('searchbox', { name: '搜索对话', exact: true });
  await search.focus();
  const resolved = page.waitForResponse(response => {
    if (response.url() !== origin + '/daemon/request/feed.blocks.recover') return false;
    const { conversationId, blockId } = response.request().postDataJSON();
    return conversationId === GROUP_ID && blockId === RELEASE_BLOCK;
  });
  await search.evaluate((input, ref) => {
    const clipboardData = new DataTransfer();
    clipboardData.setData('text/plain', ref);
    input.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }));
  }, RELEASE_REF);
  const resolution = await resolved;
  assert.equal(resolution.status(), 200);
  const { result } = await resolution.json();
  const matched = result.items.find(item => item.ref === RELEASE_REF);
  assert.equal(matched.conversationId, GROUP_ID);
  assert.equal(matched.blockId, RELEASE_BLOCK);
  assert.ok(matched.org);
  assert.equal(resolution.request().postDataJSON().org, matched.org);
  assert.equal(resolution.request().postDataJSON().ticket, result.ticket);
  await feedPage(page).locator(`[data-block-key="${RELEASE}"].feed-card--target`).waitFor();
  const feed = await feedFlows(page, requests, viewport.name);
  const notifications = await notificationFlows(page, viewport.name);
  const share = await shareFlows(page, context, origin, viewport.name);
  return { feed, notifications, share };
}

async function runFeedBrowser(handoffPath, launchUrl, origin) {
  const browser = await launchBrowser();
  try {
    const context = await browser.newContext({ viewport: { width: WIDTHS[0].width, height: WIDTHS[0].height } });
    const page = await context.newPage();
    page.setDefaultTimeout(20_000);
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    const requests = watchRequests(page, origin);
    await page.goto(launchUrl, { waitUntil: 'domcontentloaded' });
    await page.locator(CONNECTED_READY).waitFor();
    await waitFor(async () => !(await exists(handoffPath)), 'consumed handoff removal', 10_000);
    const results = {};
    for (const viewport of WIDTHS) results[viewport.name] = await runViewport(page, context, origin, requests, viewport);
    const legacyCalls = requests.all().filter(
      (name) => (/^feed\./.test(name) && !/^feed\.blocks\./.test(name)) || /^conversations\.recaps?\./.test(name),
    );
    assert.deepEqual(legacyCalls, []);
    assert.deepEqual(errors, []);
    return results;
  } finally {
    await browser.close();
  }
}

test('actual CLI Contract Mock feed and notifications at 1440 and 390', { timeout: 600_000 }, async () => {
  if (!driverEnabled('contract-mock')) {
    recordNotRun('actual-cli feed-mock', 'filtered by MOBE_ACCEPTANCE_DRIVERS');
    return;
  }
  await withRoot('mobe-gui-feed-mock-', async (root) => {
    let gui = null;
    try {
      await prepareRoot(root);
      gui = await startActualGui({ root, driver: 'contract-mock', scenario: 'success', ttlMs: 180_000 });
      const results = await runFeedBrowser(gui.handoffPath, gui.launchUrl, gui.origin);
      for (const viewport of WIDTHS) {
        const result = results[viewport.name];
        assert.equal(result.feed.cards, 2, viewport.name);
        assert.equal(result.feed.tagRequest, 'design', viewport.name);
        assert.equal(result.feed.tagTitle, true, viewport.name);
        assert.equal(result.feed.clearedRequestHasTag, false, viewport.name);
        assert.equal(result.feed.posts, 1, viewport.name);
        assert.equal(result.feed.postedTo, GROUP_ID, viewport.name);
        assert.equal(result.feed.relatedFocused, true, viewport.name);
        assert.equal(result.feed.likedCards, 1, viewport.name);
        assert.equal(result.feed.likedEmpty, 0, viewport.name);
        assert.equal(result.feed.likedShowAll, true, viewport.name);
        assert.equal(result.feed.showAllCards, 2, viewport.name);
        assert.deepEqual(result.feed.unlike, { conversationId: GROUP_ID, blockId: RELEASE_BLOCK, liked: false }, viewport.name);
        assert.equal(result.notifications.page, true, viewport.name);
        assert.equal(result.notifications.device, true, viewport.name);
        assert.equal(result.share.copied, RELEASE_REF, viewport.name);
        if (result.share.refused === 'dialog') assert.equal(result.share.dialogLink, true, viewport.name);
        process.stdout.write(
          `PASS actual-cli feed-mock ${viewport.name} ${viewport.width}x${viewport.height} share-refused=${result.share.refused}\n`,
        );
      }
      await terminateGuiAndCheck(gui);
    } finally {
      if (gui !== null && gui.child.exitCode === null) await stopChild(gui.child);
    }
  });
});
