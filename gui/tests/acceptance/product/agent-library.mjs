/** F18.02. Inspect existing model and platform summaries, secret exposure and an empty/unavailable library. */
import assert from 'node:assert/strict';
import { delay } from '../support/home.mjs';
import { button, product } from './journey.mjs';
import { agents, edit, panel, tab } from './agent-setup.mjs';
import { binding, channel, sentinel } from './channel-fixture.mjs';

await product('F18.02', async ({ check, block }) => {
  await agents(async ({ page, count, fixture }) => {
    const info = await panel(page);
    await check('action', async () => {
      await info.getByText('平台接入', { exact: true }).waitFor();
      assert.ok((await info.innerText()).includes(channel));
      assert.match(await info.innerText(), /网关账号|凭据/);
    });
    await check('recovery', async () => {
      await tab(info, '资料库').click();
      await page.getByText(/资料库暂不可用|还没有资料|资料读取失败/).first().waitFor();
      await delay(180);
      assert.ok(!await page.getByText(/资料库已同步/).count());
    });
    await check('outcome', async () => {
      await tab(info, '设置').click();
      await button(info, '编辑资料').click();
      const region = edit(page);
      await tab(region, '运行').click();
      assert.match(await region.innerText(), /网关账号/);
      if (fixture.agent.model) assert.ok((await region.innerText()).includes(fixture.agent.model));
      else {
        assert.match(await region.innerText(), /未选模型/);
        block('outcome', 'No real model account in this controlled Agent profile');
      }
      await tab(region, '平台接入').click();
      assert.ok((await region.innerText()).includes(channel));
      assert.ok(!await page.locator('body').evaluate((body, value) =>
        body.innerHTML.includes(value) || Array.from(body.querySelectorAll('input')).some(el => el.value.includes(value)),
      sentinel));
      assert.equal(count('adapter.start'), 0);
    });
  }, binding);
});
