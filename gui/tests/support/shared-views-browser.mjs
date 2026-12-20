/** Browser entry shared by the retired page-specific feature contracts (WP6).
 *
 * Decisions recorded here (docs/design/gui-dev-product-parity-2026-11-09.md §4.1, §5 WP6):
 * - The fixture phases run the SAME journeys on both entries under the same
 *   `mobeScenario` input (development composition and the `dist-parity`
 *   artifact). Org creation is honestly refused by the fixture org source
 *   (组织创建未完成 in the dialog, or the 创建暂不可用。 notification); the journey asserts that refusal.
 * - The Lark channel journey is gone with the channel page it exercised; the
 *   connections page mounts only the credential and platform integration
 *   sections.
 * - Retired surfaces (GUI rework F-d1, 2026-12-08): the start page navigation
 *   entry, the first-run URL switch and the organization/machine/topology
 *   scenario dimensions were deleted with their pages and their composition
 *   injections. The organization journey (which read the injected organization
 *   data) is gone with them; the j5, j6 and j7 entries keep the cross-page
 *   invariants only (no page error, no business write, no storage, no root
 *   horizontal overflow, both entries). The chat journey used to leave to the
 *   start page, the one destination that was always shown; it now leaves to
 *   用户设置 through the account menu, because the default scenario shows no
 *   Agent destination and the settings page is the destination that is never
 *   hidden.
 * - The organization journey did not pass before it was deleted (GUI rework F,
 *   2026-12-09, measured on the untouched bases 6a7b3e902a and 220fc2f689): only
 *   the j4 entry exited 0 there; j3 and linked stopped at `.chat-workspace` and
 *   j5, j6, j7 at `.org-workspace` (30 s each), because the gate's scenario
 *   string carried no `j1` dimension, so the preview composition was signed out
 *   and the shell replaced both pages with 请先登录 (known-problems KP-075). The
 *   `j1` dimension is deleted, so that fix no longer exists. On the final shell
 *   the preview composition is signed in and injects no organization source, so
 *   the shell hides the 通讯录 and 邀请成员 entries: the organization page cannot
 *   be reached from either preview entry. Each result row records this as a
 *   measurement (`orgJourney`): the row opens the ＋ menu, reads whether it
 *   offers 邀请成员 and closes the menu again (measured on both entries and all
 *   four viewports: no page error, no non-GET request, no storage write). A j5,
 *   j6, j7 or linked phase that finds 邀请成员 offered fails, because this file
 *   has no organization journey to run and a green exit must not hide that. The
 *   organization page is covered by `npm run test:acceptance` over the real
 *   daemon instead.
 * - No ＋ button means not offered (GUI rework F, critic-486 m8, 2026-12-09):
 *   the shell draws no ＋ while a composition reaches no destination through
 *   it. That is the case in the form these gates open (measured, both
 *   entries): 新对话, 新建群聊 and 创建 Agent offer no entry until their
 *   slices take them over, and the `mobeScenario=default` page injects no
 *   organization or Agent source. The same development server opened without
 *   the scenario parameter does reach 通讯录 and draws ＋ with that one
 *   entry. The guard answers `false` without opening a menu that does not
 *   exist. It still fails a j5, j6, j7 or linked phase the moment a ＋ menu
 *   offers 邀请成员 again.
 * - The final shell (GUI rework F, 2026-12-09): the main navigation tabs are
 *   gone, so the ready signal is the shell's own frame
 *   `.app-frame[data-shell-page="chat"]`, and the way from 用户设置 back to the
 *   chat page is the shell's 「返回对话」. The account menu opens from the
 *   round 「我的账号」 button and 用户设置 is the button in its head. Below the
 *   phone breakpoint (820px) the chat home is the sidebar list screen and a
 *   conversation is opened from that list, which no slice supplies yet: there
 *   the chat journey is not reachable, the result row says so, and only the
 *   cross-page invariants run. The journey itself is unchanged: the composer
 *   draft survives the 信息 panel and a round trip through 用户设置, and the
 *   draft's markup is never rendered.
 * - Unit suites retain failure/retry, invitation validation, permissions and
 *   real-controller coverage; this file keeps the cross-page browser journeys,
 *   the no-pageerror / no-business-write / no-storage invariants and evidence
 *   screenshots.
 */
import assert from 'node:assert/strict';
import { mkdirSync } from 'node:fs';
import { resolve } from 'node:path';
import { chromium } from 'playwright-core';
import { browserExecutable } from './browser.mjs';
import {
  openParityPage,
  parityUrl,
  startParityProductionServer,
  waitForVisible,
} from './dev-parity-browser.mjs';

const button = (page, name) => page.getByRole('button', { name, exact: true });
const PHONE_WIDTH = 820;
const frame = (page) => page.locator('.app-frame');
const SCENARIO_NO_TARGET_HINT = 'the linked-session baseline seeds no chat target, so this journey cannot run; owner: gui/src/dev/session/initial-session.ts (WP3)';
const ORGANISATION_ENTRIES = ['j5', 'j6', 'j7', 'linked'];
const ORGANISATION_SOURCE_HINT = 'the preview composition injects no organization source; owner of the composition data: P3';
async function offeredInPlus(page) {
  const plus = page.getByRole('toolbar', { name: '工具' }).getByRole('button', { name: '新建', exact: true });
  if ((await plus.count()) === 0) return 'no ＋ button';
  await plus.click();
  const menu = page.getByRole('menu', { name: '新建' });
  await menu.waitFor();
  const offered = (await menu.getByRole('menuitem', { name: '邀请成员' }).count()) > 0;
  await page.keyboard.press('Escape');
  await menu.waitFor({ state: 'hidden' });
  return offered ? 'offered' : 'not offered';
}

