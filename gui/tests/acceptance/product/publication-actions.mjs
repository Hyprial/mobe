/** Scope each publication decision to its trigger, source IDs and daemon receipt. */
import assert from 'node:assert/strict';
import { isDeepStrictEqual } from 'node:util';
import { waitFor } from '../support/home.mjs';
import { matchesPublication, samePublisher } from './daily-checks.mjs';
import { button } from './journey.mjs';
import { method } from './publication.mjs';

export function menuBelongsTo(trigger, { attribute, key }) {
  if (!['data-message-id', 'data-block-key'].includes(attribute) || !key) return false;
  const root = trigger.closest('[' + attribute + ']');
  if (!root || root.getAttribute(attribute) !== key || trigger.getAttribute('aria-expanded') !== 'true') return false;
  const id = trigger.getAttribute('aria-controls');
  if (!id) return false;
  const targets = Array.from(root.ownerDocument.querySelectorAll('[id]')).filter(el => el.id === id);
  if (targets.length !== 1) return false;
  const owners = [...root.ownerDocument.querySelectorAll('[aria-controls]')].filter(el => el.getAttribute('aria-controls').split(/\s+/).includes(id));
  if (owners.length !== 1 || owners[0] !== trigger) return false;
  const [popup] = targets;
  const menus = [...popup.querySelectorAll('[role="menu"]')];
  if (popup.matches('[role="menu"]')) menus.push(popup);
  if (menus.length !== 1) return false;
  const owner = menus[0].closest('[data-message-id], [data-block-key]');
  return (owner === root || !owner) && !popup.contains(trigger);
}

export async function openActions(scope, attribute, key) {
  await scope.hover();
  const chat = attribute === 'data-message-id';
  const trigger = button(scope, chat ? '消息操作' : /^(更多|动态菜单)$/);
  await trigger.first().waitFor({ timeout: 4000 });
  assert.equal(await trigger.count(), 1);
  await trigger.click();
  const id = await trigger.getAttribute('aria-controls');
  assert.ok(id && !/\s/.test(id));
  const popup = scope.page().locator('[id=' + JSON.stringify(id) + ']');
  const menu = popup.and(scope.page().getByRole('menu')).or(popup.getByRole('menu'));
  await menu.first().waitFor({ timeout: 4000 });
  assert.equal(await menu.count(), 1);
  assert.ok(await trigger.evaluate(menuBelongsTo, { attribute, key }));
  return menu;
}

export function canWithdraw(ref, post) {
  assert.equal(post?.conversationId, ref.conversationId);
  assert.equal(post?.blockId, ref.blockId);
  assert.equal(typeof post.canUnpublish, 'boolean');
  return post.canUnpublish;
}

export async function editOffered(area) {
  const edit = /^(编辑(?:小结|动态|正文|内容)?|(?:请求|请).*(?:改稿|修改|编辑)|改稿|修改(?:动态|正文|小结)?)$/;
  const controls = button(area, edit).or(area.getByRole('menuitem', { name: edit })).or(area.getByRole('link', { name: edit }));
  for (const control of await controls.all()) {
    if (await control.isVisible() && await control.isEnabled()) return true;
  }
  return false;
}

export async function cardMenu(page, card, ref, post, remove = false) {
  const allowed = canWithdraw(ref, post);
  await card.hover();
  assert.equal(await editOffered(card), false);
  assert.equal(await button(card, '下架').count(), 0);
  assert.equal(await button(card, '收藏').count(), 0);
  const menu = await openActions(card, 'data-block-key', ref.conversationId + '/' + ref.blockId);
  try {
    assert.equal(await editOffered(menu), false);
    const bookmark = menu.getByRole('menuitem', { name: post.saved ? '取消收藏' : '收藏', exact: true });
    assert.ok(await bookmark.isVisible() && await bookmark.isEnabled());
    const action = menu.getByRole('menuitem', { name: '下架', exact: true });
    assert.equal(await action.count(), Number(allowed));
    if (allowed) assert.ok(await action.isVisible() && await action.isEnabled());
    if (remove) {
      assert.ok(allowed);
      await action.click();
    }
  } finally {
    if (!remove) await page.keyboard.press('Escape');
  }
}

