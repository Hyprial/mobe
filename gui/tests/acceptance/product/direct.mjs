import assert from 'node:assert/strict';
import { acceptedId, historyId } from '../../../scripts/user-dm-acceptance.mjs';
import { chatPage, openOrganisation, recentConversation } from '../support/browser.mjs';
import { waitFor } from '../support/home.mjs';
import { bubble, button, group, input, messages, submit, token } from './support/chat.mjs';
import { receipt, run } from './support/runtime.mjs';
import { fixture } from './support/fixture-3178.mjs';
import { attempt, checkRevocation, verifyRoster } from './support/revocation.mjs';

async function roster({ page, calls }, info, side) {
  const since = calls.length;
  await button(page, '当前组织，点击切换').click();
  const row = page.getByRole('group', { name: '切换组织' }).locator('[data-org="' + info.org + '"]');
  const choice = row.getByRole('button').first();
  if (await choice.getAttribute('aria-current') === 'true') await page.keyboard.press('Escape');
  else await choice.click();
  await openOrganisation(page, 'members');
  const panel = page.locator('[data-org-section="members"]');
  const { result, params } = await receipt(calls, 'orgfs.members', since, true);
  assert.equal('group-' + params.spaceId, info.org);
  const matches = result.members.filter(m => m.uidRef === info['uid' + side]);
  assert.equal(matches.length, 1);
  assert.equal(matches[0].user.replace(/^user:/, ''), info['name' + side]);
  return panel;
}

async function send(view, info, side) {
  const { params, result } = await submit(view, info['body' + side]);
  return acceptedId(info, side, params, result);
}

async function receive({ page, calls }, info, side, id) {
  const writer = side === 'A' ? 'B' : 'A';
  const read = method => calls.filter(c => c.method === method && c.answer?.ok &&
    (method !== 'conversations.history' || c.params.conversationId === c.answer.result.conversationId))
    .map(c => c.answer.result);
  await waitFor(() => historyId(info, side, writer, read('conversations.list').flatMap(r => r.conversations),
    read('conversations.history'), id) === id, 'direct history');
  await bubble(page, id).waitFor();
  assert.equal((await bubble(page, id).innerText()).trim(), info['body' + writer]);
  assert.equal(await messages(page).filter({ hasText: info['body' + writer] }).count(), 1);
  const heads = read('conversations.list').flatMap(r => r.conversations);
  const documents = new Set(read('conversations.history')
    .filter(row => historyId(info, side, writer, heads, [row], id) === id)
    .map(row => row.conversationId));
  assert.equal(documents.size, 1);
  return [...documents][0];
}

const draft = '待办草稿';
const draftValue = page => input(page).evaluate(el => el.value ?? el.textContent);
const writes = view => view.calls.filter(c => ['message.send', 'conversations.post'].includes(c.method));

async function invite({ page, calls }, info) {
  await button(chatPage(page), '打开对象面板').filter({ hasText: '每周同步' }).click();
  await button(page, '管理成员').click();
  await button(page, '＋ 添加成员').click();
  await page.getByRole('searchbox', { name: '搜索成员' }).fill(info.nameB);
  await page.getByRole('list', { name: '待添加成员' })
    .getByRole('checkbox', { name: info.nameB, exact: true }).check();
  await button(page, '下一步').click();
  const since = calls.length;
  await button(page.getByRole('dialog'), '确认添加').click();
  const { params } = await receipt(calls, 'conversations.members.add', since);
  assert.equal(params.conversationId, info.group);
  assert.equal(params.member, 'org/' + info.org + '/user:' + info.nameB);
}

async function exchange(from, to, info) {
  const text = token();
  const { params, result } = await submit(from, text, 'conversations.post');
  assert.equal(params.conversationId, info.group);
  assert.deepEqual(params.mentions ?? [], []);
  const received = bubble(to.page, result.messageId);
  await received.waitFor({ timeout: 30_000 });
  assert.equal((await received.innerText()).trim(), text);
  assert.equal(await messages(to.page).filter({ hasText: text }).count(), 1);
  return result.messageId;
}

