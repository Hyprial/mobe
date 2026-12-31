import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { sidebarPill } from '../../org/org-page.mjs';
import { launchBrowser } from '../../support/browser.mjs';
import { waitFor } from '../../support/home.mjs';
import { button, inBrowser, product } from '../journey.mjs';
import { field, item, select, submit } from '../publication.mjs';
import { confirmOriginal, matchesWrite, noRepeatedRead, recoveryStep, switchRejected, targetRead } from './evidence.mjs';
import { participants, socket } from './participants.mjs';

const draft = '项目协作草稿 ' + randomUUID();
const chat = page => page.locator('.app-frame[data-shell-page="chat"]');
const picker = page => page.getByRole('group', { name: '切换组织', exact: true });
const row = (page, org) => picker(page).locator('li[data-org="' + org.org + '"]');

const openMenu = (page, org) => sidebarPill(page).filter({ hasText: org.name }).click();

async function selected(page, org) {
  await row(page, org).locator('button[aria-current="true"]').waitFor();
  assert.equal(await picker(page).locator('button[aria-current="true"]').count(), 1);
}

async function menu(page, org) {
  await openMenu(page, org);
  await selected(page, org);
}

async function closeMenu(page) {
  await page.keyboard.press('Escape');
  await picker(page).waitFor({ state: 'hidden' });
}

async function choose(page, before, after, step = (_, run) => run()) {
  await step('open switcher to return', () => menu(page, before));
  await step('choose original organization', () => button(row(page, after), after.name).click());
  await step('switcher closes after return', () => picker(page).waitFor({ state: 'hidden' }));
  await step('original organization in sidebar', () => sidebarPill(page).filter({ hasText: after.name }).waitFor());
  await step('chat remains open', () => chat(page).waitFor());
  await step('confirm returned selection', () => menu(page, after));
  await step('dismiss returned switcher', () => closeMenu(page));
}

async function roster(page, target, from) {
  await menu(page, target);
  await button(row(page, target), '管理 ' + target.name).click();
  await page.getByRole('heading', { name: '管理组织 · ' + target.name, exact: true }).waitFor();
  const view = page.locator('[data-page="org-manage"]');
  await view.getByRole('tab', { name: '成员名册', exact: true }).click();
  const rows = view.locator('[data-org-section="roster"]').getByRole('listitem');
  await rows.getByText('所有者 · 我', { exact: true }).waitFor();
  await rows.getByText(from.slice(5), { exact: true }).waitFor();
  assert.equal(await rows.count(), 1);
  await page.locator('[data-mobe-card="true"]').click();
  await chat(page).waitFor();
  await sidebarPill(page).filter({ hasText: target.name }).waitFor();
}

function writeGuard(page, source) {
  const origin = new URL(page.url()).origin;
  const methods = ['conversations.post', 'message.send', 'feed.blocks.publish'];
  const writes = [];
  let allowed = false;
  const path = method => origin + '/daemon/request/' + method;
  return {
    async install() {
      for (const method of methods) {
        await page.route(path(method), route => {
          const request = route.request();
          if (request.method() !== 'POST') return route.continue();
          const safe = allowed && method === 'conversations.post' && matchesWrite(request.postDataJSON(), source, draft);
          writes.push(safe);
          return safe && writes.length === 1 ? route.continue() : route.abort('blockedbyclient');
        });
      }
    },
    unchanged: () => assert.deepEqual(writes, []),
    async send() {
      allowed = true;
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url() === path('conversations.post') && r.request().method() === 'POST'),
        submit(page).click(),
      ]);
      allowed = false;
      assert.equal(response.status(), 200);
      const body = await response.json();
      assert.ok(body.ok && body.result?.ok && body.result.conversationId === source.conversationId);
      assert.deepEqual(writes, [true]);
      return body.result.messageId;
    },
    once: () => assert.deepEqual(writes, [true]),
  };
}