export function confirmsWithdrawal(ref, writes) {
  const same = row => row?.conversationId === ref.conversationId && row.blockId === ref.blockId && row.published === false;
  const [write] = writes;
  const body = write?.body;
  return writes.length === 1 && write?.status === 200 && same(write.params) && body?.ok === true &&
    body.schemaVersion === 1 && body.method === method && body.dispatch === 'dispatched' && same(body.result);
}

export async function confirmWithdrawal(session, ref, ask, unchanged, armConfirmation) {
  const { page, count } = session;
  const dialog = page.getByRole('dialog').filter({ hasText: '下架' });
  const notice = '下架后，动态列表将不再显示这条内容。聊天里的原文和引用仍可见。';
  const start = count(method);
  const writes = [];
  const endpoint = new URL('/daemon/request/' + method, page.url()).href;
  const record = request => {
    if (request.method() !== 'POST' || request.url() !== endpoint) return;
    const index = writes.push(null) - 1;
    request.response().then(async response => {
      if (response) writes[index] = { params: request.postDataJSON(), status: response.status(), body: await response.json() };
    }).catch(() => {});
  };
  page.on('request', record);
  try {
    const noWrites = () => {
      assert.equal(writes.length, 0);
      assert.equal(count(method), start);
    };
    for (const decision of ['取消', '确认下架']) {
      await ask();
      await dialog.waitFor({ timeout: 4000 });
      assert.equal(await dialog.count(), 1);
      assert.ok((await dialog.innerText()).includes(notice));
      for (const label of ['取消', '确认下架']) {
        const control = button(dialog, label);
        assert.ok(await control.isVisible() && await control.isEnabled());
      }
      noWrites();
      await unchanged();
      noWrites();
      const choice = button(dialog, decision);
      if (decision === '确认下架') await armConfirmation?.(choice);
      await choice.click();
      await dialog.waitFor({ state: 'hidden' });
      if (decision === '取消') {
        await unchanged();
        noWrites();
      }
    }
    await waitFor(() => Boolean(writes[0]), 'one withdrawal receipt');
    assert.ok(confirmsWithdrawal(ref, writes));
    assert.equal(count(method), start + 1);
    return { prompted: true, copy: true, cancelled: true };
  } finally {
    page.off('request', record);
  }
}

export function rejectedBeforeDispatch(status, body) {
  return status === 415 && body?.schemaVersion === 1 && body.ok === false && body.method === 'conversations.post' &&
    body.dispatch === 'not-dispatched' && body.code === 'HTTP_UNSUPPORTED_MEDIA_TYPE';
}

export function sameAttempt(first, retry) {
  return Boolean(first?.idempotencyKey && first.conversationId && first.kind === 'recap' && first.message &&
    isDeepStrictEqual(first, retry));
}

export function quoteEvidence(expected, row, post) {
  const same = value => value?.conversationId === expected.conversationId && value.blockId === expected.blockId &&
    value.message === expected.message && isDeepStrictEqual(value.tags, expected.tags);
  return same(row) && same(post) && row.messageId === expected.blockId && row.published === true &&
    row.kind === 'recap' && row.replyTo?.messageId === expected.source && samePublisher(row, post, expected.user) &&
    Boolean(expected.source && expected.excerpt && expected.publisher) &&
    post.sourceMessage?.messageId === expected.source && post.sourceMessage.excerpt === expected.excerpt &&
    post.sourceMessage.authorName === expected.publisher;
}

export function plainMessage(params, group, message) {
  return params?.conversationId === group && params.message === message &&
    (params.kind === undefined || params.kind === 'message') &&
    (params.summary === undefined || params.summary === message) &&
    (!params.tags || (Array.isArray(params.tags) && !params.tags.length)) && !params.replyTo && !params.published;
}