async function exercise({ step, probe, combine }, { views: [recipient, sender], info, control }) {
  const { page } = recipient;
  const recent = page.getByRole('navigation', { name: '最近对话' })
    .locator('[data-conversation-id]').filter({ hasText: info.nameB });
  info.bodyB = '每周同步 ' + token();
  info.bodyA = '收到 ' + token();
  await group(recipient, info);
  assert.equal(await recent.count(), 0);
  await input(page).fill(draft);
  const document = await page.evaluateHandle(() => window.document);
  const id = await step('action', async () => {
    const panel = await roster(sender, info, 'A');
    await button(panel, '给 ' + info.nameA + ' 发消息').click();
    const sent = await send(sender, info, 'B');
    assert.equal(writes(sender).length, 1);
    return sent;
  });
  const appeared = await probe('no-refresh', async () => {
    await recent.waitFor({ timeout: 30_000 });
    assert.equal(await recent.count(), 1);
    assert.ok(await document.evaluate(node => node === window.document));
  });
  await probe('draft', async () => {
    assert.equal(await draftValue(page), draft);
    await button(chatPage(page), '打开对象面板').filter({ hasText: '每周同步' }).waitFor();
    assert.equal(await messages(page).filter({ hasText: info.bodyB }).count(), 0);
  });
  const receipts = { groupId: info.group, direct: [], group: [] };
  const arrived = await probe('roundtrip', async () => {
    if (!appeared) {
      await page.reload({ waitUntil: 'domcontentloaded' });
      await recent.waitFor({ timeout: 30_000 });
    }
    assert.equal(await recent.count(), 1);
    await recent.getByRole('button').first().click();
    receipts.directId = await receive(recipient, info, 'A', id);
    const response = await send(recipient, info, 'A');
    await receive(sender, info, 'B', response);
    receipts.direct.push(id, response);
    assert.equal(writes(sender).length, 1);
    assert.equal(writes(recipient).length, 1);
    await group(recipient, info);
    if (appeared) assert.equal(await draftValue(page), draft);
  });
  combine('outcome', 'no-refresh', 'draft', 'roundtrip');
  if (arrived) {
    const original = await sender.page.evaluateHandle(() => window.document);
    const added = await probe('add-member', async () => {
      assert.equal(await recentConversation(sender.page, info.group).count(), 0);
      await invite(recipient, info);
    });
    if (added) await probe('group-exchange', async () => {
      await recentConversation(sender.page, info.group).first().waitFor({ timeout: 30_000 });
      assert.ok(await original.evaluate(node => node === window.document));
      await group(sender, info);
      receipts.group.push(await exchange(sender, recipient, info));
      receipts.group.push(await exchange(recipient, sender, info));
    });
  }
  let contact;
  const ready = await probe('recovery', async () => {
    const original = await roster(recipient, info, 'B');
    contact = button(original, '给 ' + info.nameB + ' 发消息');
    await contact.waitFor();
  });
  if (!ready) return;
  const checkRoster = async () => {
    const since = recipient.calls.length;
    await page.reload({ waitUntil: 'domcontentloaded' });
    await openOrganisation(page, 'members');
    const list = page.locator('[data-org-section="members"] ul.org-overview__list');
    const { result, params } = await receipt(recipient.calls, 'orgfs.members', since, true);
    assert.equal('group-' + params.spaceId, info.org);
    await list.getByText(info.nameA, { exact: true }).waitFor();
    const rows = list.locator(':scope > li');
    await waitFor(async () => await rows.count() === result.members.length, 'revoked roster');
    const match = rows.filter({ has: page.getByText(info.nameB, { exact: true }) });
    verifyRoster(info, result.members, {
      rows: await match.count(),
      hints: await match.getByText('成员身份尚未核验，暂时无法私聊', { exact: true }).count(),
      actions: await button(list, '给 ' + info.nameB + ' 发消息').count(),
    });
  };
  await checkRevocation({ probe, combine }, receipts, {
    control, writes: () => writes(recipient).length, check: id => attempt(page, contact, id), checkRoster,
  });
}

await run({
  'F07.03': async evidence => {
    await fixture('direct', data => exercise(evidence, data));
    await evidence.step('roster', () => fixture('direct', async ({ views: [recipient, sender], info }) => {
      const panel = await roster(sender, info, 'A');
      await panel.getByRole('textbox', { name: /账号|搜索/ })
        .or(panel.getByRole('searchbox')).fill(info.nameA);
      const entry = panel.getByText(info.nameA, { exact: true });
      await entry.click();
      const profile = sender.page.getByRole('dialog').filter({ hasText: info.nameA });
      await profile.getByText('首轮验收组织').waitFor();
      await button(profile, '发消息').click();
      info.bodyB = '每周同步 ' + token();
      await send(sender, info, 'B');
      assert.equal(writes(sender).length, 1);
      assert.equal(writes(recipient).length, 0);
    }));
  },
});
