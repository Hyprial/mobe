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
  if (targets.length !== 1 || !root.contains(targets[0])) return false;
  const menus = root.querySelectorAll('[role="menu"]');
  return menus.length === 1 && targets[0].contains(menus[0]) && menus[0].closest('[' + attribute + ']') === root;
}

export async function openActions(scope, attribute, key) {
  await scope.hover();
  const chat = attribute === 'data-message-id';
  const trigger = button(scope, chat ? /^(消息操作|更多操作|更多|消息菜单)$/ : /^(更多|动态菜单)/);
  await trigger.first().waitFor({ timeout: 4000 });
  assert.equal(await trigger.count(), 1);
  await trigger.click();
  const menu = scope.getByRole('menu');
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

export async function confirmWithdrawal(session, ref, ask, unchanged) {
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
      await button(dialog, decision).click();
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
    row.kind === 'recap' && row.replyTo?.messageId === expected.source && samePublisher(row, post, expected.user);
}