export async function readPublishedCard(request, dropped, target) {
  if (dropped.length !== 1 || request.method() !== 'POST') return false;
  const [write] = dropped;
  const matches = row => row?.conversationId === target.conversationId && row.blockId === target.blockId;
  const member = actor => actor?.kind === 'user' && actor.id === target.user;
  const written = write.request?.params;
  const receipt = write.response?.result;
  if (write.method !== method || !matches(written) || !written.published || written.from !== target.user ||
    !matches(receipt) || receipt.published !== true || !member(receipt.publishedBy)) return false;
  const methods = ['conversations.history', 'feed.blocks.get', 'feed.blocks.list', 'feed.blocks.recover'];
  const name = methods.find(candidate => request.url() === target.origin + '/daemon/request/' + candidate);
  if (!name) return false;
  const params = request.postDataJSON();
  const history = name === 'conversations.history';
  const get = name === 'feed.blocks.get';
  if (!params || (history && params.conversationId !== target.conversationId) || (get && !matches(params))) return false;
  const response = await request.response();
  if (response?.status() !== 200) return false;
  const body = await response.json();
  if (body?.ok !== true || body.schemaVersion !== 1 || body.method !== name ||
    body.dispatch !== 'dispatched' || !body.requestId) return false;
  const values = history ? body.result?.entries : get ? [body.result?.item] : body.result?.items;
  if (!Array.isArray(values)) return false;
  const rows = values.filter(matches);
  const [row] = rows;
  if (rows.length !== 1 || row.message !== target.message || !isDeepStrictEqual(row.tags, target.tags)) return false;
  return history ? publishedRecap(row, target.blockId, target.user) : member(row.author) && member(row.publishedBy);
}

function publishedRecap(row, blockId, user) {
  return row.messageId === blockId && row.kind === 'recap' && row.published === true &&
    row.author === user && row.publishedBy === user && row.from === user;
}

function observedPublication(ref, read) {
  if (read?.main !== true || read.status !== 200 || read.params?.conversationId !== ref.conversationId ||
    read.params.mode !== 'tail' || read.params.cursor != null) return false;
  const { body } = read;
  if (body?.schemaVersion !== 1 || !body.requestId || body.method !== 'conversations.history' ||
    body.dispatch !== 'dispatched' || body.ok !== true) return false;
  const page = body.result;
  if (page?.ok !== true || page.conversationId !== ref.conversationId ||
    !(page.nextCursor === null || typeof page.nextCursor === 'string' && page.nextCursor.trim()) ||
    ![true, undefined].includes(page.recordAvailable) || !Array.isArray(page.entries)) return false;
  const rows = page.entries.filter(row => row?.messageId === ref.blockId || row?.blockId === ref.blockId);
  const [row] = rows;
  return rows.length === 1 && row.blockId === ref.blockId && row.conversationId === ref.conversationId &&
    publishedRecap(row, ref.blockId, ref.from) && !row.replyTo && row.editedAtMs == null &&
    row.message === ref.message && isDeepStrictEqual(row.tags, ref.tags);
}

export async function confirmAfterRefusal(page, confirm, attempt) {
  const endpoint = new URL('/daemon/request/conversations.post', page.url()).href;
  const [request] = await Promise.all([
    page.waitForRequest(r => r.method() === 'POST' && r.url() === endpoint),
    confirm.click(),
  ]);
  assert.ok(sameAttempt(attempt, request.postDataJSON()));
}

function sameRecap(ref, job) {
  return typeof job?.idempotencyKey === 'string' && job.idempotencyKey.trim().length > 0 &&
    job.kind === 'recap' && !job.replyTo && job.conversationId === ref.conversationId &&
    job.message === ref.message && isDeepStrictEqual(job.tags, ref.tags);
}

export function confirmedPost(ref, job, response) {
  return sameRecap(ref, job) && response?.schemaVersion === 1 && response.method === 'conversations.post' &&
    response.ok === true && response.dispatch === 'dispatched' && response.result?.messageId === ref.blockId &&
    response.result.conversationId === ref.conversationId;
}

