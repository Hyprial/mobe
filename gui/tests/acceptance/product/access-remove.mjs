import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { waitFor } from '../support/home.mjs';
import { button } from './support/chat.mjs';
import { run } from './support/runtime.mjs';
import { accounts, add, addedKey, endpoint, fixture, keys, providerRow, refreshedKeys, verifyLogout, verifyRemoved } from './account-tools.mjs';

await run({
  'F16.06': ({ step }) => fixture('access', async ({ views: [{ page, calls }], info, control }) => {
    const current = () => keys(control, info.provider);
    const baseline = await current();
    assert.equal(baseline.length, 1);
    await accounts(page);
    const form = await add(page, 'api-key', info.provider);
    await form.locator('input[type=password]').fill('test-' + randomUUID());
    await button(form, '保存 Key').click();
    await form.waitFor({ state: 'hidden' });
    const before = await current();
    const target = addedKey(baseline, before);
    const directory = (since = 0) => refreshedKeys(calls, since, info.provider);
    await waitFor(() => directory()?.includes(target), 'new key in account directory');
    const detail = page.getByRole('dialog').filter({ has: page.getByText(info.provider, { exact: true }) });
    const rows = detail.locator('.model-credential')
      .filter({ has: page.getByRole('switch', { name: / Key / }) });
    const confirm = page.getByRole('dialog', { name: '删除 Key' });
    const request = async () => {
      await rows.nth(1).waitFor();
      assert.equal(await rows.count(), 2);
      const ids = directory();
      assert.deepEqual([...ids].sort(), before);
      await rows.nth(ids.indexOf(target)).locator('.model-credential__menu-wrap button').first().click();
      await page.getByRole('menuitem', { name: '删除 Key' }).click();
      await confirm.waitFor();
    };
    const writes = () => calls.filter(c => c.method === 'user.provider.logout');
    await step('cancel', async () => {
      await request();
      await button(confirm, '取消').click();
      assert.equal(writes().length, 0);
      assert.deepEqual(await current(), before);
    });
    await step('action', async () => {
      await request();
      let result;
      await page.route(endpoint('logout'), async route => {
        const params = route.request().postDataJSON();
        if (params.provider !== info.provider || params.keyId !== target || params.accountId !== undefined) {
          result = { ok: false };
          return route.abort();
        }
        result = await (await route.fetch({ maxRetries: 0 })).json();
        await route.abort();
      }, { times: 1 });
      await button(confirm, '删除 Key').click();
      await waitFor(() => result, 'original deletion');
      assert.equal(writes().length, 1);
      verifyLogout(writes()[0].params, info.provider, target);
      assert.equal(result.ok, true);
      assert.equal(result.result.state, 'removed');
    });
    await step('outcome', async () => {
      await confirm.waitFor({ state: 'hidden' });
      await detail.waitFor();
      await detail.press('Escape');
      await detail.waitFor({ state: 'hidden' });
      const refresh = button(page.getByRole('alert'), '刷新列表');
      await refresh.waitFor();
      const since = calls.length;
      await refresh.click();
      await waitFor(() => directory(since), 'fresh directory after lost logout receipt');
      verifyRemoved(before, [...directory(since)].sort(), target);
      await refresh.waitFor({ state: 'hidden' });
      await providerRow(page, info.provider).click();
      await rows.first().waitFor();
      assert.equal(await rows.count(), 1);
      verifyRemoved(before, await current(), target);
      assert.equal(writes().length, 1);
    });
    await step('recovery', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await accounts(page);
      await providerRow(page, info.provider).click();
      await rows.first().waitFor();
      assert.equal(await rows.count(), 1);
      verifyRemoved(before, await current(), target);
      assert.deepEqual(await current(), baseline);
      assert.equal(writes().length, 1);
    });
  }),
});
