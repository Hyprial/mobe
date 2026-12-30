import assert from 'node:assert/strict';
import { chatPage, recentConversation } from '../support/browser.mjs';
import { delay, waitFor } from '../support/home.mjs';
import { ask, entries, reselectAndCheck, turnsFor, verifyPlainText } from './support/replies.mjs';
import { bubble, button, group, ids, input, submit, token } from './support/chat.mjs';
import { receipt, run } from './support/runtime.mjs';
import { fixture } from './support/fixture-3178.mjs';

const first = '按顺序编号，只回答编号和名称：松果、铅笔';
const normal = '1. 松果\n2. 铅笔';
const reverse = '1. 铅笔\n2. 松果';
const empty = '请提供两件物品';

function exercise(body) {
  return evidence => fixture('questions', async ({ info, views: [owner, member], control }) => {
    await group(member, info);
    const a = { ...info, sender: info.uidB };
    const b = { ...info, sender: info.uidA };
    await body({ ...evidence, a, b, member, owner, control });
  });
}

const drinks = '按顺序编号，只回答编号和名称：红茶、咖啡';
const numbered = '1. 红茶\n2. 咖啡';
const reversed = '1. 咖啡\n2. 红茶';

async function reverseOrder({ a, b, member, owner }) {
  await group(owner, b);
  await ask(owner, b, drinks, numbered);
  await ask(member, a, first, normal);
  const failures = [];
  for (const [view, who, expected] of [[owner, b, reversed], [member, a, reverse]]) {
    try {
      await ask(view, who, '倒序', expected);
    } catch (error) {
      failures.push(error);
    }
  }
  assert.equal(failures.length, 0);
}

async function membership({ probe }, { views: [owner, member], info, control }) {
  const { page } = member;
  const who = { ...info, sender: info.uidB };
  const recent = recentConversation(page, info.group);
  const post = async () => {
    const { result, params } = await submit(owner, token(), 'conversations.post');
    assert.equal(params.conversationId, info.group);
    return result.messageId;
  };
  await group(owner, info);
  const one = await post();
  assert.equal(await recent.count(), 0);
  await control('add');
  await group(member, info);
  const two = await post();
  await bubble(page, two).waitFor({ timeout: 45_000 });
  assert.ok(!(await ids(page)).includes(one));
  const previous = await ask(member, who, first, normal);
  const prior = [one, ...await ids(page)];
  assert.ok(prior.includes(previous) && prior.includes(two));
  await control('remove');
  await recent.first().waitFor({ state: 'detached', timeout: 45_000 });
  const three = await post();
  const since = member.calls.length;
  await control('add');
  await recent.first().waitFor({ timeout: 45_000 });
  await group(member, info);
  const four = await post();
  const visible = await ids(page);
  const read = () => entries(member.calls.slice(since), info.group);
  await probe('membership-history', async () => {
    await bubble(page, four).waitFor({ timeout: 45_000 });
    await waitFor(() => read().some(e => e.messageId === four), 'new membership history');
    for (const id of [...prior, three]) {
      assert.ok(!visible.includes(id) && !(await ids(page)).includes(id));
      assert.ok(!read().some(e => e.messageId === id));
    }
  });
  await probe('rejoin', () => ask(member, who, '倒序', empty, [previous], control));
}

await run({
  G12: exercise(async ({ step, probe, a, member, control }) => {
    await step('action', () => input(member.page).waitFor());
    const id = await step('agent', () => ask(member, a, first, normal));
    await step('outcome', async () => assert.ok(id));
    await step('plain-text', async () => {
      const requests = await control('requests');
      const { params, result } = await submit(member, '@Code 请编号：买菜、还书', 'conversations.post');
      assert.equal(params.conversationId, a.group);
      assert.deepEqual(params.mentions ?? [], []);
      await delay(2500);
      assert.equal(await control('requests'), requests);
      const check = async () => verifyPlainText(result.messageId,
        await turnsFor(control, a.group, result.messageId), entries(member.calls, a.group));
      await reselectAndCheck({ probe }, check, () => ask(member, a, first, normal, [id], control));
    });
  }),
  G13: exercise(async ({ step, a, member }) => {
    const old = await step('action', () => ask(member, a, first, normal));
    const fresh = await step('fresh', () =>
      ask(member, a, '倒序', reverse, [old]));
    await step('outcome', async () => assert.notEqual(old, fresh));
    await step('recovery', () => ask(member, a, first, normal, [old, fresh]));
  }),
  'F28.02': async evidence => {
    const { step, probe, combine } = evidence;
    await exercise(async ({ a, b, member, owner, control }) => {
      const { page } = member;
      await step('action', async () => {
        await ask(member, a, first, normal);
        await group(owner, b);
        await ask(owner, b, drinks, numbered);
      });
      await probe('member', () => ask(member, a, '倒序', reverse));
      await probe('owner', () => ask(owner, b, '倒序', reversed));
      await probe('new-topic', async () => {
        const since = owner.calls.length;
        await button(chatPage(owner.page), '在 每周同步 新建对话').click();
        const dialog = owner.page.getByRole('dialog', { name: '新建群内对话' });
        const title = token();
        await dialog.getByRole('textbox', { name: '对话标题' }).fill(title);
        await button(dialog, '创建对话').click();
        const { result } = await receipt(owner.calls, 'conversations.group.create', since);
        assert.equal(result.groupId, a.group);
        assert.ok(result.conversationId && result.conversationId !== a.group);
        await group(member, a);
        await page.getByRole('tab', { name: title }).click();
        await page.getByRole('tab', { name: title, selected: true }).waitFor();
        assert.equal(await input(page).evaluate(el => el.value ?? el.textContent), '');
        await ask(member, { ...a, group: result.conversationId }, '倒序', empty, [], control);
      });
    })(evidence);
    await probe('reverse-order', () => exercise(reverseOrder)(evidence));
    combine('outcome', 'member', 'owner', 'reverse-order');
    await fixture('membership', data => membership(evidence, data));
    combine('recovery', 'new-topic', 'membership-history', 'rejoin');
  },
});