export function confirmedVersion(ref, job, publication) {
  return sameRecap(ref, job) && publication?.conversationId === ref.conversationId && publication.blockId === ref.blockId &&
    publication.published === true && publication.expectedMessage === ref.message &&
    isDeepStrictEqual(publication.expectedTags, ref.tags) && publication.expectedEditedAtMs === null &&
    publication.expectedOperationKey === job.idempotencyKey;
}

export function versionConflict(response, field) {
  return response?.ok === false && response.method === method && response.schemaVersion === 1 &&
    typeof response.requestId === 'string' && response.requestId.trim().length > 0 &&
    response.dispatch === 'dispatched' && response.code === 'INVALID_ARGUMENT' && !Object.hasOwn(response, 'result') &&
    ['message', 'tags', 'editedAtMs', 'operationKey'].includes(field) &&
    isDeepStrictEqual(response.data, { reason: 'publish-confirmation-conflict', field });
}

export function protectedDraft(ref, delta, observation) {
  return (observation.beforeRead !== true || observedPublication(ref, observation.read)) &&
    retainedOutcome(ref, delta, observation);
}

export function retainedOutcome(ref, delta, observation) {
  const { history, items, draft, posts, publishes, response, failed } = observation;
  const early = observation.beforeRead === true;
  if (posts !== 1 || publishes !== (early ? 0 : 1) || draft?.notice !== true || draft.settled !== true ||
    draft.conversationId !== ref.conversationId || !matchesPublication(draft.by, draft.audience, ref.publisher, ref.title) ||
    draft.message !== ref.message || draft.tags !== ref.tags.join(', ')) return false;
  if (!Array.isArray(history) || history.length !== 1 || !Array.isArray(items)) return false;
  const [row] = history;
  const published = delta === null;
  if (row?.kind !== 'recap' || row.replyTo || row.conversationId !== ref.conversationId ||
    row.messageId !== ref.blockId || row.blockId !== ref.blockId || row.author !== ref.from ||
    row.from !== ref.from || row.published !== published ||
    row.message !== (delta?.message ?? ref.message) || !isDeepStrictEqual(row.tags, delta?.tags ?? ref.tags)) return false;
  if (delta?.restored && (!Number.isSafeInteger(row.editedAtMs) || row.editedAtMs <= 0)) return false;
  if (!published) {
    const field = delta.restored ? 'editedAtMs' : Object.keys(delta)[0];
    return !early && failed === false && versionConflict(response, field) && items.length === 0;
  }
  const [post] = items;
  const lost = observation.lost;
  const confirmed = lost ? !early && acceptedButLost(ref, lost.built, lost.write, lost.dropped, lost.forwarded) &&
    verificationNotice(draft.status, true) : failed === !early && response === null;
  return confirmed && items.length === 1 && post?.blockId === ref.blockId &&
    post.conversationId === ref.conversationId && samePublisher(row, post, ref.from) &&
    post.message === ref.message && isDeepStrictEqual(post.tags, ref.tags) && post.sourceMessage == null;
}

export function publishedOnce(ref, writes) {
  if (writes.length !== 2 || !writes.every(write => write?.main === true && write.status === 200)) return false;
  const [post, publication] = writes;
  const { body } = publication;
  const result = body?.result;
  return confirmedPost(ref, post.params, post.body) && confirmedVersion(ref, post.params, publication.params) &&
    body?.ok === true && body.method === method && body.dispatch === 'dispatched' && body.schemaVersion === 1 &&
    result?.conversationId === ref.conversationId && result.blockId === ref.blockId &&
    result.published === true && result.publishedBy?.kind === 'user' && result.publishedBy.id === ref.from;
}

