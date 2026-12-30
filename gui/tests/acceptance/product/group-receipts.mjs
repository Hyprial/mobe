import { secondWindow } from './group-old-window.mjs';
import assert from 'node:assert/strict';
import { clickAndRead } from './group-confirm-read.mjs';
import { setTimeout as delay } from 'node:timers/promises';

const interrupted = new Set(['lost', 'undelivered', 'rejoined', 'lost-rejoined']);
const committed = new Set(['lost', 'lost-rejoined']);
const mutation = /\/daemon\/request\/conversations\.members\.(add|remove)$/;

async function until(test, failure) {
  const end = Date.now() + 20_000;
  while (!test() && Date.now() < end) await delay(50);
  assert.ok(test(), failure);
}

function observe(ctx, code, config) {
  const { group, org, names, facts } = ctx;
  const kind = code === 'G10' ? 'add' : 'remove';
  const target = 'user:' + names[1];
  const owner = 'user:' + names[0];
  const expected = joined => [owner, config.agent, ...(joined ? [target] : [])].sort();
  const reads = [];
  const attempts = [];
  const receipts = [];
  facts.receipt = { scenario: config.receipt, receipts, reads, attempts: 0 };
  let fault;
  let held;

  async function record(response, request) {
    const body = await response.json();
    assert.equal(body.ok, true);
    const { conversationId, members, entryId } = body.result;
    assert.equal(conversationId, group);
    assert.deepEqual(members.map(row => row.memberId).sort(), expected(kind === 'add'));
    assert.ok(entryId === null || (typeof entryId === 'string' && entryId.length > 0));
    receipts.push({ key: request.idempotencyKey, entryId });
  }

  async function observePage(page) {
    const origin = new URL(page.url()).origin;
    page.on('response', response => {
      if (config.receipt !== 'late' && mutation.test(response.url())) {
        record(response, response.request().postDataJSON()).catch(error => { fault = error; });
      }
    });
    await page.route(mutation, async route => {
      try {
        facts.receipt.attempts++;
        const request = route.request();
        assert.equal(new URL(request.url()).origin, origin);
        assert.equal(mutation.exec(request.url())[1], kind);
        const body = request.postDataJSON();
        assert.equal(body.conversationId, group);
        assert.equal(typeof body.idempotencyKey, 'string');
        assert.ok(body.idempotencyKey);
        if (kind === 'add') assert.equal(body.member, 'org/' + encodeURIComponent(org) + '/' + target);
        else assert.equal(body.memberId, target);
        const index = attempts.length;
        attempts.push({ page, body });
        if (config.receipt === 'concurrent') {
          assert.ok(index < 2);
          await until(() => attempts.length === 2 || fault, '两窗口未同时提交');
          if (fault) throw fault;
          assert.notEqual(attempts[0].page, attempts[1].page);
          assert.notEqual(attempts[0].body.idempotencyKey, attempts[1].body.idempotencyKey);
        } else {
          assert.equal(index, 0, '核实期间不应重发或继续后续增删');
          if (config.receipt === 'late') {
            assert.deepEqual(Object.keys(body).sort(), ['conversationId', 'idempotencyKey', 'memberId']);
            held = route;
            facts.receipt.original = body;
            facts.receipt.released = 0;
            return;
          }
          if (config.receipt === 'undelivered' || config.receipt === 'rejoined') {
            await drop(page, route);
            return;
          }
          const response = await route.fetch({ maxRedirects: 0, maxRetries: 0 });
          try {
            await record(response, body);
          } finally {
            await response.dispose();
          }
          if (committed.has(config.receipt)) {
            await drop(page, route);
            return;
          }
          assert.equal(config.receipt, 'repeat');
        }
        await route.continue();
      } catch (error) {
        fault = error;
        await route.abort().catch(() => {});
      }
    });
  }

  async function drop(page, route) {
    await page.context().setOffline(true);
    await route.abort('internetdisconnected');
    facts.receipt.dropped = true;
  }

  function paused() {
    if (fault) throw fault;
    assert.equal(attempts.length, 1);
    assert.equal(facts.receipt.attempts, 1);
    assert.equal(receipts.length, committed.has(config.receipt) ? 1 : 0);
    if (committed.has(config.receipt)) assert.ok(receipts[0].entryId);
  }

  async function verifyRead(page, check) {
    paused();
    const { ok, result } = await clickAndRead(page, check, group);
    assert.equal(ok, true);
    assert.equal(result.conversationId, group);
    assert.equal(result.groupId, group);
    assert.equal(result.self, owner);
    assert.equal(result.canManageMembers, true);
    assert.deepEqual(result.members.map(row => row.memberId).sort(), expected(config.joined));
    const member = result.members.find(row => row.memberId === target);
    if (config.joined) assert.ok(Number.isSafeInteger(member.joinedAtMs) && member.joinedAtMs > 0);
    reads.push(member?.joinedAtMs ?? null);
    paused();
  }

  async function releaseOriginal() {
    paused();
    assert.ok(held);
    const route = held;
    held = null;
    const request = route.request();
    const proof = facts.receipt;
    proof.beforeRelease = proof.attempts;
    proof.cancelled = request.failure()?.errorText === 'net::ERR_ABORTED';
    if (proof.cancelled) {
      await route.abort().catch(() => {});
      return;
    }
    if (request.failure()) {
      await route.abort().catch(() => {});
      throw new Error('原包送达状态未知');
    }
    proof.released++;
    await route.continue();
    const response = await request.response();
    if (!response) throw new Error('未收到原包回执');
    const answer = await response.json();
    if (answer.ok === true) {
      const { ok, conversationId, members, entryId } = answer.result;
      proof.result = { ok, conversationId, members: members.map(({ memberId }) => ({ memberId })), entryId };
    } else if (answer.ok === false && answer.dispatch === 'dispatched') {
      proof.refusal = answer.code;
    }
    if (fault) throw fault;
    assert.equal(proof.attempts, 1);
  }

  async function cancelHeld() {
    if (held) await held.abort().catch(() => {});
    held = null;
  }

  async function finished() {
    if (interrupted.has(config.receipt)) {
      paused();
      assert.equal(reads.length, 3);
      return;
    }
    await until(() => fault || receipts.length >= 2, '未收到两次真实后台回执');
    if (fault) throw fault;
    assert.equal(attempts.length, config.receipt === 'repeat' ? 1 : 2);
    assert.equal(receipts.length, 2);
    if (config.receipt === 'concurrent') {
      assert.equal(new Set(receipts.map(row => row.key)).size, 2);
      assert.equal(receipts.filter(row => row.entryId === null).length, 1);
    } else {
      assert.ok(receipts[0].entryId);
      assert.deepEqual(receipts[1], receipts[0]);
    }
  }

  return {
    observePage, paused, finished, verifyRead, releaseOriginal, cancelHeld,
    async dropped() {
      await until(() => fault || facts.receipt.dropped, '未能中断目标请求或答复');
      paused();
    },
  };
}

