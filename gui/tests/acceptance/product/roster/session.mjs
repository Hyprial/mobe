import assert from 'node:assert/strict';
import { waitFor } from '../../support/home.mjs';
import { button } from '../journey.mjs';
import { assertNoWrites, assertVerifiedRoster, assertSafe, targetsRoster } from './observations.mjs';

export const management = page => page.locator('[data-page="org-manage"]');
export const rosterTab = page => management(page).getByRole('tab', { name: '成员名册', exact: true });
const retry = page => button(management(page), '重新读取');
const mutation = /邀请成员|添加成员|新增成员|移出组织|移除成员|更换归属|变更归属|调整归属|转移成员|迁移成员|确认移除|确认添加|确认变更|确认迁移|确认转移/;

export async function verifySource(ipc, fixture) {
  const { spaceId, name, accounts } = fixture;
  const { orgs } = await ipc('org.list');
  const selected = orgs.filter(row => row.org === fixture.org && row.spaceId === spaceId);
  assert.equal(selected.length, 1);
  assert.equal(selected[0].name, name);
  assert.equal(selected[0].role, 'owner');
  const response = await ipc('orgfs.members', { spaceId });
  assertVerifiedRoster(response, spaceId, accounts);
}

export async function visibleRoster(area, accounts) {
  const rows = area.getByRole('listitem');
  await rows.filter({ has: area.page().getByText(accounts[0], { exact: true }) }).getByText('所有者 · 我', { exact: true }).waitFor();
  for (const account of accounts) await rows.getByText(account, { exact: true }).waitFor();
  assert.equal(await rows.count(), accounts.length);
}

export async function assertLocked({ page, methods }) {
  const changes = await page.getByRole('button', { name: mutation }).all();
  const enabled = await Promise.all(changes.map(button => button.isEnabled()));
  const stale = page.getByRole('dialog').filter({ hasText: /移出组织|确认移除|确认添加|确认变更/ });
  const confirmations = await stale.count();
  console.log('roster check', { enabledChanges: enabled.filter(Boolean).length, confirmations });
  assertSafe(methods, enabled.filter(Boolean).length, confirmations);
}

export function outage(session, fixture) {
  const { page, ipc, methods } = session;
  const { spaceId, accounts } = fixture;
  const endpoint = new URL('/daemon/request/orgfs.members', page.url()).href;
  const target = request => targetsRoster(request, endpoint, spaceId);
  const aborted = new Set();
  const failures = new Set();
  page.on('requestfailed', request => {
    if (aborted.has(request)) failures.add(request);
  });
  const disconnect = async route => {
    const request = route.request();
    if (!target(request)) return route.continue();
    aborted.add(request);
    await route.abort('connectionfailed');
  };
  const read = async action => {
    const [request] = await Promise.all([page.waitForRequest(target), action()]);
    const response = await request.response();
    assert.equal(response?.status(), 200);
    const body = await response.json();
    assert.equal(body.ok, true);
    assertVerifiedRoster(body.result, spaceId, accounts);
  };
  return {
    read,
    start: () => page.route(endpoint, disconnect),
    async observed() {
      await waitFor(() => failures.size > 0, 'targeted roster request failed', 8500);
      await verifySource(ipc, fixture);
      console.log('targeted roster read failed, daemon verified', { expectedRows: accounts.length });
    },
    async recover(check, block) {
      if (!await retry(page).isVisible()) {
        block('recovery', 'no roster reread control');
        return;
      }
      await check('recovery', async () => {
        await page.unroute(endpoint, disconnect);
        await read(() => retry(page).click());
        const tab = rosterTab(page);
        await tab.waitFor();
        if (await tab.getAttribute('aria-selected') !== 'true') await tab.click();
        const panel = management(page).locator('[data-org-section="roster"]');
        await visibleRoster(panel, accounts);
        await button(panel, '邀请成员').waitFor();
        assert.ok(await button(panel, '邀请成员').isEnabled());
        assert.equal(await management(page).getByText(/旧名单|旧名册|只读|上次读取/).count(), 0);
        await verifySource(ipc, fixture);
        assert.equal(await page.getByRole('dialog').count(), 0);
        assertNoWrites(methods);
      });
    },
  };
}
