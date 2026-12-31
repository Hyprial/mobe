/** Scope each publication decision to its trigger, source IDs and daemon receipt. */
import assert from 'node:assert/strict';
import { isDeepStrictEqual } from 'node:util';
import { waitFor } from '../support/home.mjs';
import { samePublisher } from './daily-checks.mjs';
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

export function protectedDraft(ref, delta, observation) {
  const { history, items, draft, posts, publishes, response, failed } = observation;
  const early = observation.beforeRead === true;
  if (early && !observedPublication(ref, observation.read)) return false;
  if (posts !== 1 || publishes !== (early ? 0 : 1) || draft?.notice !== true || draft.settled !== true ||
    draft.message !== ref.message || draft.tags !== ref.tags.join(', ')) return false;
  if (!Array.isArray(history) || history.length !== 1 || !Array.isArray(items)) return false;
  const [row] = history;
  const published = delta === null;
  if (row?.kind !== 'recap' || row.replyTo || row.conversationId !== ref.conversationId ||
    row.messageId !== ref.blockId || row.blockId !== ref.blockId || row.author !== ref.from ||
    row.from !== ref.from || row.published !== published ||
    row.message !== (delta?.message ?? ref.message) || !isDeepStrictEqual(row.tags, delta?.tags ?? ref.tags)) return false;
  if (delta?.restored && (!Number.isSafeInteger(row.editedAtMs) || row.editedAtMs <= 0)) return false;
  if (!published) return !early && failed === false && response?.ok === false && !response.result &&
    ['CONFLICT', 'INVALID_ARGUMENT'].includes(response.code) && items.length === 0;
  const [post] = items;
  return failed === !early && response === null && items.length === 1 && post?.blockId === ref.blockId &&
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

export function verificationNotice(value) {
  return typeof value === 'string' && !/发布成功|已成功发布/u.test(value) &&
    /未能发布|发布失败|不确定|结果未知|无法确认|无法核实|未确认|未核实|冲突|暂时无法核对/u.test(value);
}
