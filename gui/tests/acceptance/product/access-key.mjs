import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { waitFor } from '../support/home.mjs';
import { button } from './support/chat.mjs';
import { run, Unavailable } from './support/runtime.mjs';
import { accounts, add, addedKey, fixture, keys, redacted } from './account-tools.mjs';

await run({
  'F16.03': ({ step, probe }) => fixture('access', async ({ views: [{ page }], info, control }) => {
    await accounts(page);
    const previous = await keys(control, info.provider);
    const secret = 'test-' + randomUUID();
    const dialog = await add(page, 'api-key', info.provider);
    const field = dialog.locator('input[type=password]');
    const save = button(dialog, '保存 Key');
    const responses = [];
    page.on('response', async response => {
      if (response.url().endsWith('user.provider.login')) responses.push(await response.json().catch(() => null));
    });
    await step('action', async () => {
      await field.fill('  ');
      if (await save.isEnabled()) await save.click();
      await dialog.waitFor();
      assert.equal(responses.length, 0);
      assert.deepEqual(await keys(control, info.provider), previous);
    });
    const savedId = await step('outcome', async () => {
      await field.fill(secret);
      await save.click();
      await waitFor(() => responses.length === 1, 'import result');
      assert.equal(responses[0]?.ok, true);
      await dialog.waitFor({ state: 'hidden' });
      return addedKey(previous, await keys(control, info.provider));
    });
    await probe('usable', async () => {
      const row = (await control('access')).find(entry => entry.provider === info.provider);
      assert.equal(row.keys.find(key => key.keyId === savedId)?.enabled, true);
      throw new Unavailable('No upstream verification for the specific synthetic key');
    });
    await step('redaction', async () => redacted(secret, responses, await page.locator('body').innerText(), await control('access')));
    await step('recovery', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await accounts(page);
      redacted(secret, await page.locator('body').innerText());
      assert.equal(addedKey(previous, await keys(control, info.provider)), savedId);
      assert.equal(responses.length, 1);
    });
  }),
});
