/** F04.01 checks a desktop's existing binding, not a live phone connection. */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { cleanEnvironment, OWNER, pairedUserId, prepareRoot, PYTHON, REPO_ROOT, run } from '../../support/home.mjs';
import { settings } from '../desktop.mjs';
import { bar, button, desktop, from, product } from '../journey.mjs';
import { conversation, field, item, readyGroups, select, submit } from '../publication.mjs';

const phone = '测试手机-' + randomUUID().slice(0, 8);
const draft = '取消退出后继续原群草稿 ' + randomUUID();

async function prepare(root) {
  await prepareRoot(root);
  await run(PYTHON, ['-m', 'tests.support.gui_home.paired_phone', root, OWNER, pairedUserId(OWNER), phone], {
    cwd: REPO_ROOT, env: cleanEnvironment(root), timeout: 30000,
  });
}

async function snapshot(ipc) {
  const account = await ipc('onboarding.status');
  assert.equal(account.authenticated, true);
  assert.equal(account.deviceReady, true);
  assert.ok(!account.loginExpired);
  assert.equal(account.owner, OWNER);
  assert.equal(account.initialized, true);
  assert.ok(!account.operations.some(operation => operation.kind === 'logout'));
  const daemon = await ipc('ping');
  assert.ok(daemon.epoch && ['serving', 'reconciled'].includes(daemon.phase));
  const status = await ipc('mobile.pair.status');
  assert.equal(status.pending, null);
  assert.equal(status.bindings.length, 1);
  const [binding] = status.bindings;
  assert.ok(binding.bindingId && binding.status === 'ACTIVE' && binding.revokedAtMs === null);
  assert.equal(binding.installationName, phone);
  return { epoch: daemon.epoch, bindingId: binding.bindingId, generation: status.generation };
}

async function checkPhone(page) {
  await button(bar(page), /^设备(?:：|$)/).click();
  await button(page, '连接手机').click();
  const dialog = page.getByRole('dialog', { name: '连接手机', exact: true });
  const paired = dialog.getByRole('region', { name: '已配对的手机' });
  await paired.getByText(phone, { exact: true }).waitFor();
  assert.equal(await paired.getByRole('listitem').count(), 1);
  await button(dialog, '完成').click();
  await dialog.waitFor({ state: 'hidden' });
}

async function cancelLogout(page) {
  await settings(page);
  await button(page, '账号与登录').click();
  await page.getByText(OWNER + '（本机账号）', { exact: true }).waitFor();
  await button(page, '退出本机登录').click();
  const dialog = page.getByRole('dialog', { name: '退出本机登录', exact: true });
  await dialog.getByText(/daemon 继续运行.*Agent 不受影响/).waitFor();
  assert.ok(await button(dialog, '退出登录').isEnabled());
  await button(dialog, '取消').click();
  await dialog.waitFor({ state: 'hidden' });
}

await product('F04.01', async ({ check }) => {
  await desktop({ prepare, seed: readyGroups }, async ({ page, ipc, fixture, count }) => {
    const { groups: [group], originals } = fixture;
    const before = await snapshot(ipc);
    const unchanged = async () => {
      for (const method of ['auth.logout', 'mobile.pair.revoke', 'mobile.pair.create', 'mobile.pair.confirm']) {
        assert.equal(count(method), 0);
      }
      assert.deepEqual(await snapshot(ipc), before);
    };
    if (!await check('action', async () => {
      await checkPhone(page);
      await select(page, group);
      await item(page, originals[1].messageId).waitFor();
      await field(page).fill(draft);
      await cancelLogout(page);
      await unchanged();
      assert.equal(count('conversations.post'), 0);
    })) return;
    await check('outcome', async () => {
      await select(page, group);
      await item(page, originals[1].messageId).waitFor();
      assert.equal(await field(page).inputValue(), draft);
      const [response] = await Promise.all([
        page.waitForResponse(r => new URL(r.url()).pathname === '/daemon/request/conversations.post'),
        submit(page).click(),
      ]);
      assert.equal(response.status(), 200);
      const { result } = await response.json();
      assert.ok(result?.ok && result.messageId);
      assert.equal(result.conversationId, group);
      await item(page, result.messageId).getByText(draft, { exact: true }).first().waitFor();
      const written = (await conversation(ipc, group)).filter(row => row.message === draft);
      assert.equal(written.length, 1);
      assert.equal(written[0].kind, 'message');
      assert.equal(written[0].from, from);
      assert.equal(written[0].messageId, result.messageId);
      assert.equal(count('conversations.post'), 1);
      await unchanged();
    });
    await check('recovery', async () => {
      await checkPhone(page);
      await cancelLogout(page);
      await unchanged();
    });
  });
});
