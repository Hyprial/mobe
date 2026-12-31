/** Drive the installed desktop and the SDK against private, loopback-only platform sessions. */
import assert from 'node:assert/strict';
import { agents } from './agent-setup.mjs';
import { loopback } from './channel-fixture.mjs';
import { bar, button } from './journey.mjs';
import { matchesAuthorization, matchesSetup, stoppedOnly, readPermissions } from './platform-proof.mjs';

async function openPlatform(page) {
  await button(bar(page), /^设备(?:：|$)/).click();
  await page.getByRole('list', { name: '设备列表' }).getByRole('button', { name: / 的设置$/ }).first().click();
  await page.getByText('平台接入', { exact: true }).first().click();
}

async function exercise(session, emit, app, existing, check) {
  const { page, ipc, count } = session;
  const name = existing ? 'existing-app' : 'created-app';
  const rows = async () => (await ipc('adapter.list')).adapters;
  const modal = page.getByRole('dialog', { name: '添加平台接入' });
  const submit = async (label, adopt = false) => {
    await button(page, '添加平台接入').click();
    await modal.waitFor();
    await modal.locator('#platform-add-name').fill(label);
    if (adopt) {
      await modal.getByRole('radio', { name: '使用已有应用' }).check();
      await modal.getByLabel('App ID', { exact: true }).fill(app.id);
      await modal.getByLabel('App Secret', { exact: true }).fill(app.sample);
    }
    await button(modal, '开始添加').click();
  };
  const external = [];
  const idle = async () => {
    const state = await emit('stopped');
    assert.equal(state.closed, true);
    assert.equal(state.endpoints, 0);
    assert.equal(external.length, 0);
    assert.equal(state.sent, 0);
    assert.equal(count('adapter.start'), 0);
    assert.equal(count('message.send'), 0);
    assert.ok(!await page.locator('body').evaluate((body, marker) => body.innerHTML.includes(marker), app.sample));
    return state;
  };
  const receipt = label => ipc('adapter.onboard.operation', { name: label });
  const row = page.locator('.platform-row').filter({ hasText: name });
  const status = () => ipc('adapter.authorization.status', { name });
  await page.context().route('https://**/*', route => {
    external.push(route.request().method());
    return route.abort('blockedbyclient');
  });
  await openPlatform(page);
  assert.equal((await rows()).length, 0);

  if (!existing) {
    const guarded = await check('recovery', async () => {
      await emit('pending');
      await submit('cancel-app');
      await modal.getByRole('link', { name: '打开平台授权页面' }).waitFor({ timeout: 16000 });
      await button(modal, '取消添加').click();
      await modal.locator('.platforms-operation__title').filter({ hasText: /^已取消$/ }).waitFor();
      assert.ok(matchesSetup(await receipt('cancel-app'), 'cancel-app', 'cancelled'));
      await button(modal, '取消').click();
      assert.equal((await rows()).length, 0);
      assert.equal((await idle()).started, 1);
      await emit('deny');
      await submit('refused-app');
      await modal.locator('.platforms-operation__title').filter({ hasText: /^已拒绝$/ }).waitFor({ timeout: 16000 });
      assert.ok(matchesSetup(await receipt('refused-app'), 'refused-app', 'denied'));
      assert.doesNotMatch(await modal.innerText(), /已授权|已成功/);
      await button(modal, '取消').click();
      assert.equal((await rows()).length, 0);
      const rejected = await idle();
      assert.equal(rejected.refused, 1);
      assert.equal(rejected.accepted, 0);
      assert.equal(rejected.granted, false);
      console.log('platform onboarding cancelled and refused without configuration or delivery');
    });
    if (!guarded) return;
  }

  await check('outcome', async () => {
    await emit(existing ? 'deny' : 'accept');
    await submit(name, existing);
    await modal.waitFor({ state: 'hidden', timeout: 20000 });
    const current = await rows();
    assert.equal(current.length, 1);
    assert.ok(stoppedOnly(current, name, await idle()));
    assert.equal(count('adapter.register'), existing ? 1 : 0);
    assert.equal(count('adapter.onboard.begin'), existing ? 0 : 3);
    if (!existing) assert.ok(matchesSetup(await receipt(name), name, 'succeeded', app.id));
    await row.locator('.platform-row__trigger').click();
    await button(row, '启动').waitFor();
    await row.getByText(app.id, { exact: true }).waitFor();
    assert.match(await row.innerText(), /离线/);
    assert.match(await row.innerText(), /未绑定/);
    if (existing) {
      const previous = await status();
      assert.equal(previous.appId, app.id);
      assert.equal(previous.state, 'unauthorized');
      await button(row, '授权').click();
      await row.locator('.platforms-operation__title').filter({ hasText: /^已拒绝$/ }).waitFor({ timeout: 16000 });
      const refusal = await ipc('adapter.authorization.operation', { name });
      assert.ok(matchesAuthorization(refusal, name, app.id, 'denied'));
      assert.equal((await status()).state, 'unauthorized');
      assert.equal((await idle()).refused, 1);
      assert.equal(await row.getByText('已授权', { exact: true }).count(), 0);
      await emit('accept');
      await button(row, '授权').click();
      await button(row, '重新授权').waitFor({ timeout: 20000 });
      const approval = await ipc('adapter.authorization.operation', { name });
      assert.ok(matchesAuthorization(approval, name, app.id, 'succeeded'));
      assert.notEqual(approval.operationId, refusal.operationId);
      assert.equal(count('adapter.authorization.begin'), 2);
    }
    await row.getByText('已授权', { exact: true }).waitFor();
    const before = await idle();
    assert.equal(before.accepted, 1);
    const verified = await status();
    assert.equal(verified.adapter, name);
    assert.equal(verified.appId, app.id);
    assert.equal(verified.state, 'authorized');
    const result = await idle();
    assert.equal(result.started, existing ? 2 : 3);
    assert.equal(result.refused, 1);
    assert.equal(result.accepted, 1);
    assert.equal((await rows()).length, 1);
    assert.equal(result.granted, true);
    assert.ok(readPermissions(verified, name, app.id, before.scopeReads, result));
    console.log('approved scopes read back', existing ? 'existing' : 'created',
      result.tenantScopes.length, result.scopeReads > before.scopeReads);
    assert.ok(stoppedOnly(await rows(), name, result));
    console.log('platform status confirmed, not started, no delivery', existing ? 'existing' : 'created');
  });
}

export async function platformApproval(check) {
  for (const existing of [false, true]) {
    await loopback((config, emit, app) => agents(
      session => exercise(session, emit, app, existing, check), config,
    ), { onboarding: true });
  }
}
