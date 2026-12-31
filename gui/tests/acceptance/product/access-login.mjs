import assert from 'node:assert/strict';
import { button } from './support/chat.mjs';
import { run } from './support/runtime.mjs';
import { accounts, add, endpoint, fixture } from './account-tools.mjs';

await run({
  'F16.02': ({ step }) => fixture('access', async ({ views: [{ page }], control }) => {
    const before = await control('access');
    const requests = [];
    await page.route(endpoint('login'), async route => {
      const { provider, kind } = route.request().postDataJSON();
      requests.push([provider, kind]);
      await route.abort('timedout');
    });
    await accounts(page);
    const login = () => add(page, 'subscription', 'codex');
    await step('cancel', async () => {
      await button(await login(), '取消').click();
      assert.equal(requests.length, 0);
    });
    const timeout = async () => {
      const dialog = await login();
      const failed = page.waitForEvent('requestfailed', req => req.url().endsWith('user.provider.login'));
      await button(dialog, '开始登录').click();
      await failed;
      await page.getByRole('alert').first().waitFor();
    };
    await step('action', timeout);
    await step('outcome', async () => {
      assert.deepEqual(requests, [['codex', 'subscription']]);
      assert.equal(await page.getByRole('link', { name: '打开登录网址' }).count(), 0);
      assert.deepEqual(await control('access'), before);
    });
    await step('recovery', async () => {
      const again = button(page, '重新开始');
      const failed = page.waitForEvent('requestfailed', req => req.url().endsWith('user.provider.login'));
      await again.click();
      await failed;
      await again.waitFor();
      assert.equal(await page.getByTestId('login-user-code').count(), 0);
      assert.deepEqual(requests, [['codex', 'subscription'], ['codex', 'subscription']]);
      assert.deepEqual(await control('access'), before);
    });
  }),
});