async function prepare(ctx, page, adding, config) {
  const { names, title, panel, manage, button, selection, confirm } = ctx;
  if (adding) {
    await selection(page);
    if (config.tail) {
      await panel(page).getByRole('searchbox').fill(config.tail);
      const next = panel(page).getByRole('checkbox', { name: config.tail, exact: true });
      await next.check();
      await panel(page).getByText('已选 2 位', { exact: true }).waitFor();
    }
    const dialog = await confirm(page);
    if (config.tail) await dialog.getByText(config.tail, { exact: true }).waitFor();
    return button(dialog, '确认添加');
  }
  await manage(page);
  await button(panel(page), '移除 ' + names[1]).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByText(title).first().waitFor();
  await dialog.getByText('@' + names[1], { exact: true }).waitFor();
  return button(dialog, '确认移除');
}

export async function pausedControls(area) {
  const changes = await area.getByRole('button', { name: /^(移除 |下一步$|确认添加$|确认移除$|＋ 添加成员$)/ }).all();
  for (const change of changes) assert.ok(await change.isDisabled());
  const retries = area.getByRole('button', { name: '重试', exact: true });
  const reads = area.locator('.ui-state').filter({ hasText: '成员读取失败' }).getByRole('button');
  for (const retry of await retries.all()) {
    if (!await retry.and(reads).count()) assert.ok(await retry.isDisabled());
  }
}

async function interrupt(ctx, network, adding) {
  const { a, panel } = ctx;
  await network.dropped();
  await panel(a).getByText(/结果未知/).first().waitFor();
  await pausedControls(panel(a), adding);
  network.paused();
}