export function acceptedButLost(ref, built, write, dropped, forwarded) {
  if (built?.main !== true || built.status !== 200 || !confirmedPost(ref, built.params, built.body) ||
      write?.main !== true || write.status !== 503 || !confirmedVersion(ref, built.params, write.params) ||
      dropped?.length !== 1 || !Array.isArray(forwarded)) return false;
  const writes = forwarded.filter(entry => entry.method === 'conversations.post' || entry.method === method);
  const [created, published] = writes;
  if (writes.length !== 2 || created.method !== 'conversations.post' || published.method !== method ||
      !isDeepStrictEqual(created.params, { ...built.params, from: ref.from }) ||
      published.id !== dropped[0]?.request?.id || !isDeepStrictEqual(published.params, dropped[0]?.request?.params)) return false;
  const { body } = write;
  if (body?.ok !== false || body.schemaVersion !== 1 || !body.requestId || body.method !== method ||
      body.code !== 'DAEMON_DISCONNECTED' || body.dispatch !== 'unknown' || Object.hasOwn(body, 'result')) return false;
  const [lost] = dropped;
  const { request, response } = lost;
  const result = response?.result;
  return lost.method === method && request?.method === method && !!request.id && request.id === response?.id &&
    isDeepStrictEqual(request.params, { ...write.params, from: ref.from }) && !Object.hasOwn(response, 'error') &&
    result?.conversationId === ref.conversationId && result.blockId === ref.blockId &&
    result.published === true && Number.isSafeInteger(result.publishedAtMs) && result.publishedAtMs > 0 &&
    result.publishedBy?.kind === 'user' && result.publishedBy.id === ref.from;
}

const failedPublication = /^(?:该|本次)?(?:动态)?(?:未能发布(?:到动态)?|发布失败|(?:检测到)?(?:原稿|版本|发布版本)冲突)$/u;
const guidance = /^(?:小结已发到群里|请(?:先)?(?:核实|核对)(?:原消息|群聊记录|发布结果)?|再次确认(?:只会发布原小结|会先检查原记录))$/u;
const progress = /^(?:正在(?:发布(?:到动态)?|(?:核对|核实|确认|检查)(?:原消息|原记录|群聊记录|发布结果)?)|(?:发布|核对|核实|确认|检查)中|请稍[后候])(?:…+|\.{3})?$/u;

function noticeClauses(value) {
  if (typeof value !== 'string') return [];
  return value.replace(/\s+/gu, '').split(/[，,。；;!！]/u).filter(Boolean);
}

function uncertain(clause) {
  return /^(?:暂时)?(?:无法|未能|尚未|未)(?:确认|核实)(?:是否)?(?:已经|已)?发布(?:成功)?$/u.test(clause) ||
    /^(?:本次)?发布结果(?:还|仍)?(?:不确定|未知|未确认|未核实)$/u.test(clause);
}

export function verificationNotice(value, pending = false) {
  const clauses = noticeClauses(value);
  const negative = clause => uncertain(clause) || !pending && failedPublication.test(clause);
  return clauses.some(negative) && clauses.every(clause => negative(clause) || guidance.test(clause));
}