async function interruption(page, fixture, check, block, writes) {
  const { source, target } = fixture;
  const origin = new URL(page.url()).origin;
  const endpoint = origin + '/daemon/request/*';
  const dropped = new Set();
  const failed = new Set();
  const failure = request => {
    if (dropped.has(request)) failed.add(request);
  };
  const notices = () => page.locator('[role="alert"]:visible, [role="status"]:visible, .toast-text:visible').allInnerTexts();
  const disconnect = route => {
    const request = route.request();
    if (!targetRead(request, origin, target)) return route.fallback();
    dropped.add(request);
    return route.abort('connectionfailed');
  };
  const probe = '切换失败原稿 ' + randomUUID();
  await recoveryStep('prepare interruption draft', async () => {
    await field(page).fill(probe);
    assert.equal(await field(page).inputValue(), probe);
  });
  await recoveryStep('open switcher before interruption', () => menu(page, source));
  const before = await recoveryStep('read prior notices', notices);
  let settled;
  await page.route(endpoint, disconnect);
  page.on('requestfailed', failure);
  try {
    await recoveryStep('attempt interrupted switch', () => button(row(page, target), target.name).click());
    const label = 'confirmed rejection of the attempted organization switch';
    try {
      await waitFor(async () => failed.size > 0 && switchRejected(dropped, failed, before, await notices(), target.name),
        label, 8500);
    } catch (error) {
      if (error.message !== 'timed out waiting for ' + label) throw error;
      block('recovery', failed.size ? 'target read failed without a confirmed switch rejection'
        : 'no failed target identity read observed during selection');
      return;
    }
    settled = dropped.size;
    await check('recovery', async () => {
      await confirmOriginal({
        visible: () => picker(page).isVisible(),
        selected: () => selected(page, source),
        close: () => closeMenu(page),
        open: () => openMenu(page, source),
      });
      await recoveryStep('original message after rejection', () => item(page, fixture.original).waitFor());
      await recoveryStep('unchanged draft after rejection', async () => assert.equal(await field(page).inputValue(), probe));
      await recoveryStep('original sidebar after rejection', () => sidebarPill(page).filter({ hasText: source.name }).waitFor());
      await recoveryStep('no write after rejection', writes.once);
    });
  } finally {
    await page.unroute(endpoint, disconnect);
    page.off('requestfailed', failure);
    if (settled !== undefined && dropped.size !== settled) {
      block('recovery', 'a target read retried after the observed switch rejection');
    }
    if (dropped.size) await recoveryStep('no repeated target reads', () => assert.ok(noRepeatedRead(dropped)));
  }
}

async function exercise({ page }, fixture, lab, { check, block }) {
  const { source, target, original } = fixture;
  const group = source.conversationId;
  const writes = writeGuard(page, source);
  await writes.install();
  if (!await check('action', async () => {
    await select(page, group);
    await item(page, original).getByText(fixture.marker, { exact: true }).first().waitFor();
    await field(page).fill(draft);
    assert.ok(await submit(page).isEnabled());
    assert.equal(await field(page).inputValue(), draft);
    await choose(page, source, target);
    writes.unchanged();
  })) return;
  const isolated = async () => {
    const oldGroup = page.locator('section[data-page="chat"][data-chat-kind="group"]');
    const send = button(oldGroup, '发送');
    const leak = {
      recent: await page.locator('[data-conversation-id="' + group + '"]:visible').count() > 0,
      message: await item(page, original).isVisible(),
      draft: await page.getByRole('textbox').evaluateAll((nodes, value) => nodes.some(n => n.value === value), draft),
      enabled: await send.isVisible() && await send.isEnabled(),
    };
    console.log('F05.03 cross-organization visibility', leak);
    assert.deepEqual(leak, { recent: false, message: false, draft: false, enabled: false });
  };
  await check('outcome', isolated);
  const opened = await check('outcome', () => roster(page, target, source.from));
  if (opened) await check('outcome', isolated);
  await check('outcome', async () => {
    await lab.verify();
    await lab.unsent(draft);
    writes.unchanged();
  });
  if (!await check('recovery', async () => {
    await recoveryStep('return to chat workspace', async () => {
      if (!await chat(page).isVisible()) await page.locator('[data-mobe-card="true"]').click();
    });
    await choose(page, target, source, recoveryStep);
    await recoveryStep('select original group', () => select(page, group));
    await recoveryStep('locate original message', () => item(page, original).waitFor());
    await recoveryStep('restore original draft', async () => assert.equal(await field(page).inputValue(), draft));
    await recoveryStep('verify original memberships', lab.verify);
    await recoveryStep('no write before submission', writes.unchanged);
    const sent = await recoveryStep('submit original draft', writes.send);
    await recoveryStep('display restored post', () => item(page, sent).getByText(draft, { exact: true }).first().waitFor());
    await recoveryStep('verify delivery', () => lab.delivered(draft, sent));
    await recoveryStep('verify single submission', writes.once);
    console.log('F05.03 restored draft delivered once to the verified group');
  })) return;
  await check('recovery', () => interruption(page, fixture, check, block, writes));
  await check('recovery', () => recoveryStep('final single submission', writes.once));
}

await product('F05.03', async steps => {
  assert.equal(process.env.MOBE_NETWORK_ISOLATED, '1');
  const chunks = [];
  for await (const chunk of process.stdin) chunks.push(chunk);
  const fixture = JSON.parse(Buffer.concat(chunks).toString());
  const lab = participants(fixture);
  try {
    await lab.ready();
  } catch (error) {
    const frame = error.stack?.match(/participants\.mjs:\d+:\d+/)?.[0];
    steps.block('action', 'membership or group source unavailable');
    console.error('F05.03 prerequisite', error.name, frame);
    return;
  }
  console.log('F05.03 two verified memberships and original group admission');
  const browser = await launchBrowser();
  try {
    await inBrowser({ root: fixture.root, socket: socket(fixture.root), browser,
      visit: session => exercise(session, fixture, lab, steps) });
  } finally {
    await browser.close();
  }
}).catch(error => {
  const frame = error.stack?.match(/(?:switch|participants)\.mjs:\d+:\d+/)?.[0];
  console.error('F05.03 runner', error.name, frame);
  process.exitCode = 2;
});
