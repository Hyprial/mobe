/**
 * Two private handoffs, one fresh Chromium context per account. The runner owns the
 * daemons, checks restart identity by comparing the two message digests, and checks
 * durable non-insertion even if revocation prevents reaching the composer.
 * Only the product performs requests. Never retry a write or expose Playwright errors.
 */
import { createHash } from 'node:crypto';
import { isAbsolute, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const LIMIT = 32768;
const UID = /^u\.(?:ou_[0-9a-f]{16,64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/;
const FIELDS = ['phase', 'urlA', 'urlB', 'uidA', 'uidB', 'nameA', 'nameB', 'orgId', 'orgName', 'bodyA', 'bodyB', 'blockedBody'];
const other = side => side === 'A' ? 'B' : 'A';
const address = (input, side) => 'user:' + input['uid' + side];
const digest = id => createHash('sha256').update(id, 'utf8').digest('hex');
const nonempty = value => typeof value === 'string' && value.length > 0 && value === value.trim();
const button = (parent, name) => parent.getByRole('button', { name, exact: true });

function requireFact(condition) {
  if (!condition) throw new Error('unverified');
}

function handoff(raw) {
  const url = new URL(raw);
  requireFact(url.protocol === 'http:' && ['127.0.0.1', 'localhost', '[::1]'].includes(url.hostname)
    && url.port && raw === url.origin + '/' + url.hash && /^#grant=[\w-]{32,4096}$/.test(url.hash));
  return url;
}

export function parseInput(text) {
  requireFact(Buffer.byteLength(text) <= LIMIT && !/[\r\n]/.test(text.replace(/\r?\n$/, '')));
  const value = JSON.parse(text);
  requireFact(['exchange', 'history', 'revoked'].includes(value?.phase));
  requireFact(Object.keys(value).every(key => FIELDS.includes(key) || (key === 'browser' && value.browser === 'webkit')));
  for (const field of FIELDS) {
    const item = value[field];
    if (field === 'urlB' && value.phase === 'revoked' && (item == null || item === '')) continue;
    requireFact(nonempty(item) && !/\p{Cc}/u.test(item));
  }
  const a = handoff(value.urlA);
  if (value.urlB) {
    const b = handoff(value.urlB);
    requireFact(a.port !== b.port && a.hash !== b.hash);
  }
  requireFact(UID.test(value.uidA) && UID.test(value.uidB) && value.uidA !== value.uidB && value.nameA !== value.nameB);
  requireFact(/^[a-zA-Z0-9_.-]{1,160}$/.test(value.orgId));
  requireFact(new Set([value.bodyA, value.bodyB, value.blockedBody]).size === 3);
  return value;
}

function verifyIntent(input, side, params, text) {
  requireFact(Array.isArray(params.to) && params.to.length === 1 && params.to[0] === address(input, other(side))
    && params.message === text && nonempty(params.idempotencyKey) && !('actor' in params) && !('from' in params)
    && (params.kind === undefined || params.kind === 'message'));
}

export function acceptedId(input, side, params, result) {
  verifyIntent(input, side, params, input['body' + side]);
  requireFact(result.ok === true && result.actingPrincipal === address(input, side)
    && result.operationId === params.idempotencyKey && nonempty(result.messageId) && nonempty(result.conversationId)
    && (params.conversationId === undefined || params.conversationId === result.conversationId)
    && Array.isArray(result.deliveries) && result.deliveries.length === 1);
  const [row] = result.deliveries;
  requireFact(row.target === params.to[0] && row.accepted === true && row.duplicate !== true
    && row.messageId === result.messageId && row.conversationId === result.conversationId);
  return result.messageId;
}

export function historyId(input, reader, writer, heads, pages, expectedId) {
  const body = input['body' + writer];
  const from = address(input, writer);
  const to = address(input, other(writer));
  let found;
  for (const page of pages) {
    if (!heads.some(head => head.peer === address(input, other(reader)) && head.conversationId === page.conversationId
        && nonempty(head.legacyConversationId) && head.legacyConversationId === page.legacyConversationId)) continue;
    requireFact(page.ok === true && Array.isArray(page.entries));
    const matches = page.entries.filter(row => row.message === body || (expectedId && row.messageId === expectedId));
    if (!matches.length) continue;
    const [row] = matches;
    requireFact(matches.length === 1 && row.message === body && row.kind === 'message' && row.messageClass !== 'system'
      && row.bodyOmitted === undefined && row.conversationId === page.legacyConversationId
      && row.from === from && row.to === to && (row.author === undefined || row.author === from)
      && nonempty(row.messageId) && (!expectedId || row.messageId === expectedId) && (!found || found === row.messageId));
    found = row.messageId;
  }
  return found;
}

function evidence() {
  return {
    status: 'BLOCKED', step: 'input', sendRequestsA: 0, sendRequestsB: 0,
    sentA: false, sentB: false, receivedA: false, receivedB: false, historyA: false, historyB: false,
    messageIdSha256A: null, messageIdSha256B: null, needsDaemonProbe: false, refused: false,
  };
}

async function until(probe, timeout = 30000) {
  const deadline = performance.now() + timeout;
  do {
    const value = await probe();
    if (value) return value;
    await delay(100);
  } while (performance.now() < deadline);
  throw new Error('timeout');
}

const WATCH = new Set(['org.list', 'orgfs.members', 'targets', 'conversations.list', 'conversations.history', 'message.send']);

function observe(context, origin, side, facts) {
  const state = { records: [], invalid: false, armed: false, loading: new Set() };
  const tracked = new Map();
  context.on('requestfinished', request => state.loading.delete(request));
  context.on('requestfailed', request => state.loading.delete(request));
  context.on('weberror', () => { state.invalid = true; });
  context.on('request', request => {
    try {
      const url = new URL(request.url());
      if (!['http:', 'https:'].includes(url.protocol)) return;
      requireFact(url.origin === origin && !request.headers().authorization && !url.search.includes('grant=') && !url.hash);
      if (!url.pathname.startsWith('/daemon/request/')) return;
      const method = decodeURIComponent(url.pathname.slice('/daemon/request/'.length));
      if (/^(org\.|orgfs\.|hosts$|targets$)/.test(method)) state.loading.add(request);
      if (method === 'message.send') {
        facts['sendRequests' + side]++;
        requireFact(state.armed && facts['sendRequests' + side] === 1);
      }
      requireFact(method !== 'conversations.post' && method !== 'message.reply');
      if (!WATCH.has(method)) return;
      const params = request.postDataJSON();
      if (method === 'targets' && params.kind !== 'user') return;
      const record = { method, params };
      state.records.push(record);
      tracked.set(request, record);
    } catch {
      state.invalid = true;
    }
  });
  context.on('response', async response => {
    const record = tracked.get(response.request());
    if (!record) return;
    tracked.delete(response.request());
    try {
      const envelope = await response.json();
      if (response.ok() && envelope.ok === true && envelope.result) record.result = envelope.result;
      else if (record.method === 'message.send' && envelope.ok === false) record.error = envelope;
      record.done = true;
    } catch {
      record.done = true;
    }
  });
  return state;
}

function records(view, method) {
  requireFact(!view.state.invalid);
  return view.state.records.filter(row => row.method === method);
}

async function latest(view, method, predicate = () => true) {
  const row = await until(() => {
    const last = records(view, method).findLast(predicate);
    return last?.done && last;
  });
  requireFact(row.result);
  return row.result;
}

async function openPage(browser, input, side, facts) {
  facts.step = 'session' + side;
  const raw = input['url' + side];
  const { origin } = handoff(raw);
  const context = await browser.newContext({ viewport: { width: 1366, height: 900 }, serviceWorkers: 'block' });
  const state = observe(context, origin, side, facts);
  const page = await context.newPage();
  page.setDefaultTimeout(20000);
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === origin + '/daemon/session'),
    page.goto(raw, { waitUntil: 'domcontentloaded' }),
  ]);
  const session = await response.json();
  requireFact(response.ok() && session.ok === true && session.driver === 'daemon' && session.phase === 'ready');
  await page.locator('.app-frame').waitFor();
  requireFact(new URL(page.url()).origin === origin && !new URL(page.url()).hash);
  const chat = page.locator('section[data-page="chat"]');
  const box = chat.getByRole('textbox', { name: '发消息', exact: true });
  return { page, state, origin, side, chat, box };
}

function verifyLocal(rows, self) {
  const locals = rows.filter(row => row.status === 'local-inbox');
  requireFact(locals.length === 1 && locals[0].targetKind === 'user' && locals[0].targetUri === self
    && locals[0].actor === self && locals[0].deliverable === true);
}

export function hasTarget(rows, self, peer, org) {
  verifyLocal(rows, self);
  const matches = rows.filter(row => row.targetUri === peer || row.actor === peer);
  if (!matches.length) return false;
  const [row] = matches;
  requireFact(matches.length === 1 && row.targetKind === 'user' && row.targetUri === peer && row.actor === peer
    && row.status === 'unknown' && row.deliverable === true && Array.isArray(row.orgs));
  return row.orgs.includes(org);
}

async function openMember(view, input, facts, openOrganisation) {
  const { page, side, box, chat } = view;
  const revoked = input.phase === 'revoked';
  const peer = other(side);
  const name = input['name' + peer];
  const selfUri = address(input, side);
  const peerUri = address(input, peer);
  facts.step = 'organization' + side;
  const listing = await latest(view, 'org.list');
  const candidates = listing.orgs.filter(row => row.org === input.orgId || row.spaceId === input.orgId);
  const [org] = candidates;
  requireFact(listing.ok === true && candidates.length === 1 && org.name === input.orgName && nonempty(org.spaceId));
  const targetAvailable = async () => hasTarget((await latest(view, 'targets')).targets, selfUri, peerUri, org.org);
  await button(page.locator('.app-sidebar'), '当前组织，点击切换').click();
  const switcher = page.getByRole('group', { name: '切换组织' });
  const choice = button(switcher, org.name);
  requireFact(await choice.evaluate(node => node.closest('[data-org]')?.dataset.org) === org.org);
  if (await choice.getAttribute('aria-current') === 'true') await page.keyboard.press('Escape');
  else await choice.click();
  await switcher.waitFor({ state: 'hidden' });
  const before = records(view, 'orgfs.members').length;
  await openOrganisation(page, 'members');
  await page.getByRole('heading', { name: org.name, exact: true }).waitFor();
  facts.step = 'roster' + side;
  const panel = page.locator('[data-org-section="members"]');
  const list = panel.locator('ul.org-overview__list');
  await until(() => records(view, 'orgfs.members').length > before && !view.state.loading.size);
  const { members } = await latest(view, 'orgfs.members', row => row.params.spaceId === org.spaceId);
  requireFact(members.length > 0 && members.every(row => row.space_id === org.spaceId));
  const byName = label => members.filter(row => row.user.replace(/^user:/, '') === label);
  const own = byName(input['name' + side]);
  requireFact(own.length === 1 && (!own[0].uidRef || own[0].uidRef === input['uid' + side]));
  await list.getByText(input['name' + side], { exact: true }).waitFor();
  await until(async () => await list.locator(':scope > li').count() === members.length);
  const matches = byName(name);
  const action = button(list, '给 ' + name + ' 发消息');
  const linked = members.filter(row => row.uidRef === input['uid' + peer]);
  if (revoked && !linked.length) {
    requireFact(matches.length <= 1 && !matches[0]?.uidRef && !await targetAvailable());
    if (!matches.length) requireFact(await action.count() === 0);
    else {
      requireFact(await action.count() === 0);
      await list.locator(':scope > li').filter({ hasText: name })
        .getByText('成员身份尚未核验，暂时无法私聊', { exact: true }).waitFor();
      requireFact(await panel.isVisible() && !await box.isVisible());
    }
    return false;
  }
  requireFact(matches.length === 1 && linked.length === 1 && linked[0] === matches[0]);
  facts.step = 'target' + side;
  const prior = records(view, 'targets').length;
  await action.click();
  await chat.waitFor();
  await until(() => records(view, 'targets').length > prior);
  if (!await targetAvailable()) {
    requireFact(revoked);
    await chat.getByText('当前无法给这位成员发私信。', { exact: true }).waitFor();
    requireFact(await box.count() === 0);
    return false;
  }
  await box.waitFor();
  requireFact(await box.isEditable());
  return true;
}

function readId(view, input, writer, expectedId) {
  const heads = records(view, 'conversations.list')
    .filter(row => row.result?.ok === true).flatMap(row => row.result.conversations);
  const pages = records(view, 'conversations.history')
    .filter(row => row.result && row.params.conversationId === row.result.conversationId)
    .map(row => row.result);
  return historyId(input, view.side, writer, heads, pages, expectedId);
}

async function rendered(view, text, id, author) {
  const bubble = view.chat.locator('li[data-message-id] .chat-message__bubble')
    .filter({ has: view.page.getByText(text, { exact: true }) });
  if (!await bubble.count()) return false;
  requireFact(await bubble.count() === 1);
  return await bubble.isVisible() && await bubble.evaluate((node, expected) => {
    const row = node.closest('li[data-message-id]');
    return row.dataset.messageId === expected.id && row.dataset.author === expected.author
      && node.textContent === expected.text && !row.querySelector('.chat-message__delivery');
  }, { text, id, author });
}

async function verifyRead(view, input, facts, writer) {
  const mine = writer === view.side;
  facts.step = 'history' + view.side + '-from' + writer;
  await view.page.bringToFront();
  const key = 'messageIdSha256' + writer;
  const id = await until(() => readId(view, input, writer, view.ids[writer]), 45000);
  requireFact(!facts[key] || facts[key] === digest(id));
  requireFact(digest(id) !== facts['messageIdSha256' + other(writer)]);
  facts.step = 'render' + view.side + '-from' + writer;
  await until(() => rendered(view, input['body' + writer], id, mine ? 'me' : 'other'));
  facts[key] = digest(id);
  view.ids[writer] = id;
  if (!mine) facts['received' + view.side] = true;
}

async function submit(view, input, facts) {
  const { page, side, state, box, chat } = view;
  const revoked = input.phase === 'revoked';
  const text = revoked ? input.blockedBody : input['body' + side];
  facts.step = 'compose' + side;
  await page.bringToFront();
  requireFact((revoked || !readId(view, input, side)) && await box.inputValue() === '' && !state.armed);
  await box.fill(text);
  requireFact(await box.inputValue() === text && !state.invalid);
  facts.step = 'send' + side;
  state.armed = true;
  await button(chat, '发送').click();
  const row = await until(() => {
    const [first] = records(view, 'message.send');
    return first?.done && first;
  }, 45000);
  facts.step = 'receipt' + side;
  verifyIntent(input, side, row.params, text);
  if (revoked) {
    requireFact(row.error?.code === 'TARGET_UNRESOLVED' && row.error.method === 'message.send'
      && (row.error.dispatch === 'not-dispatched'
        || (row.error.dispatch === 'dispatched' && row.error.data?.target === address(input, 'B'))));
    requireFact(await box.inputValue() === text && !await chat.locator('.chat-message__bubble').getByText(text, { exact: true }).count());
    facts.refused = true;
    return;
  }
  const id = acceptedId(input, side, row.params, row.result);
  facts['sent' + side] = true;
  facts['messageIdSha256' + side] = digest(id);
  view.ids[side] = id;
  facts.step = 'sent' + side;
  await until(async () => await box.inputValue() === '' && await rendered(view, text, id, 'me'));
}

async function exercise(browser, input, facts, openOrganisation) {
  const a = await openPage(browser, input, 'A', facts);
  a.ids = {};
  const ready = await openMember(a, input, facts, openOrganisation);
  const views = [a];
  if (input.phase === 'revoked') {
    if (ready) await submit(a, input, facts);
    else facts.needsDaemonProbe = true;
  } else {
    const b = await openPage(browser, input, 'B', facts);
    b.ids = a.ids;
    views.push(b);
    await openMember(b, input, facts, openOrganisation);
    if (input.phase === 'exchange') {
      await submit(a, input, facts);
      await verifyRead(b, input, facts, 'A');
      await submit(b, input, facts);
      await verifyRead(a, input, facts, 'B');
    }
    for (const view of views) {
      for (const writer of ['A', 'B']) await verifyRead(view, input, facts, writer);
      facts['history' + view.side] = true;
    }
  }
  facts.step = 'audit';
  for (const view of views) {
    requireFact(!view.state.invalid && new URL(view.page.url()).origin === view.origin);
    requireFact(facts['sendRequests' + view.side] === Number(view.state.armed));
    for (const page of records(view, 'conversations.history')) {
      requireFact(!page.result?.entries.some(row => row.message === input.blockedBody));
    }
  }
}

export async function browserOptions(engine) {
  if (engine === 'webkit') {
    const { webkit } = await import('playwright-core');
    return { runtime: webkit, executablePath: webkit.executablePath() };
  }
  requireFact(engine === undefined);
  const executablePath = process.env.CI ? undefined : process.env.CHROMIUM_EXECUTABLE;
  if (executablePath) requireFact(isAbsolute(executablePath));
  return { executablePath };
}

async function launch(engine) {
  requireFact(isAbsolute(process.env.TMPDIR ?? '') && isAbsolute(process.env.HOME ?? ''));
  const { launchOwnedBrowser } = await import('../tests/acceptance/org/staging-org-request.mjs');
  const { openOrganisation } = await import('../tests/acceptance/support/browser.mjs');
  return { ...await launchOwnedBrowser(await browserOptions(engine)), openOrganisation };
}

export async function closeOwned({ browser, server }) {
  const pid = server.process().pid;
  requireFact(Number.isSafeInteger(pid) && pid > 1);
  const timer = setTimeout(() => { void server.kill().catch(() => {}); }, 5000);
  try {
    try {
      for (const context of browser.contexts()) await context.close();
      await browser.close();
    } finally {
      await server.close().catch(() => server.kill());
    }
    if (process.platform !== 'win32') {
      await until(() => {
        try {
          process.kill(-pid, 0);
          return false;
        } catch (error) {
          if (error.code !== 'ESRCH') throw error;
          return true;
        }
      }, 3000);
    }
  } finally {
    clearTimeout(timer);
  }
}

export async function run(text, start = launch) {
  const facts = evidence();
  let owned;
  try {
    const input = parseInput(text);
    facts.step = 'browser';
    owned = await start(input.browser);
    facts.status = 'FAIL';
    await exercise(owned.browser, input, facts, owned.openOrganisation);
    facts.step = 'complete';
    facts.status = 'PASS';
  } catch {
    facts.status = owned ? 'FAIL' : 'BLOCKED';
  } finally {
    if (owned) {
      try {
        await closeOwned(owned);
      } catch {
        facts.status = 'FAIL';
        facts.step = 'cleanup';
      }
    }
    if (facts.status !== 'PASS') facts.needsDaemonProbe = false;
  }
  return facts;
}

async function main() {
  delete process.env.DEBUG;
  delete process.env.PWDEBUG;
  let result = evidence();
  try {
    requireFact(process.argv.length === 2);
    const chunks = [];
    let size = 0;
    for await (const bytes of process.stdin) {
      size += bytes.length;
      requireFact(size <= LIMIT);
      chunks.push(bytes);
    }
    result = await run(new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks)));
  } catch {
    result = evidence();
  }
  process.stdout.write(JSON.stringify(result) + '\n');
  process.exitCode = { PASS: 0, FAIL: 1, BLOCKED: 2 }[result.status];
}

if (fileURLToPath(import.meta.url) === resolve(process.argv[1] ?? '')) await main();