async function rejoin(ctx) {
  const { a, names, group, org, openGroup, members } = ctx;
  const config = ctx.cases.G24;
  const removed = config.receipt === 'lost-rejoined';
  const other = await secondWindow(a, ctx);
  const changes = [];
  other.on('request', req => {
    if (mutation.test(req.url())) changes.push({ method: mutation.exec(req.url())[1], body: req.postDataJSON(), request: req });
  });
  try {
    await openGroup(other, removed ? 2 : 3);
    if (!removed) {
      await (await prepare(ctx, other, false, {})).click();
      await members(other, 2);
    }
    await (await prepare(ctx, other, true, {})).click();
    await members(other, 3);
    assert.deepEqual(changes.map(row => row.method), removed ? ['add'] : ['remove', 'add']);
    if (!removed) {
      assert.equal(changes[0].body.conversationId, group);
      assert.equal(changes[0].body.memberId, 'user:' + names[1]);
    }
    const added = changes.at(-1);
    assert.equal(added.body.conversationId, group);
    assert.equal(added.body.member, 'org/' + encodeURIComponent(org) + '/user:' + names[1]);
    const response = await added.request.response();
    assert.ok(response?.ok());
    const { ok, result } = await response.json();
    assert.equal(ok, true);
    assert.equal(result.conversationId, group);
    assert.ok(result.ok && result.entryId);
    const member = result.members.find(row => row.memberId === 'user:' + names[1]);
    assert.ok(member && Number.isSafeInteger(member.joinedAtMs) && member.joinedAtMs > config.initialJoin);
    ctx.facts.receipt.newJoin = member.joinedAtMs;
    ctx.facts.receipt.otherWrites = changes.length;
    return changes;
  } finally {
    await other.close();
    await a.bringToFront();
  }
}

async function checkUnknown(ctx, network, adding) {
  const { a, panel, button, manage } = ctx;
  const area = panel(a);
  const reload = button(area.locator('.ui-state').filter({ hasText: '成员读取失败' }), '重试');
  if (await reload.isVisible()) await reload.click();
  const check = button(area, '核实结果');
  await button(area, '管理成员').or(area.getByRole('heading', { name: '管理成员' })).or(check).first().waitFor();
  await manage(a);
  if (adding && !await check.isVisible() && await button(area, '＋ 添加成员').isVisible()) {
    await button(area, '＋ 添加成员').click();
  }
  await check.waitFor();
  await pausedControls(area, adding);
  await network.verifyRead(a, check);
  await area.getByText(/结果未知/).first().waitFor();
  await pausedControls(area, adding);
}

async function recover(ctx, network, adding, config) {
  const { a, panel, button, chat, closePanel, openGroup } = ctx;
  if (['rejoined', 'lost-rejoined'].includes(config.receipt)) await rejoin(ctx);
  await checkUnknown(ctx, network, adding);
  await closePanel(a);
  await button(chat(a), '打开对象面板').click();
  await checkUnknown(ctx, network, adding);
  await closePanel(a);
  const another = a.getByRole('navigation', { name: '最近对话' }).locator('[data-conversation-id="' + config.other + '"]');
  await another.getByRole('button').first().click();
  await button(chat(a), '打开对象面板').filter({ hasText: config.otherTitle }).click();
  await button(panel(a), '管理成员').click();
  await panel(a).getByRole('heading', { name: '管理成员' }).waitFor();
  assert.equal(await button(panel(a), '核实结果').count(), 0);
  assert.equal(await panel(a).getByText(/结果未知/).count(), 0);
  await closePanel(a);
  await openGroup(a, config.joined ? 3 : 2);
  await checkUnknown(ctx, network, adding);
  await network.finished();
}

async function readBack(ctx, pages, joined) {
  const { b, group, members, openGroup, chat, button, closePanel } = ctx;
  for (const page of pages) {
    await closePanel(page);
    await button(chat(page), '打开对象面板').click();
    await members(page, joined ? 3 : 2);
  }
  if (joined) {
    await closePanel(b);
    await openGroup(b, 3);
  } else {
    const listed = b.locator('[data-recents="ready"], [data-recents="empty"]')
      .filter({ hasNot: b.locator('.recents__error, [data-conversation-id="' + group + '"]') });
    await listed.waitFor({ timeout: 50_000 });
    if (ctx.cases.G24) assert.equal(await chat(b).locator('[data-message-id]').count(), 0);
  }
}