export function publicationView() {
  const shown = node => {
    if (!node?.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
    const rect = node.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0 && rect.left < innerWidth && rect.top < innerHeight &&
      rect.right > 0 && rect.bottom > 0;
  };
  const one = nodes => nodes.length === 1 && shown(nodes[0]) ? nodes[0] : null;
  const current = one(document.querySelectorAll('nav[aria-label="最近对话"] [data-conversation-id] [aria-current="true"]'));
  const dialog = one(document.querySelectorAll('[role="dialog"]'));
  const form = dialog && one(dialog.querySelectorAll('.chat-publication'));
  if (!current || !form || form.querySelector('blockquote,[data-quote-id]')) return null;
  const context = form.querySelectorAll('.chat-publication__context span');
  const body = one(form.querySelectorAll('textarea'));
  const tags = one(form.querySelectorAll('input'));
  const status = one(form.querySelectorAll('[role=status]'));
  const action = label => one([...dialog.querySelectorAll('button')].filter(node => node.innerText.trim() === label));
  const cancel = action('取消');
  const confirm = action('确认发布');
  if (context.length !== 2 || ![...context].every(shown) || !body || !tags || !status || !cancel || !confirm) return null;
  const enabled = node => !node.matches(':disabled,[aria-disabled=true]') && !node.closest('[inert]');
  return {
    conversationId: current.closest('[data-conversation-id]').dataset.conversationId,
    by: context[0].innerText.trim(), audience: context[1].innerText.trim(), message: body.value, tags: tags.value,
    status: status.innerText.trim(), settled: enabled(cancel) && enabled(confirm),
  };
}

function sites(stack, operation) {
  const frames = [];
  const callers = new Set();
  for (let part = stack; part; part = part.parent) {
    let direct = false;
    for (const frame of part.callFrames) {
      if (frame.functionName === operation) direct = true;
      if (direct) callers.add(frame);
      frames.push(frame);
    }
  }
  const click = frames.findIndex(frame => frame.functionName === 'onClick');
  if (click < 2 || frames[click - 1].functionName !== 'confirm') return null;
  const chain = frames.slice(0, click + 1);
  if (chain.some(frame => !frame.scriptId || !frame.url || !Number.isInteger(frame.lineNumber) ||
    !Number.isInteger(frame.columnNumber))) return null;
  const submit = frames[click - 2];
  if (!submit.functionName || !callers.has(submit)) return null;
  return {
    trigger: [submit.scriptId, submit.functionName, ...frames.slice(click - 1, click + 1)],
    route: chain.map(frame => [
      new URL(frame.url).pathname, frame.functionName, frame.lineNumber, frame.columnNumber,
    ]),
  };
}

function completeRequest(item) {
  return item?.id && item.main && !item.failed && item.status === 200 &&
    [item.sent, item.received, item.finished].every(Number.isFinite) &&
    Math.min(item.received, item.finished) >= item.sent;
}

export function confirmationRead(post, reads, publish, baseline) {
  if (!completeRequest(post) || !post.params?.conversationId) return null;
  const submitted = sites(post.stack, 'post');
  if (!submitted) return null;
  const matches = reads.filter(request => {
    const params = request.params;
    return request.main && params?.conversationId === post.params.conversationId && params.mode === 'tail' &&
      params.cursor == null && isDeepStrictEqual(sites(request.stack, 'history')?.trigger, submitted.trigger);
  });
  const [request] = matches;
  if (matches.length !== 1 || !request.id || request.id === post.id || !Number.isFinite(request.sent) ||
    request.sent <= Math.max(post.finished, post.received)) return null;
  const key = JSON.stringify([submitted.route, sites(request.stack, 'history').route]);
  if (publish) {
    if (!completeRequest(request) || !publish.main || !publish.id || [request.id, post.id].includes(publish.id) ||
      !Number.isFinite(publish.sent) || publish.sent <= Math.max(request.received, request.finished) ||
      !isDeepStrictEqual(sites(publish.stack, 'publish')?.trigger, submitted.trigger)) return null;
  } else if (key !== baseline) return null;
  return { request, key, successful: completeRequest(request) };
}

export function originalDraft(view, ref, lost) {
  return view?.conversationId === ref.conversationId && matchesPublication(view.by, view.audience, ref.publisher, ref.title) &&
    view.message === ref.message && view.tags === ref.tags.join(', ') && view.settled === true &&
    verificationNotice(view.status, lost);
}

export async function stablePublication({ snapshot, ref, lost, checkWrites, observe, clock, windowMs }) {
  const deadline = clock() + windowMs * 2;
  let since;
  do {
    checkWrites();
    const state = await snapshot();
    checkWrites();
    if (lost) {
      const allowed = clause => uncertain(clause) || guidance.test(clause) || progress.test(clause);
      assert.ok(noticeClauses(state?.status).every(allowed), 'Unexpected result while the publication receipt is missing');
    }
    const now = clock();
    if (!originalDraft(state, ref, lost)) since = undefined;
    else {
      since ??= now;
      if (now - since >= windowMs) return state;
    }
    await observe();
  } while (clock() <= deadline);
  assert.fail('The original draft did not remain visible and unchanged through the retry window');
}
