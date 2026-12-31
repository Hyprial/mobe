/** F19.04. Inspect the organisation's entry and independently use the Agent's own list controls. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { delay, OWNER, pairedUserId, waitFor } from '../support/home.mjs';
import { sidebarPill } from '../org/org-page.mjs';
import { openContacts } from '../support/browser.mjs';
import { agents, panel } from './agent-setup.mjs';
import { button, from, inBrowser } from './journey.mjs';
import { currentProvider, createdLocally, listedExactly, onlyNewAgent, sameOtherListings } from './directory-proof.mjs';
import { checkAccess, verifyProvider } from './service-contacts.mjs';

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

async function management({ page, ipc, count }, org, check, candidate, fresh = false) {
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
    const open = async () => {
      await button(view, /添加\s*Agent/).click();
      const modal = page.getByRole('dialog');
      await modal.waitFor();
      assert.equal(await modal.count(), 1);
      return modal;
    };
    const requestCount = () => ['agent.org.add', 'agent.org.remove', 'agent.create',
      'service.grant', 'service.revoke', 'conversations.members.add'].map(count);
    const before = requestCount();
    const list = async () => (await ipc('agent.list')).agents;
    const previous = await list();
    const modal = await open();
    if (!candidate) {
      assert.equal((await available(ipc, org)).candidates.length, 0);
      assert.match(await modal.innerText(), /没有可添加|暂无可添加|没有可供添加/);
      const create = button(modal, /^(新建|创建)\s*Agent$/);
      await create.waitFor();
      await button(modal, '取消').click();
      await modal.waitFor({ state: 'hidden' });
      assert.deepEqual(requestCount(), before);
      if (!fresh) return;
      const freshDialog = await open();
      await button(freshDialog, /^(新建|创建)\s*Agent$/).click();
      const form = page.getByRole('region', { name: '创建 Agent', exact: true });
      await form.waitFor();
      assert.deepEqual(requestCount(), before);
      const actor = 'roster-helper';
      await form.getByRole('textbox', { name: '名字', exact: true }).fill(actor);
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url().endsWith('/agent.create')),
        button(form, '创建').click(),
      ]);
      assert.equal(response.status(), 200);
      const { ok, result } = await response.json();
      assert.ok(ok && result.created);
      const created = result.agent;
      assert.equal(created.actor, actor);
      assert.ok(onlyNewAgent(previous, await list(), created));
      const names = (await ipc('targets', { kind: 'user' })).targets;
      const { self } = await ipc('org.network', { org: org.org });
      assert.ok(createdLocally(created, self, names, OWNER, 'user:u.' + pairedUserId(OWNER)));
      await waitFor(async () => listedExactly(
        await ipc('agent.org.list', { name: created.uri }), created.agentId, org.spaceId, true),
      'created Agent listed in original organisation', 8000);
      const expected = before.slice();
      expected[2]++;
      assert.deepEqual(requestCount(), expected);
      return;
    }
    const read = () => ipc('agent.org.list', { name: candidate.uri });
    const initial = await read();
    assert.ok(listedExactly(initial, candidate.agentId, org.spaceId, false));
    const choose = async picker => {
      const item = picker.getByText(candidate.displayName || candidate.actor, { exact: true });
      await item.click();
      const confirm = button(page.getByRole('dialog'), /^(添加|确定|确认添加)$/);
      await confirm.waitFor();
      return confirm;
    };
    await choose(modal);
    await button(page.getByRole('dialog'), '取消').click();
    await modal.waitFor({ state: 'hidden' });
    assert.deepEqual(requestCount(), before);
    assert.deepEqual(await read(), initial);
    const confirm = await choose(await open());
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url().endsWith('/agent.org.add')),
      confirm.click(),
    ]);
    assert.equal(response.status(), 200);
    const { ok, result } = await response.json();
    assert.equal(response.request().postDataJSON().org, org.spaceId);
    assert.ok(ok && result.changed && result.listed);
    assert.equal(result.agentId, candidate.agentId);
    assert.equal(result.spaceId, org.spaceId);
    const updated = await read();
    assert.ok(listedExactly(updated, candidate.agentId, org.spaceId, true));
    assert.ok(sameOtherListings(initial, updated, org.spaceId));
    const expected = before.slice();
    expected[0]++;
    assert.deepEqual(requestCount(), expected);
    assert.deepEqual((await list()).map(row => row.agentId).sort(), previous.map(row => row.agentId).sort());
  });
}

await verifyProvider('F19.04', fileURLToPath(import.meta.url), async (viewer, fixture, { check, block }, browser) => {
  console.log('provider-check directory');
  await agents(async session => {
    const { page, ipc, fixture, methods } = session;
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
    await management(session, orgs[0], check);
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
      await management(session, orgs[0], check, agent);
      await check('outcome', async () => assert.deepEqual(await read(), original));
    } else {
      block('action', 'Could not prepare a separate unlisted Agent');
    }
  });
  await agents(session => management(session, session.fixture, check, null, true), {
    seed: ipc => ipc('org.create', { name: '测试新组', spaceId: randomUUID() }),
  });

  const [actor] = fixture.people;
  const readOnly = async (session, ungranted) => {
    const { page, ipc } = session;
    const effective = async () => (await ipc('service.grants', { org: fixture.org })).received
      .filter(item => item.effective).map(item => item.grantId).sort();
    const before = await effective();
    assert.deepEqual(before, ungranted ? [] : [fixture.grant]);
    const original = async () => {
      const { orgs } = await ipc('org.list');
      const { targets } = await ipc('targets', { kind: 'agent' });
      assert.ok(currentProvider(actor, fixture.org, orgs, targets));
      return orgs.find(entry => entry.current);
    };
    const selected = await original();
    await openContacts(page);
    const heading = page.locator('[data-contacts-group="members"] h2');
    assert.ok(selected.name?.trim());
    await heading.filter({ hasText: selected.name }).waitFor();
    const row = page.locator('[data-contacts-group="agents"] .contacts__row').filter({ hasText: 'project-helper' });
    await row.waitFor();
    assert.equal(await row.count(), 1);
    assert.match(await row.innerText(), /运行中|已停用|未运行|状态未确认/);
    await row.getByRole('button').first().click();
    const dialog = page.getByRole('dialog', { name: 'project-helper', exact: true });
    const text = await dialog.innerText();
    assert.ok(text.includes(actor.owner.replace(/^user:/, '')));
    assert.doesNotMatch(text, /编辑资料|移出清单|放回清单|授予调用/);
    assert.deepEqual(await effective(), before);
    assert.equal((await original()).spaceId, selected.spaceId);
    await checkAccess(session, fixture.rosterMappings);
    console.log('F19.04 after contact view', { ungranted, authorizedEcho: true, unauthorizedClosed: true });
    assert.ok(!session.methods.some(method => ['agent.org.add', 'agent.org.remove', 'service.grant'].includes(method)));
  };
  console.log('provider-check recipient');
  await check('recovery', () => readOnly(viewer, false));
  console.log('provider-check observer');
  const observer = fixture.others[1];
  await inBrowser({ root: observer, browser, socket: join(observer, 'state', 'daemon.sock'),
    visit: session => check('recovery', () => readOnly(session, true)),
  });
  console.log('provider-check retention');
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
