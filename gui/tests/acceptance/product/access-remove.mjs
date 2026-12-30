import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { waitFor } from '../support/home.mjs';
import { button } from './support/chat.mjs';
import { run } from './support/runtime.mjs';
import { accounts, add, addedKey, endpoint, fixture, keys, providerRow, verifyLogout, verifyRemoved } from './account-tools.mjs';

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
    const directory = () => calls.findLast(c => c.method === 'user.provider.list' && c.answer?.ok)
      ?.answer.result.providers.find(entry => entry.provider === info.provider);
    await waitFor(() => directory()?.keys.some(key => key.keyId === target), 'new key in account directory');
    await providerRow(page, info.provider).click();
    const rows = page.getByRole('dialog').locator('.model-credential')
      .filter({ has: page.getByRole('switch', { name: / Key / }) });
    const confirm = page.getByRole('dialog', { name: '删除 Key' });
    const request = async () => {
      const ids = directory().keys.map(key => key.keyId);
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
    await step('outcome', async () => verifyRemoved(before, await current(), target));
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