async function checkChat(page) {
  if (page.viewportSize().width <= PHONE_WIDTH) return 'not reachable at this width: a conversation is opened from the home list';
  await page.locator('.chat-workspace').waitFor();
  assert.equal(await page.locator('.chat-workspace').count(), 1);
  const noTarget = await page.getByText('暂无聊天对象').first().isVisible().catch(() => false);
  assert.equal(
    noTarget,
    false,
    `chat journey requires a chat target: ${SCENARIO_NO_TARGET_HINT}`,
  );
  const input = page.getByRole('textbox', { name: '给 Squire 的消息' });
  await input.fill('共享页面草稿 <script>');
  await button(page, '信息').click();
  await button(page, '信息').click();
  assert.equal(await input.inputValue(), '共享页面草稿 <script>');
  await button(page, '我的账号').click();
  const menu = page.getByRole('menu', { name: '账号' });
  await menu.getByRole('button', { name: '用户设置', exact: true }).click();
  await page.locator('.app-frame[data-shell-page="settings"]').waitFor();
  await button(page, '返回对话').click();
  await page.locator('.app-frame[data-shell-page="chat"]').waitFor();
  assert.equal(await input.inputValue(), '共享页面草稿 <script>');
  assert.equal(await page.locator('.chat-workspace script').count(), 0);
  return 'passed';
}

export async function verifySharedViews(feature) {
  const guiDir = resolve(import.meta.dirname, '../..');
  process.env.MOBE_GUI_HOME = guiDir;
  process.env.MOBE_BACKEND_ENDPOINT = '';
  delete process.env.MOBE_GUI_AUTH;
  delete process.env.MOBE_GUI_SETUP;
  const { startGuiServer } = await import('../../scripts/serve.mjs');
  const previousDevPreview = process.env.MOBE_GUI_DEV_PREVIEW;
  process.env.MOBE_GUI_DEV_PREVIEW = '1';
  let devServer;
  try {
    devServer = await startGuiServer({ mode: 'development', host: '127.0.0.1', port: 0, strictPort: true });
  } finally {
    if (previousDevPreview === undefined) delete process.env.MOBE_GUI_DEV_PREVIEW;
    else process.env.MOBE_GUI_DEV_PREVIEW = previousDevPreview;
  }
  const { server: productionServer } = await startParityProductionServer();
  const browser = await chromium.launch({ executablePath: browserExecutable(), timeout: 15000 });
  const evidence = process.env.MOBE_BROWSER_EVIDENCE_DIR;
  const results = [];
  try {
    const phases = [
      { mode: 'development', url: parityUrl(devServer.url), external: process.env.MOBE_TEST_DEV_URL },
      { mode: 'production', url: parityUrl(productionServer.url), external: process.env.MOBE_TEST_PRODUCT_URL },
    ];
    for (const phase of phases) {
      for (const viewport of [{ width: 375, height: 320 }, { width: 375, height: 900 }, { width: 760, height: 900 }, { width: 1440, height: 900 }]) {
        const errors = [], writes = [];
        const { context, page } = await openParityPage(browser, {
          url: phase.external ?? phase.url,
          viewport,
          beforeNavigate: (fresh) => {
            fresh.on('pageerror', error => errors.push(error.message));
            fresh.on('request', request => { if (request.method() !== 'GET') writes.push(request.url()); });
          },
        });
        try {
          await waitForVisible(
            page,
            frame(page),
            8_000,
            `${feature} ${phase.mode} ${viewport.width}x${viewport.height}: the entry must render the product shell`,
          );
          const shellPage = await frame(page).getAttribute('data-shell-page');
          assert.equal(shellPage, 'chat', `${feature} ${phase.mode}: the shell opens on the chat page`);
          const organisationEntryState = await offeredInPlus(page);
          const organisationReachable = organisationEntryState === 'offered';
          const organisationEntry = ORGANISATION_ENTRIES.includes(feature);
          assert.equal(
            organisationEntry && organisationReachable,
            false,
            `${feature} ${phase.mode} ${viewport.width}x${viewport.height}: the ＋ menu offers 邀请成员, so the organisation page is reachable and this file has no organization journey for it (${ORGANISATION_SOURCE_HINT})`,
          );
          const orgJourney = !organisationEntry
            ? 'not part of this journey'
            : organisationEntryState === 'no ＋ button'
              ? 'not reachable in the preview composition: the shell draws no ＋ button on this page, because no destination can be reached through it (the mobeScenario=default page injects no organization or Agent source and the placeholder pages offer no entry)'
              : 'not reachable in the preview composition: the ＋ menu offers no 邀请成员, because the preview composition injects no organization source';
          const chatJourney = (feature === 'j3' || feature === 'linked') ? await checkChat(page) : 'not part of this journey';
          assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'no root horizontal overflow');
          assert.deepEqual(errors, []);
          assert.deepEqual(writes, [], 'fixture composition must not perform real business writes');
          assert.equal(await page.evaluate(() => localStorage.length + sessionStorage.length), 0);
          if (evidence) {
            mkdirSync(evidence, { recursive: true });
            await page.screenshot({ path: resolve(evidence, `${feature}-${phase.mode}-${viewport.width}x${viewport.height}.png`), fullPage: true });
          }
          results.push({ mode: phase.mode, ...viewport, passed: true, chatJourney, orgJourney, organisationEntry: organisationEntryState });
        } finally { await context.close(); }
      }
    }
  } finally { await browser.close(); await devServer.close(); await productionServer.close(); }
  console.log(JSON.stringify({ contract: `shared-views-${feature}`, results, passed: true }));
}
