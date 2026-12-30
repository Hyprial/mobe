import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { waitFor } from '../support/home.mjs';
import { button } from './support/chat.mjs';
import { run } from './support/runtime.mjs';
import { accounts, add, fixture, keys, redacted } from './account-tools.mjs';

await run({
  'F16.03': ({ step }) => fixture('access', async ({ views: [{ page }], info, control }) => {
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
    await step('outcome', async () => {
      await field.fill(secret);
      await save.click();
      await waitFor(() => responses.length === 1, 'import result');
      assert.equal(responses[0]?.ok, true);
      await dialog.waitFor({ state: 'hidden' });
      assert.equal((await keys(control, info.provider)).length, previous.length + 1);
    });
    await step('redaction', async () => redacted(secret, responses, await page.locator('body').innerText(), await control('access')));
    await step('recovery', async () => {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await accounts(page);
      redacted(secret, await page.locator('body').innerText());
      assert.equal((await keys(control, info.provider)).length, previous.length + 1);
      assert.equal(responses.length, 1);
    });
  }),
});
