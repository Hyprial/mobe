/**
 * E2E-032 follows the sidebar selection, the selected organisation's roster
 * and the machine directory refresh. Capture synthetic organisation IDs and
 * the scope of roster rows, never a machine name or membership payload.
 */
import { recordDaemonRequests, openHandoff, runMain, waitForAnswer } from '../_gui_browser/page.mjs';

function shape(value) {
  if (Array.isArray(value)) return { length: value.length };
  if (value !== null && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([key, inner]) => [
      key,
      Array.isArray(inner) ? { length: inner.length } : inner === null ? null : typeof inner,
    ]));
  }
  return value === null ? null : typeof value;
}

function summarize(method, result) {
  if (method === 'org.list' && Array.isArray(result?.orgs)) {
    return { syncStates: result.orgs.map(row => row.authority?.syncState ?? null) };
  }
  if (method === 'orgfs.members' && Array.isArray(result?.members)) {
    return { spaceIds: [...new Set(result.members.map(member => member.space_id))] };
  }
  if (method !== 'org.network' || result === null || typeof result !== 'object') return undefined;
  return {
    orgs: shape(result.orgs),
    unavailableOrgs: Array.isArray(result.unavailableOrgs) ? result.unavailableOrgs.length : null,
    dataProblems: Array.isArray(result.dataProblems)
      ? result.dataProblems.map((problem) => problem?.code ?? problem?.kind ?? typeof problem)
      : null,
    directory: shape(result.directory),
    selfKeys: result.self && typeof result.self === 'object' ? Object.keys(result.self).sort() : null,
  };
}

await runMain(async (config, browser, result) => {
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(30_000);
  const recorder = recordDaemonRequests(page, config.origin, summarize);
  result.requests = recorder.entries;
  result.pageErrors = recorder.errors;
  result.boundary = recorder.boundary;
  const facts = {};
  result.facts = facts;

  const pill = page.locator('.app-sidebar').getByRole('button', { name: '当前组织，点击切换', exact: true });
  const switcher = page.getByRole('group', { name: '切换组织', exact: true });
  const rows = switcher.locator('li[data-org]');
  const current = rows.filter({ has: page.locator('button[aria-current="true"]') });
  const title = page.locator('main .org-overview__name');
  const shell = page.locator('.app-frame');
  const read = (phase, method, org) => waitForAnswer(
    recorder,
    entry => entry.phase === phase && entry.method === method && (!org || entry.org === org),
    `${method} in ${phase}`,
  );

  async function openSwitcher() {
    await pill.click();
    await current.waitFor();
    return current.getAttribute('data-org');
  }

  await openHandoff(page, config.handoffPath, config.origin);
  facts.handoffConsumed = true;
  facts.viewedBefore = await openSwitcher();
  facts.selectorOptions = await rows.evaluateAll(items => items.map(item => item.dataset.org));
  facts.titleBefore = await pill.getAttribute('aria-description');
  facts.pageBefore = await shell.getAttribute('data-shell-page');
  if (!config.orgIds.includes(facts.viewedBefore)) throw new Error('Unlisted initial organisation');
  const target = config.orgIds.find(id => id !== facts.viewedBefore);
  facts.target = target;
  await read('open', 'org.network', facts.viewedBefore);

  recorder.phase = 'switch';
  const choice = switcher.locator(`li[data-org="${target}"] .org-switcher__select`);
  facts.targetLabel = await choice.getAttribute('aria-label');
  await choice.click();
  await switcher.waitFor({ state: 'hidden' });
  await read('switch', 'org.list');
  await read('switch', 'org.network', target);
  await read('switch', 'orgfs.members');
  facts.viewedInMembers = await openSwitcher();
  facts.pageAfterSelection = await shell.getAttribute('data-shell-page');
  recorder.phase = 'roster';
  await current.getByRole('button', { name: '组织名册 · ' + facts.targetLabel, exact: true }).click();
  const members = page.locator('[data-page="org"] [data-org-section="members"]');
  await members.waitFor();
  await read('roster', 'org.network', target);
  await read('roster', 'orgfs.members');
  facts.titleAfter = await title.innerText();
  facts.ownerVisible = await members.getByRole('listitem').filter({ hasText: config.owner })
    .getByText('所有者 · 我', { exact: true }).isVisible();

  const machines = page.getByRole('tablist', { name: '组织页签' }).getByRole('tab', { name: '机器', exact: true });
  await machines.waitFor();
  facts.topLevelMachinesTab = await machines.count();
  facts.machinesEnabled = await machines.isEnabled();
  recorder.phase = 'refresh';
  await machines.click();
  const panel = page.locator('[data-page="org"] [data-org-section="machines"]');
  await panel.waitFor();
  await read('refresh', 'org.list');
  await read('refresh', 'org.network', target);
  await read('refresh', 'orgfs.members');
  facts.machinesSelected = await machines.getAttribute('aria-selected') === 'true';
  facts.machinesPanelVisible = await panel.isVisible();
  facts.titleAfterRefresh = await title.innerText();
  facts.viewedAfterRefresh = await openSwitcher();
  await page.keyboard.press('Escape');
  await switcher.waitFor({ state: 'hidden' });
  if (config.screenshotPath) await page.screenshot({ path: config.screenshotPath, fullPage: true });
  recorder.phase = 'closed';
});
