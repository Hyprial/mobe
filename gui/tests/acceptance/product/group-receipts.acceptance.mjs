import assert from 'node:assert/strict';
import test from 'node:test';
import { launchBrowser } from '../support/browser.mjs';
import { pausedControls, runReceipts } from './group-receipts.mjs';

test('check paused controls while membership results are unknown', async t => {
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ serviceWorkers: 'block' });
    await t.test('hidden write controls and read retry are distinct from a live write retry', async () => {
      const area = page.locator('section');
      await page.setContent('<section><button hidden>＋ 添加成员</button><button disabled>移除 甲</button></section>');
      await pausedControls(area);
      await page.setContent('<section><div class="ui-state">成员读取失败<button>重试</button></div></section>');
      await pausedControls(area);
      await page.setContent('<section><button>重试</button></section>');
      await assert.rejects(pausedControls(area), { code: 'ERR_ASSERTION' });
      await page.setContent('<section><button>＋ 添加成员</button></section>');
      await assert.rejects(pausedControls(area), { code: 'ERR_ASSERTION' });
    });
  } finally {
    await browser.close();
  }
});

test('one confirmed add waits for both same-key receipts before checking the roster', async () => {
  const facts = {};
  const phases = [];
  const request = {
    url: () => 'https://fixture.invalid/daemon/request/conversations.members.add',
    postDataJSON: () => ({ conversationId: 'one', member: 'org/org/user:member', idempotencyKey: 'same' }),
  };
  const response = {
    url: request.url, request: () => request, dispose() {},
    json: async () => ({ ok: true, result: {
      conversationId: 'one', entryId: 'added',
      members: ['user:owner', 'user:member', 'agent'].map(memberId => ({ memberId })),
    } }),
  };
  let deliver;
  let send;
  const page = {
    url: request.url,
    on(name, callback) { if (name === 'response') deliver = callback; },
    route(_, callback) { send = callback; },
  };
  const route = {
    request: () => request, fetch: async () => response, abort() {},
    continue() { queueMicrotask(() => deliver(response)); },
  };
  await runReceipts({
    cases: { G10: { receipt: 'repeat', joined: true, agent: 'agent' } },
    a: page, b: {}, group: 'one', org: 'org', names: ['owner', 'member'], facts,
    async verify(code, phase, check) { await check(); phases.push([code, phase]); },
    openGroup() {}, selection() {}, confirm() {}, closePanel() {}, chat() {}, members() {},
    button(_, name) { return { click: () => name === '确认添加' ? send(route) : undefined }; },
  });
  assert.equal(facts.receipt.error, undefined);
  assert.deepEqual(phases, ['action', 'recovery', 'outcome'].map(part => ['G10', part]));
  assert.equal(facts.receipt.attempts, 1);
  assert.deepEqual(facts.receipt.receipts, Array(2).fill({ key: 'same', entryId: 'added' }));
});
