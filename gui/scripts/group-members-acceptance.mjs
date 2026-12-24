/**
 * Group member management with two accounts, driven only by clicks in two browser contexts (#2132, #2433).
 * A creates the group and manages it. B asks in a private chat, is added, asks an Agent twice and is removed.
 *
 * - The runner owns the daemons, the organisation, the group and the Agent. It passes one private JSON line on stdin
 *   and reads one JSON line on stdout. The report holds step names, booleans, counts and video seconds, never a name.
 * - Pages show invented names. The mapping sits between the page and its own daemon requests, in both directions, so
 *   search, confirmation and rosters stay consistent. The daemons keep the real names.
 *   Captured requests and answers are the daemon's own, so checks on them use the real names.
 * - Every DOM change is searched for the protected strings, in text, fields and the attributes a pointer can show, in any
 *   letter case, and once more before the pages close. One hit sets `leak`, and a run with a leak keeps no video.
 * - A message counts as sent when the daemon accepted it, not when the page drew it.
 * - `firstMessageListed` records whether B's first private message appeared in A's recent list by itself. A then opens
 *   the chat from the contacts, so the answer does not decide the verdict.
 * - Each video opens with a card that names the tested commit and says what is real and what stands in.
 * - Two videos cover the whole session, one per account. Sign-in and joining happen before the pages open.
 * - Without `answers` no Agent runs, so the two question items stay NOT_RUN and the rest decides the verdict.
 * - After the removal B tries to write from the page that stayed open and again after a reload. `lateSends` records how
 *   each try ended; REMOVE fails when the daemon accepted one or A's page shows its text. A private message must still pass.
 * - `removedNotice` records whether B's open page says that B was removed (#2693). It does not decide the verdict.
 * - A failure leaves its error next to the plain videos, without address fragments and protected strings, never in the
 *   report.
 * - The search covers the names, addresses and secrets the runner passes in. It does not recognise other private text.
 * - No write is retried. Counts of add and remove requests prove that choosing and cancelling submit nothing.
 */
