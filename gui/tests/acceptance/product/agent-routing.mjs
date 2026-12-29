/** F19.02. The assigned target and default route must agree before any platform operation. */
import assert from 'node:assert/strict';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { agents, editor, tab } from './agent-setup.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { loopback, channel } from './channel-fixture.mjs';
import { bar, button, product } from './journey.mjs';

await product('F19.02', async ({ check, block }) => {
  await loopback(async (binding, emit) => agents(async ({ page, ipc, fixture, count, root }) => {
    const { agent, second } = fixture;
    const target = async () => (await ipc('adapter.list')).adapters.find(item => item.name === channel);
    const has = async item => (await ipc('agent.cell.get', { name: item.uri })).cell.members
      .some(member => member.ref === channel && member.role === 'adapter');
    await check('action', async () => {
      const region = await editor(page);
      await tab(region, '平台接入').click();
      assert.ok((await region.innerText()).includes(channel));
      assert.match(await region.innerText(), /消息流向/);
      assert.match(await region.innerText(), /默认路由/);
      assert.equal((await target()).agent, agent.uri);
      assert.ok(await has(agent));
      assert.ok(!await has(second));
      await button(region, '返回对话').click();
    });
    const row = page.locator('.platform-row').filter({ hasText: channel });
    const deliveries = label => {
      const db = new DatabaseSync(join(root, 'state', 'inbox.sqlite3'), { readOnly: true });
      try {
        return db.prepare('SELECT recipient FROM inbox WHERE instr(CAST(payload AS TEXT), ?) > 0')
          .all('route-' + label).map(row => row.recipient);
      } finally {
        db.close();
      }
    };
    const cycle = async label => {
      assert.equal(deliveries(label).length, 0);
      await button(row, '启动').click();
      await waitFor(async () => (await target()).online, 'isolated platform connected', 25000);
      assert.equal((await target()).agent, agent.uri);
      assert.equal((await emit(label)).ack, 200);
      await delay(1250);
      const delivered = deliveries(label);
      console.log('controlled event', label, 'stored', delivered.length, 'correct',
        delivered.filter(id => id === agent.uri).length, 'other', delivered.filter(id => id === second.uri).length);
      await button(row, '停止').click();
      await waitFor(async () => !(await target()).processRunning, 'binding retained offline', 20000);
      await waitFor(async () => (await emit('stopped')).closed, 'no remaining event socket', 7000);
      assert.deepEqual(deliveries(label), [agent.uri]);
    };
    const first = await check('outcome', async () => {
      await button(bar(page), /^设备(?:：|$)/).click();
      await page.getByRole('list', { name: '设备列表' }).getByRole('button', { name: / 的设置$/ }).first().click();
      await page.getByText('平台接入', { exact: true }).first().click();
      await row.locator('.platform-row__trigger').click();
      await button(row, '启动').waitFor();
      assert.ok((await row.innerText()).includes(agent.uri));
      assert.ok(!(await row.innerText()).includes(second.uri));
      assert.equal((await target()).processRunning, false);
      await cycle('first');
    });
    if (!first) return block('recovery', 'first connection cycle unfinished');
    await check('recovery', async () => {
      await button(page, '刷新').first().click();
      const retained = await target();
      assert.equal(retained.agent, agent.uri);
      assert.equal(retained.online, false);
      assert.equal(count('message.send'), 0);
      assert.ok(await has(agent) && !await has(second));
      await cycle('second');
      assert.equal((await target()).agent, agent.uri);
      assert.ok(await has(agent) && !await has(second));
      assert.deepEqual(deliveries('first'), [agent.uri]);
    });
  }, binding));
});
