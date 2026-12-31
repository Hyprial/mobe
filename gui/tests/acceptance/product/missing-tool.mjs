import assert from 'node:assert/strict';
import { button } from './support/chat.mjs';
import { run, Unavailable } from './support/runtime.mjs';
import { device, endpoint, fixture } from './account-tools.mjs';

await run({
  'F16.07': ({ step }) => fixture('missing', async ({ views: [{ page, calls }] }) => {
    await device(page);
    await button(page, '第三方依赖').click();
    const dialog = page.getByRole('dialog', { name: '第三方依赖' });
    const gateway = dialog.locator('.device-tools__row').filter({ hasText: 'Magpie' }).first();
    const start = button(gateway, '自动安装');
    const confirm = button(gateway, '确认下载安装');
    const writes = () => calls.filter(c => c.method === 'user.provider.tools.install');
    await gateway.waitFor();
    if (!await start.isVisible()) throw new Unavailable();
    await page.route(endpoint('tools.install'), route => route.abort('internetdisconnected'));
    await step('action', async () => {
      await button(gateway, '查看安装指引').click();
      await gateway.getByRole('link', { name: /官方安装指引/ }).waitFor();
      await start.click();
      await confirm.waitFor();
    });
    await step('cancel', async () => {
      await button(gateway, '返回').click();
      assert.equal(writes().length, 0);
      assert.ok(await start.isVisible());
    });
    await step('outcome', async () => {
      await start.click();
      await confirm.click();
      await gateway.getByRole('alert').waitFor();
      assert.equal(writes().length, 1);
      assert.deepEqual(writes()[0].params, { tool: 'magpie', approve: true });
    });
    await step('recovery', async () => {
      const since = calls.length;
      await button(dialog, '我已安装，重新检查').click();
      await start.waitFor();
      assert.ok(calls.slice(since).some(c => c.method === 'user.provider.tools.inspect' &&
        c.params.tool === 'magpie' && c.answer?.result.state === 'missing'));
      assert.equal(writes().length, 1);
    });
  }),
});