import { mkdir, writeFile } from 'node:fs/promises';
import { isAbsolute, join, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const LIMIT = 65536;
const SIZE = { width: 1366, height: 900 };
const FIELDS = ['urlA', 'urlB', 'nameA', 'nameB', 'emailA', 'emailB', 'host', 'orgId', 'groupId', 'groupTitle', 'agentId', 'agentName',
  'firstItem', 'secondItem', 'commit', 'protected', 'video', 'answers', 'signInStandIn', 'lateTexts'];
export const ALIASES = { A: 'zhou', B: 'alice' };
export const ITEMS = ['04', '05', '06', '07', '09', '10', '10B', 'T5', 'R1', 'R2', 'REMOVE'];

function requireFact(condition) {
  if (!condition) throw new Error('unverified');
}

function handoff(raw) {
  const url = new URL(raw);
  requireFact(url.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname) && url.port
    && raw === `${url.origin}/${url.hash}` && /^#grant=[\w-]{32,4096}$/.test(url.hash));
  return url;
}

export function parseInput(text) {
  requireFact(Buffer.byteLength(text) <= LIMIT && !/[\r\n]/.test(text.replace(/\r?\n$/, '')));
  const value = JSON.parse(text);
  requireFact(value && typeof value === 'object' && Object.keys(value).length === FIELDS.length);
  requireFact(FIELDS.every(key => Object.hasOwn(value, key)));
  requireFact(Array.isArray(value.protected) && value.protected.length > 0
    && value.protected.every(item => typeof item === 'string' && item.length >= 3));
  requireFact(value.video === null || isAbsolute(value.video));
  requireFact(typeof value.answers === 'boolean' && typeof value.signInStandIn === 'boolean' && /^[0-9a-f]{40}$/.test(value.commit));
  requireFact(Array.isArray(value.lateTexts) && value.lateTexts.length === 2 && value.lateTexts.every(item => typeof item === 'string' && item));
  for (const key of FIELDS.slice(0, 15)) requireFact(typeof value[key] === 'string' && value[key].trim() === value[key] && value[key]);
  requireFact(handoff(value.urlA).port !== handoff(value.urlB).port);
  requireFact(value.nameA !== value.nameB && value.emailA !== value.emailB && value.firstItem !== value.secondItem);
  requireFact(/^g\.[a-z0-9]{8,64}$/.test(value.groupId) && /^a\.[a-z0-9]{8,64}$/.test(value.agentId));
  return value;
}

/** An error as it may be written down: no address fragment, no protected string. */
export function safeError(error, hidden) {
  const text = String(error?.stack ?? error).replace(/#[^\s"')]+/g, '#…');
  return [...hidden].sort((a, b) => b.length - a.length)
    .reduce((value, item) => value.replace(new RegExp(item.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi'), () => '…'), text);
}

export function inOrder(text, first, second) {
  const a = text.indexOf(first);
  const b = text.indexOf(second);
  return a >= 0 && b > a;
}

/** Addresses come first, because an address may contain the account name. The sidebar shows the device name. */
export function aliases(input) {
  return [[input.emailA, `${ALIASES.A}@example.com`], [input.emailB, `${ALIASES.B}@example.com`],
    [input.nameA, ALIASES.A], [input.nameB, ALIASES.B], [input.host, 'laptop']];
}

/** The first seconds of each video: the commit under test, and what is real or stands in. */
export function openingCard(input, side) {
  const signIn = input.signInStandIn
    ? '登录为替身：登录服务由测试程序代替，不是真实登录服务'
    : '登录服务：在测试机上运行的真实登录服务程序';
  const lines = [`群成员管理录屏 · 账号 ${ALIASES[side]}`, `被测提交 ${input.commit}`, signIn,
    '账号名、邮箱和设备名已替换成虚构名', input.answers ? 'daemon、网页、群聊和 Agent 均为真实程序' : 'daemon、网页和群聊均为真实程序；本次没有启动 Agent，不含问答两项'];
  return `<!doctype html><meta charset="utf-8"><title>录屏说明</title><body style="margin:0;display:grid;place-content:center;height:100vh;font:24px/2 sans-serif;color:#222;background:#fff"><main>${lines.map(line => `<p style="margin:0">${line}</p>`).join('')}</main></body>`;
}

/** Runs in the page before any product script. */
export function maskPage({ names, hidden }) {
  const swap = (pairs, flags) => {
    const rules = pairs.map(([from, to]) => [
      new RegExp(`(?<![A-Za-z0-9_-])${from.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}(?![A-Za-z0-9_-])`, flags), to]);
    return text => rules.reduce((value, [rule, to]) => value.replace(rule, () => to), text);
  };
  const toPage = swap(names, 'gi');
  const toDaemon = swap(names.map(([real, alias]) => [alias, real]), 'g');
  const real = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const response = await real(input, typeof init?.body === 'string' ? { ...init, body: toDaemon(init.body) } : init);
    const type = response.headers.get('content-type') ?? '';
    if (!response.body) return response;
    const copy = body => {
      const headers = new Headers(response.headers);
      headers.delete('content-length');
      return new Response(body, { status: response.status, statusText: response.statusText, headers });
    };
    if (type.startsWith('application/json')) return copy(toPage(await response.text()));
    if (!type.startsWith('text/event-stream')) return response;
    let rest = '';
    return copy(response.body.pipeThrough(new TextDecoderStream()).pipeThrough(new TransformStream({
      transform(chunk, controller) {
        rest += chunk;
        const end = rest.lastIndexOf('\n') + 1;
        if (end) controller.enqueue(toPage(rest.slice(0, end)));
        rest = rest.slice(end);
      },
      flush(controller) { if (rest) controller.enqueue(toPage(rest)); },
    })).pipeThrough(new TextEncoderStream()));
  };
  const secrets = hidden.map(item => item.toLowerCase());
  const seen = text => Boolean(text) && secrets.some(item => text.toLowerCase().includes(item));
  const scan = () => {
    const values = [document.title, document.body?.textContent ?? ''];
    for (const node of document.querySelectorAll('input, textarea, [title], [aria-label], [alt]')) {
      values.push(node.value, node.placeholder, node.title, node.ariaLabel, node.alt);
    }
    const hit = values.some(value => typeof value === 'string' && seen(value));
    if (hit) window.__leak();
    return hit;
  };
  window.__scan = scan;
  document.addEventListener('DOMContentLoaded', () => {
    scan();
    new MutationObserver(scan).observe(document.documentElement, { subtree: true, childList: true, characterData: true, attributes: true,
      attributeFilter: ['title', 'aria-label', 'alt', 'placeholder', 'value'] });
    document.addEventListener('input', scan, true);
  });
}

export function report() {
  return { status: 'BLOCKED', step: 'input', leak: false, video: false, addRequests: 0, removeRequests: 0, firstMessageListed: null, removedNotice: null, lateSends: [],
    items: Object.fromEntries(ITEMS.map(item => [item, { status: 'NOT_RUN', startA: null, endA: null, startB: null, endB: null }])) };
}

async function until(probe, timeout = 45000) {
  const deadline = performance.now() + timeout;
  do {
    const value = await probe();
    if (value) return value;
    await delay(200);
  } while (performance.now() < deadline);
  throw new Error('timeout');
}

const button = (parent, name) => parent.getByRole('button', { name, exact: true });
const chatOf = page => page.locator('section[data-page="chat"]');
const panelOf = page => page.locator('aside.ui-object-panel');
const recent = (page, id) => page.getByRole('navigation', { name: '最近对话' }).locator(`[data-conversation-id="${id}"]`);

async function open(browser, input, side, facts) {
  const raw = input['url' + side];
  const { origin } = handoff(raw);
  const context = await browser.newContext({
    viewport: SIZE, serviceWorkers: 'block',
    ...(input.video ? { recordVideo: { dir: input.video, size: SIZE } } : {}),
  });
  await context.exposeFunction('__leak', () => { facts.leak = true; });
  await context.addInitScript(maskPage, {
    names: aliases(input), hidden: input.protected,
  });
  await context.route('**/*', route => {
    const url = new URL(route.request().url());
    return url.origin === origin || ['data:', 'blob:'].includes(url.protocol) ? route.continue() : route.abort();
  });
  const page = await context.newPage();
  const started = performance.now();
  const calls = [];
  const posts = [];
  page.setDefaultTimeout(30000);
  page.on('response', async response => {
    const { pathname } = new URL(response.url());
    if (!pathname.startsWith('/daemon/request/')) return;
    const method = decodeURIComponent(pathname.slice('/daemon/request/'.length));
    if (!/^(conversations\.(post|history|members\.(add|remove))|message\.send)$/.test(method)) return;
    const call = { method, params: response.request().postDataJSON() };
    calls.push(call);
    call.answer = await response.json().catch(() => null);
  });
  page.on('request', request => {
    if (request.url().endsWith('/daemon/request/conversations.post')) posts.push(request.url());
    if (request.url().endsWith('/daemon/request/conversations.members.add')) facts.addRequests += 1;
    if (request.url().endsWith('/daemon/request/conversations.members.remove')) facts.removeRequests += 1;
  });
  if (input.video) {
    await page.setContent(openingCard(input, side));
    await delay(5000);
  }
  await page.goto(raw, { waitUntil: 'domcontentloaded' });
  await page.locator('.app-frame').waitFor();
  const view = { side, page, context, calls, posts, clock: () => Number(((performance.now() - started) / 1000).toFixed(1)) };
  view.pause = () => delay(input.video ? 1200 : 0);
  view.click = async locator => { await locator.click(); await view.pause(); };
  return view;
}

async function chooseOrganisation(view, input) {
  const { page } = view;
  await button(page.locator('.app-sidebar'), '当前组织，点击切换').click();
  const row = page.getByRole('group', { name: '切换组织' }).locator(`[data-org="${input.orgId}"]`);
  const choice = row.getByRole('button').first();
  if (await choice.getAttribute('aria-current') === 'true') await page.keyboard.press('Escape');
  else await choice.click();
  await page.getByRole('group', { name: '切换组织' }).waitFor({ state: 'hidden' });
}

async function messageFromContacts(view, name) {
  await view.click(button(view.page, '我的账号'));
  await view.click(view.page.getByRole('menuitem', { name: '通讯录' }));
  await view.click(button(view.page.locator('[data-contacts-group]'), `给 ${name} 发消息`));
}

async function openGroup(view, input) {
  await view.click(recent(view.page, input.groupId).getByRole('button').first());
  await button(chatOf(view.page), '打开对象面板').filter({ hasText: input.groupTitle }).waitFor();
}

async function openPanel(view, count) {
  if (!await panelOf(view.page).count()) await view.click(button(chatOf(view.page), '打开对象面板'));
  await panelOf(view.page).getByText(`${count} 位成员`, { exact: true }).waitFor();
  return panelOf(view.page);
}

async function closePanel(view) {
  if (!await panelOf(view.page).count()) return;
  await view.click(button(panelOf(view.page), '关闭面板'));
  await panelOf(view.page).waitFor({ state: 'hidden' });
}

async function rosterIs(panel, names) {
  const list = panel.getByRole('list', { name: '群聊成员', exact: true });
  await until(async () => await list.locator(':scope > li').count() === names.length);
  for (const name of names) await list.getByText(name, { exact: true }).waitFor();
}

async function say(view, text) {
  const box = chatOf(view.page).getByRole('textbox', { name: '发消息', exact: true });
  await box.pressSequentially(text, { delay: 40 });
  await view.pause();
  const since = view.calls.length;
  await view.click(button(chatOf(view.page), '发送'));
  const sent = await until(() => view.calls.slice(since)
    .find(call => ['conversations.post', 'message.send'].includes(call.method) && call.answer));
  requireFact(sent.answer.ok === true);
  await chatOf(view.page).locator('[data-message-id]').filter({ hasText: text }).last().waitFor();
}

async function arrives(view, input, sender, text) {
  await view.page.bringToFront();
  const row = chatOf(view.page).locator('[data-message-id][data-author="other"]').filter({ hasText: text }).last();
  await row.waitFor({ timeout: 90000 });
  await row.scrollIntoViewIfNeeded();
  await until(() => view.calls.filter(call => call.method === 'conversations.history' && call.answer?.ok)
    .flatMap(call => call.answer.result.entries ?? [])
    .some(entry => entry.message === text && entry.from === `user:${sender}` && entry.conversationId === input.groupId));
  await view.pause();
}

/** Try to write to the group from whatever B's page still offers. An accepted message is a failure. */
async function lateSend(view, input, text) {
  const { page, calls } = view;
  const box = chatOf(page).getByRole('textbox', { name: '发消息', exact: true });
  const since = calls.length;
  const asked = view.posts.length;
  if (!await box.count() || !await box.isEditable()) return 'NO_BOX';
  await box.pressSequentially(text, { delay: 40 });
  await view.pause();
  const send = button(chatOf(page), '发送');
  if (!await send.isEnabled()) return 'NO_BOX';
  await view.click(send);
  if (!await until(() => view.posts.length > asked, 10000).catch(() => false)) return 'NOT_SENT';
  const seen = await until(() => calls.slice(since)
    .find(call => call.method === 'conversations.post' && call.params.conversationId === input.groupId && call.answer), 90000);
  requireFact(seen.answer.ok === false);
  return 'REFUSED';
}

async function ask(view, input, first, second) {
  const { page, calls } = view;
  const box = chatOf(page).getByRole('textbox', { name: '发消息', exact: true });
  await box.pressSequentially('@', { delay: 40 });
  await view.click(page.getByRole('option', { name: `提及 ${input.agentName}，Agent`, exact: true }));
  const question = `请给这两样物品按顺序编号，只回答编号和名称：${first}、${second}`;
  await box.pressSequentially(question, { delay: 40 });
  await view.pause();
  const since = calls.length;
  await view.click(button(chatOf(page), '发送'));
  const post = await until(() => calls.slice(since).find(call => call.method === 'conversations.post' && call.answer));
  requireFact(post.answer.ok === true && post.params.conversationId === input.groupId
    && JSON.stringify(post.params.mentions) === JSON.stringify([input.agentId]));
  const sent = post.answer.result.messageId ?? post.answer.result.entryId;
  requireFact(typeof sent === 'string' && sent);
  const reply = await until(() => calls.filter(call => call.method === 'conversations.history' && call.answer?.ok)
    .flatMap(call => call.answer.result.entries ?? [])
    .find(entry => entry.from === input.agentId && entry.replyTo?.messageId === sent), 180000);
  requireFact(inOrder(reply.message, first, second));
  await page.locator(`[data-message-id="${reply.messageId}"]`).waitFor();
  await view.pause();
  return reply.messageId;
}

async function exercise(a, b, input, facts) {
  const { A: zhou, B: alice } = ALIASES;
  const two = [zhou, input.agentName];
  const three = [...two, alice];
  const step = async (item, body) => {
    facts.step = item;
    const row = facts.items[item];
    Object.assign(row, { status: 'FAIL', startA: a.clock(), startB: b.clock() });
    await body();
    Object.assign(row, { status: 'PASS', endA: a.clock(), endB: b.clock() });
  };
  const quiet = (adds, removes) => requireFact(facts.addRequests === adds && facts.removeRequests === removes);

  await step('04', async () => {
    await a.page.bringToFront();
    await openGroup(a, input);
    await rosterIs(await openPanel(a, 2), two);
    await closePanel(a);
    await b.page.bringToFront();
    await messageFromContacts(b, zhou);
    const text = `你好，我想加入「${input.groupTitle}」。`;
    await say(b, text);
    await a.page.bringToFront();
    const listed = a.page.getByRole('navigation', { name: '最近对话' }).getByRole('button', { name: new RegExp(alice) }).first();
    facts.firstMessageListed = await listed.waitFor({ timeout: 15000 }).then(() => true, () => false);
    await messageFromContacts(a, alice);
    await chatOf(a.page).locator('[data-message-id][data-author="other"]').filter({ hasText: text }).waitFor();
    await openGroup(a, input);
    await rosterIs(await openPanel(a, 2), two);
    quiet(0, 0);
  });
  await step('05', async () => {
    const panel = panelOf(a.page);
    await a.click(button(panel, '管理成员'));
    await a.click(button(panel, '＋ 添加成员'));
    requireFact(await button(panel, '下一步').isDisabled());
    await panel.getByRole('searchbox', { name: '搜索成员' }).pressSequentially(alice, { delay: 80 });
    const target = panel.getByRole('checkbox', { name: alice, exact: true });
    await until(() => target.isEnabled(), 90000);
    await target.check();
    await a.pause();
    requireFact(await panel.getByRole('checkbox', { checked: true }).count() === 1);
    await panel.getByText('已选 1 位').waitFor();
    await panel.getByText('2 位成员', { exact: true }).waitFor();
    quiet(0, 0);
  });
  await step('06', async () => {
    const panel = panelOf(a.page);
    await a.click(button(panel, '下一步'));
    const dialog = a.page.getByRole('dialog');
    await dialog.getByText(input.groupTitle).first().waitFor();
    await dialog.getByText(`@${alice}`, { exact: true }).waitFor();
    await a.click(button(dialog, '取消'));
    await dialog.waitFor({ state: 'hidden' });
    requireFact(await panel.getByRole('checkbox', { name: alice, exact: true }).isChecked());
    await panel.getByText('2 位成员', { exact: true }).waitFor();
    requireFact(await recent(b.page, input.groupId).count() === 0);
    quiet(0, 0);
  });
  await step('07', async () => {
    await a.click(button(panelOf(a.page), '下一步'));
    await a.click(button(a.page.getByRole('dialog'), '确认添加'));
    await rosterIs(await openPanel(a, 3), three);
    quiet(1, 0);
  });
  await step('09', async () => {
    await b.page.bringToFront();
    await recent(b.page, input.groupId).waitFor({ timeout: 90000 });
    await openGroup(b, input);
    const panel = await openPanel(b, 3);
    await rosterIs(panel, three);
    requireFact(await panel.getByRole('button', { name: /管理成员|添加成员|移除/ }).count() === 0);
    await closePanel(b);
  });
  if (input.answers) {
    let first;
    await step('10', async () => { first = await ask(b, input, input.firstItem, input.secondItem); });
    await step('10B', async () => { requireFact(await ask(b, input, input.secondItem, input.firstItem) !== first); });
  }
  await step('T5', async () => {
    const [fromB, fromA] = ['普通消息：收到请回复。', '普通消息：已经收到。'];
    await say(b, fromB);
    await a.page.bringToFront();
    await closePanel(a);
    await arrives(a, input, input.nameB, fromB);
    await say(a, fromA);
    await arrives(b, input, input.nameA, fromA);
    quiet(1, 0);
  });

  const remove = async () => {
    await a.click(button(panelOf(a.page), `移除 ${alice}`));
    const dialog = a.page.getByRole('dialog');
    await dialog.getByText(input.groupTitle).first().waitFor();
    await dialog.getByText(`@${alice}`, { exact: true }).waitFor();
    await dialog.getByText('移除后无法在本群发言，仍保留组织成员身份。', { exact: true }).waitFor();
    return dialog;
  };
  let dialog;
  await step('R1', async () => {
    await a.page.bringToFront();
    await closePanel(a);
    await openPanel(a, 3);
    await a.click(button(panelOf(a.page), '管理成员'));
    dialog = await remove();
    quiet(1, 0);
  });
  await step('R2', async () => {
    await a.click(button(dialog, '取消'));
    await dialog.waitFor({ state: 'hidden' });
    await rosterIs(panelOf(a.page), three);
    await b.page.bringToFront();
    await rosterIs(await openPanel(b, 3), three);
    await closePanel(b);
    await say(b, '我还在群里。');
    await arrives(a, input, input.nameB, '我还在群里。');
    quiet(1, 0);
  });
  await step('REMOVE', async () => {
    await a.page.bringToFront();
    dialog = await remove();
    await a.click(button(dialog, '确认移除'));
    await rosterIs(await openPanel(a, 2), two);
    quiet(1, 1);
    await b.page.bringToFront();
    const notice = chatOf(b.page).getByText('你已被移出该群，无法继续在群内发言', { exact: true });
    facts.removedNotice = await notice.waitFor({ timeout: 20000 }).then(() => true, () => false);
    const late = input.lateTexts;
    facts.lateSends.push(await lateSend(b, input, late[0]));
    await b.pause();
    await b.page.reload({ waitUntil: 'domcontentloaded' });
    await b.page.locator('.app-frame').waitFor();
    await chooseOrganisation(b, input);
    await b.pause();
    const entry = recent(b.page, input.groupId);
    if (await entry.waitFor({ timeout: 10000 }).then(() => true, () => false)) {
      await b.click(entry.getByRole('button').first());
      facts.lateSends.push(await lateSend(b, input, late[1]));
    } else facts.lateSends.push('NOT_LISTED');
    await b.pause();
    await messageFromContacts(b, zhou);
    const still = '我已不在群里，私聊仍然可用。';
    await say(b, still);
    await a.page.bringToFront();
    await closePanel(a);
    for (const text of late) requireFact(await chatOf(a.page).locator('[data-message-id]').filter({ hasText: text }).count() === 0);
    await messageFromContacts(a, alice);
    await chatOf(a.page).locator('[data-message-id][data-author="other"]').filter({ hasText: still }).waitFor();
    await a.pause();
    quiet(1, 1);
  });
}

export async function run(text, launch) {
  const facts = report();
  let owned;
  let input;
  try {
    input = parseInput(text);
    facts.step = 'browser';
    if (input.video) await mkdir(input.video, { recursive: true, mode: 0o700 });
    owned = await launch();
    facts.status = 'FAIL';
    const views = [];
    for (const side of ['A', 'B']) {
      facts.step = 'open' + side;
      views.push(await open(owned.browser, input, side, facts));
    }
    try {
      facts.step = 'organisation';
      for (const view of views) await chooseOrganisation(view, input);
      await exercise(...views, input, facts);
      facts.step = 'complete';
      facts.status = facts.leak ? 'FAIL' : 'PASS';
    } finally {
      for (const view of views) {
        const video = view.page.video();
        if (await view.page.evaluate(() => window.__scan()).catch(() => true)) facts.leak = true;
        await view.context.close();
        if (video && !facts.leak) await video.saveAs(join(input.video, `${view.side}.webm`));
      }
      facts.video = Boolean(input.video) && !facts.leak;
      if (facts.leak) facts.status = 'FAIL';
    }
  } catch (error) {
    facts.status = owned ? 'FAIL' : 'BLOCKED';
    if (input?.video) await writeFile(join(input.video, 'error.txt'), `${facts.step}\n${safeError(error, input.protected)}\n`).catch(() => {});
  } finally {
    if (owned) {
      const { closeOwned } = await import('./user-dm-acceptance.mjs');
      await closeOwned(owned).catch(() => { facts.status = 'FAIL'; facts.step = 'cleanup'; });
    }
  }
  return facts;
}

async function main() {
  delete process.env.DEBUG;
  delete process.env.PWDEBUG;
  const chunks = [];
  for await (const bytes of process.stdin) chunks.push(bytes);
  const facts = await run(Buffer.concat(chunks).toString('utf8'), async () => {
    const { launchOwnedBrowser } = await import('../tests/acceptance/org/staging-org-request.mjs');
    const { browserOptions } = await import('./user-dm-acceptance.mjs');
    return launchOwnedBrowser(await browserOptions(undefined));
  });
  process.stdout.write(JSON.stringify(facts) + '\n');
  process.exitCode = { PASS: 0, FAIL: 1, BLOCKED: 2 }[facts.status];
}

if (fileURLToPath(import.meta.url) === resolve(process.argv[1] ?? '')) await main();
