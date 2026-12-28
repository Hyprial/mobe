/** F19.04. Inspect the organisation's entry and independently use the Agent's own list controls. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { delay, waitFor } from '../support/home.mjs';
import { sidebarPill } from '../org/org-page.mjs';
import { openContacts } from '../support/browser.mjs';
import { agents, panel } from './agent-setup.mjs';
import { button, from, inBrowser } from './journey.mjs';
import { verifyProvider } from './service-contacts.mjs';

async function available(ipc, org) {
  const { agents: local } = await ipc('agent.list');
  const candidates = [];
  for (const agent of local) {
    const { orgs } = await ipc('agent.org.list', { name: agent.uri });
    const found = orgs.filter(item => item.spaceId === org.spaceId);
    if (found.length !== 1 || typeof found[0].listed !== 'boolean') throw new Error('missing directory state');
    if (!found[0].listed) candidates.push(agent.uri);
  }
  return { total: local.length, candidates };
}

async function management(page, ipc, org, check, candidate) {
  const state = await available(ipc, org);
  const target = (await ipc('org.list')).orgs.filter(row => row.org === org.org && row.spaceId === org.spaceId);
  if (target.length !== 1 || target[0].role !== 'owner') throw new Error('expected the organization owner');
  console.log('F19.04 candidates', state.total, state.candidates.length, Boolean(candidate));
  await check('action', async () => {
    assert.deepEqual(state.candidates, candidate ? [candidate.uri] : []);
    await sidebarPill(page).click();
    const picker = page.getByRole('group', { name: '切换组织' });
    const row = picker.locator('[data-org="' + org.org + '"]');
    await button(row, '管理 ' + org.name).click();
    const view = page.locator('[data-page="org-manage"]');
    await page.getByRole('heading', { name: '管理组织 · ' + org.name, exact: true }).waitFor();
    await view.locator('[data-org-section="basics"]').waitFor();
    const entries = view.locator('button,[role=tab]').filter({ hasText: /^\s*(管理\s*)?Agent\s*$/ });
    console.log('F19.04 management tabs', await view.getByRole('tab').count(), 'Agent entries', await entries.count());
    assert.equal(await entries.count(), 1, 'expected the Agent section in the organization management page');
    await entries.click();
    await button(view, /添加\s*Agent/).click();
    const create = page.getByText(/新建\s*Agent|创建\s*Agent/).first();
    await create.waitFor();
    if (!candidate) {
      assert.equal((await available(ipc, org)).candidates.length, 0);
      await page.keyboard.press('Escape');
      return;
    }
    await page.getByText(candidate.displayName || candidate.agentId, { exact: true }).first().click();
    const confirm = button(page.getByRole('dialog'), /^(添加|确定|确认添加)$/);
    if (await confirm.isVisible()) await confirm.click();
    await waitFor(async () => !(await available(ipc, org)).candidates.includes(candidate.uri),
      'selected Agent appears in the target directory', 6000);
  });
}

await verifyProvider('F19.04', fileURLToPath(import.meta.url), async (viewer, fixture, { check, block }, browser) => {
  await agents(async ({ page, ipc, fixture, methods }) => {
    const { agent, conversationId, orgs } = fixture;
    const read = async () => {
      const actor = (await ipc('agent.list')).agents.find(a => a.agentId === agent.agentId);
      const cell = (await ipc('agent.cell.get', { name: agent.uri })).cell;
      const directory = await ipc('targets', { kind: 'agent' });
      const target = directory.targets.find(t => t.agentId === agent.agentId);
      const history = await ipc('conversations.history', { from, conversationId, mode: 'tail', limit: 40 });
      const permissions = [];
      for (const { org } of orgs) {
        const { granted, received } = await ipc('service.grants', { org });
        permissions.push({ granted, received });
      }
      assert.ok(actor && target && JSON.stringify(history).includes(agent.agentId));
      return {
        owner: actor.owner, agent: actor.uri, target: target.targetUri, group: history.conversationId,
        events: history.entries.map(entry => entry.messageId), permissions, role: cell.params.responsibility,
      };
    };
    const original = await read();
    await management(page, ipc, orgs[0], check);
    const info = await panel(page);
    const remove = button(info, '移出清单：测试一组');
    const returnToList = button(info, '放回清单：测试一组');
    const other = button(info, '移出清单：测试二组');
    await check('outcome', async () => {
      await remove.waitFor();
      await other.waitFor();
      await remove.click();
      await button(page.getByRole('dialog'), '移出').click();
      await returnToList.waitFor();
      assert.ok(await other.isVisible());
      assert.deepEqual(await read(), original);
      assert.equal(methods.filter(m => ['agent.delete', 'service.grant', 'service.revoke'].includes(m)).length, 0);
    });
    await check('recovery', async () => {
      await returnToList.click();
      await remove.waitFor();
      await delay(500);
      assert.ok(await other.isVisible());
      assert.deepEqual(await read(), original);
    });
    if (await remove.isVisible()) {
      await remove.click();
      await button(page.getByRole('dialog'), '移出').click();
      await returnToList.waitFor();
      await management(page, ipc, orgs[0], check, agent);
    } else {
      block('action', 'Could not prepare a separate unlisted Agent');
    }
  });
  await agents(({ page, ipc, fixture }) => management(page, ipc, fixture, check), {
    seed: ipc => ipc('org.create', { name: '测试新组', spaceId: randomUUID() }),
  });

  const [actor] = fixture.people;
  const readOnly = async () => {
    const { page } = viewer;
    await openContacts(page);
    const row = page.locator('[data-contacts-group="agents"] .contacts__row').filter({ hasText: 'project-helper' });
    await row.getByRole('button').first().click();
    const dialog = page.getByRole('dialog', { name: 'project-helper', exact: true });
    const text = await dialog.innerText();
    assert.ok(text.includes(actor.owner.replace(/^user:/, '')));
    assert.doesNotMatch(text, /编辑资料|移出清单|放回清单|授予调用/);
    assert.ok(!viewer.methods.some(method => ['agent.org.add', 'agent.org.remove', 'service.grant'].includes(method)));
  };
  await check('recovery', readOnly);
  const root = fixture.others[0];
  await inBrowser({ root, browser, socket: join(root, 'state', 'daemon.sock'), visit: async session => {
    const { page, ipc } = session;
    const sender = (await ipc('targets', { kind: 'user' })).targets.find(r => r.status === 'local-inbox').targetUri;
    const { conversationId } = await ipc('conversations.create', {
      from: sender, title: '保留群', members: [actor.id], idempotencyKey: randomUUID(),
    });
    const retained = async () => {
      const { entries } = await ipc('conversations.history', { from: sender, conversationId, mode: 'tail' });
      const { granted } = await ipc('service.grants', { org: fixture.org });
      const grants = granted.filter(r => r.effective).map(r => r.grantId);
      assert.deepEqual(grants, [fixture.grant]);
      assert.ok(JSON.stringify(entries).includes(actor.id));
      assert.ok((await ipc('agent.list')).agents.some(a => a.uri === actor.uri && a.owner === actor.owner));
      return entries;
    };
    const original = await retained();
    await check('outcome', async () => {
      const info = await panel(page);
      const list = async () => (await ipc('agent.org.list', { name: actor.uri })).orgs;
      const current = await list();
      const matches = current.filter(entry => entry.spaceId === fixture.org.slice(6));
      assert.equal(matches.length, 1);
      const [selected] = matches;
      assert.ok(selected.listed);
      assert.equal(current.filter(entry => entry.org === selected.org).length, 1);
      const remove = button(info, '移出清单：' + selected.org);
      const restore = button(info, '放回清单：' + selected.org);
      await remove.click();
      await button(page.getByRole('dialog'), '移出').click();
      await restore.waitFor();
      const hidden = await list();
      assert.equal(hidden.find(entry => entry.spaceId === selected.spaceId)?.listed, false);
      const others = rows => rows.filter(entry => entry.spaceId !== selected.spaceId);
      assert.deepEqual(others(hidden), others(current));
      assert.deepEqual(await retained(), original);
      await restore.click();
      await remove.waitFor();
      assert.deepEqual(await list(), current);
      assert.deepEqual(await retained(), original);
      assert.equal(session.count('service.grant') + session.count('service.revoke'), 0);
      console.log('existing active grant, group, agent and owner retained across both writes');
    });
  } });
});