async function staleRemoval(ctx) {
  const { a, b, verify, openGroup, facts, group, names } = ctx;
  const proof = facts.receipt = { scenario: 'stale', attempts: 0, receipts: [], reads: [] };
  proof.clicked = false;
  await openGroup(b, 3);
  await openGroup(a, 3);
  await a.route(mutation, route => {
    proof.attempts++;
    return route.abort();
  });
  const confirm = await prepare(ctx, a, false, {});
  await confirm.waitFor();
  assert.ok(await confirm.isEnabled());
  const held = [];
  const reads = /\/daemon\/request\/conversations\.get$/;
  const hold = route => {
    if (route.request().postDataJSON().conversationId !== group) return route.continue();
    held.push(route);
  };
  try {
    await a.route(reads, hold);
    try {
      await rejoin(ctx);
    } finally {
      await a.unroute(reads, hold);
    }
    if (!await confirm.isVisible() || !await confirm.isEnabled()) {
      proof.invalidated = true;
      return;
    }
    await verify('G24', 'action', async () => {
      const { ok, result } = await clickAndRead(a, confirm, group, proof);
      assert.ok(ok && result.conversationId === group && result.canManageMembers === true);
      assert.equal(result.self, 'user:' + names[0]);
      const member = result.members.find(row => row.memberId === 'user:' + names[1]);
      assert.equal(member?.joinedAtMs, proof.newJoin);
      assert.equal(proof.attempts, 0);
      proof.reads.push(member.joinedAtMs);
    });
  } finally {
    await Promise.all(held.map(route => route.continue()));
  }
  await verify('G24', 'recovery', async () => {
    await confirm.waitFor({ state: 'hidden' });
    proof.invalidated = true;
    assert.equal(proof.attempts, 0);
  });
  await verify('G24', 'outcome', async () => {
    await readBack(ctx, [a], true);
    assert.equal(proof.attempts, 0);
  });
}

async function lateRemoval(ctx, network) {
  const { a, b, panel, verify, openGroup, facts } = ctx;
  const proof = facts.receipt;
  try {
    await openGroup(b, 3);
    await openGroup(a, 3);
    await network.observePage(a);
    await verify('G24', 'action', async () => {
      await (await prepare(ctx, a, false, {})).click();
      await until(() => proof.original || proof.attempts > 1, '未拦到原移除请求');
      network.paused();
      await panel(a).getByText(/结果未知/).first().waitFor({ timeout: 35_000 });
      await pausedControls(panel(a), false);
    }).catch(error => {
      if (!proof.original || facts.checks.G24?.action !== 'FAIL') throw error;
    });
    network.paused();
    const changes = await rejoin(ctx);
    assert.notEqual(changes[0].body.idempotencyKey, proof.original.idempotencyKey);
    await verify('G24', 'recovery', async () => {
      await checkUnknown(ctx, network, false);
      assert.deepEqual(proof.reads, [proof.newJoin]);
    }).catch(error => {
      if (facts.checks.G24?.recovery !== 'FAIL') throw error;
    });
    network.paused();
    await network.releaseOriginal();
    if (!proof.cancelled) {
      await verify('G24', 'outcome', async () => {
        assert.equal(proof.released, 1);
        assert.equal(proof.attempts, 1);
        if (!proof.result && !proof.refusal) throw new Error('迟到请求的结果未知');
      });
    }
  } catch (error) {
    proof.error = error.name;
  } finally {
    await network.cancelHeld();
  }
}

export async function runReceipts(ctx) {
  const { cases, facts, a, b, verify, openGroup } = ctx;
  const [code] = Object.keys(cases);
  const config = cases[code];
  assert.ok(code === 'G10' || code === 'G24');
  assert.equal(Object.keys(cases).length, 1);
  const adding = code === 'G10';
  const interruptedRequest = interrupted.has(config.receipt);
  if (!adding && config.receipt === 'stale') return staleRemoval(ctx);
  if (!adding && config.receipt === 'late') return lateRemoval(ctx, observe(ctx, code, config));
  assert.ok(interruptedRequest || (adding && ['repeat', 'concurrent'].includes(config.receipt)));
  assert.equal(typeof config.joined, 'boolean');
  const pages = [a];
  const network = observe(ctx, code, config);
  try {
    if (config.receipt === 'concurrent') pages.push(await secondWindow(a, ctx));
    if (!adding) await openGroup(b, 3);
    for (const page of pages) {
      await openGroup(page, adding ? 2 : 3);
      await network.observePage(page);
    }
    await verify(code, 'action', async () => {
      const controls = await Promise.all(pages.map(page => prepare(ctx, page, adding, config)));
      await Promise.all(controls.map(control => control.click()));
      if (interruptedRequest) await interrupt(ctx, network, adding);
    }).catch(error => {
      if (!facts.receipt.dropped || facts.checks[code]?.action !== 'FAIL') throw error;
    });
    if (interruptedRequest) await a.context().setOffline(false);
    await verify(code, 'recovery', () => interruptedRequest ? recover(ctx, network, adding, config) : network.finished());
    await verify(code, 'outcome', async () => {
      await readBack(ctx, pages, config.joined);
      await network.finished();
    });
  } catch (error) {
    facts.receipt.error = error.name;
  } finally {
    if (interruptedRequest) await a.context().setOffline(false);
    if (pages[1]) await pages[1].close();
  }
}
