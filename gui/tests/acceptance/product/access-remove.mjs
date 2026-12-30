import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { waitFor } from '../support/home.mjs';
import { button } from './support/chat.mjs';
import { run } from './support/runtime.mjs';
import { accounts, add, endpoint, fixture, keys, providerRow, verifyRemoved } from './account-tools.mjs';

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
    assert.equal(before.length, 2);
    await providerRow(page, info.provider).click();
    const rows = page.locator('.model-credential');
    const confirm = page.getByRole('dialog', { name: '删除 Key' });
    const request = async () => {
      await rows.nth(1).locator('.model-credential__menu-wrap button').first().click();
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
    let target;
    await step('action', async () => {
      await request();
      let result;
      await page.route(endpoint('logout'), async route => {
        const params = route.request().postDataJSON();
        target = params.keyId;
        result = await (await route.fetch({ maxRetries: 0 })).json();
        await route.abort();
      }, { times: 1 });
      await button(confirm, '删除 Key').click();
      await waitFor(() => result, 'original deletion');
      assert.equal(result.result.state, 'removed');
      assert.equal(writes()[0].params.provider, info.provider);
    });
    await step('outcome', async () => verifyRemoved(before, await current(), target));
    await step('recovery', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await accounts(page);
      await providerRow(page, info.provider).click();
      await rows.first().waitFor();
      assert.equal(await rows.count(), 1);
      verifyRemoved(before, await current(), target);
      assert.equal(writes().length, 1);
    });
  }),
});
