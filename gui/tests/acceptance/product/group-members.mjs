/**
 * Product #3177. Exercise only real group views. The Python fixture independently
 * reads back the member set, denied writes and history on both daemons.
 */
import { rejoinViews } from './group-rejoin.mjs';
import { runReceipts } from './group-receipts.mjs';
import { departureViews } from './group-departure.mjs';
import { observeCreation } from './group-create-checks.mjs';
import { verifyOldWindow, withoutGroup } from './group-old-window.mjs';
import assert from 'node:assert/strict';
import { launchBrowser, openContacts, openFromPlus } from '../support/browser.mjs';

let payload = '';
for await (const chunk of process.stdin) payload += chunk;
const { urls, names, title, group, org, cases, rejoin } = JSON.parse(payload);
const [, member] = names;
const checks = {};
const button = (within, name) => within.getByRole('button', { name, exact: true });
const chat = page => page.locator('section[data-page="chat"]');
const panel = page => page.locator('aside.ui-object-panel');
const recent = page => page.getByRole('navigation', { name: '最近对话' }).locator(`[data-conversation-id="${group}"]`);
const target = page => panel(page).getByRole('checkbox', { name: member, exact: true });
const roster = page => panel(page).getByRole('list', { name: '群聊成员', exact: true });
const writes = [];
const newGroupWrites = [];
let creating = false;
const facts = { checks };

async function verify(code, part, action) {
  try {
    await action();
    (checks[code] ??= {})[part] = 'PASS';
  } catch (error) {
    if (error.name === 'TimeoutError' || error.code === 'ERR_ASSERTION') {
      (checks[code] ??= {})[part] = 'FAIL';
    }
    throw error;
  }
}

async function open(browser, url) {
  const origin = new URL(url).origin;
  const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
  page.setDefaultTimeout(12_000);
  page.setDefaultNavigationTimeout(45_000);
  await page.route('**/*', route => {
    const next = new URL(route.request().url());
    return next.origin === origin || ['blob:', 'data:'].includes(next.protocol) ? route.continue() : route.abort();
  });
  page.on('request', request => {
    const match = /\/daemon\/request\/conversations\.members\.(add|remove)$/.exec(request.url());
    if (match) {
      const body = request.postDataJSON();
      if (creating && body.conversationId !== group) {
        newGroupWrites.push([match[1], body.conversationId, body.member]);
        return;
      }
      writes.push(match[1]);
      if (match[1] === 'remove') facts.removalKey = body.idempotencyKey;
    }
  });
  await page.goto(url, { waitUntil: 'domcontentloaded' });
  await page.locator('.app-frame').waitFor();
  await button(page.locator('.app-sidebar'), '当前组织，点击切换').click();
  const menu = page.getByRole('group', { name: '切换组织' });
  const choice = menu.locator(`[data-org="${org}"]`).getByRole('button').first();
  if (await choice.getAttribute('aria-current') === 'true') await page.keyboard.press('Escape');
  else await choice.click();
  await menu.waitFor({ state: 'hidden' });
  return page;
}

async function closePanel(page) {
  if (!await panel(page).count()) return;
  await button(panel(page), '关闭面板').click();
  await panel(page).waitFor({ state: 'hidden' });
}

async function openGroup(page, count) {
  await page.bringToFront();
  await recent(page).getByRole('button').first().click({ timeout: 65_000 });
  await button(chat(page), '打开对象面板').filter({ hasText: title }).waitFor();
  await members(page, count);
}

async function members(page, count) {
  if (!await panel(page).count()) await button(chat(page), '打开对象面板').click();
  await panel(page).getByText(`${count} 位成员`, { exact: true }).waitFor({ timeout: 25_000 });
  assert.equal(await roster(page).locator(':scope > li').count(), count);
  for (const name of [names[0], 'Code', ...(count === 3 ? [member] : [])]) {
    await roster(page).getByText(name, { exact: true }).waitFor();
  }
}

async function manage(page) {
  if (await button(panel(page), '管理成员').count()) await button(panel(page), '管理成员').click();
}

async function selection(page) {
  await manage(page);
  await button(panel(page), '＋ 添加成员').click();
  await panel(page).getByRole('searchbox').fill(member);
  await target(page).check();
  assert.equal(await panel(page).getByRole('checkbox', { checked: true }).count(), 1);
}

async function confirm(page) {
  await button(panel(page), '下一步').click();
  const dialog = page.getByRole('dialog');
  await dialog.getByText(title).first().waitFor();
  await dialog.getByText('@' + member, { exact: true }).waitFor();
  return dialog;
}

async function create(page) {
  creating = true;
  const audit = observeCreation(page);
  try {
    await createWithMember(page, audit);
  } finally {
    audit.stop();
    creating = false;
  }
}

async function createWithMember(page, audit) {
  const created = '新建协作群';
  await closePanel(page);
  const form = page.locator('[data-page="group-new"]');
  const name = form.getByRole('textbox', { name: '群聊名称' });
  const search = form.getByRole('searchbox');
  const selected = form.getByLabel('已选成员');
  async function checkOrganization() {
    await button(page.locator('.app-sidebar'), '当前组织，点击切换').click();
    const menu = page.getByRole('group', { name: '切换组织' });
    const current = menu.locator('[data-org="' + org + '"]').getByRole('button').first();
    assert.equal(await current.getAttribute('aria-current'), 'true');
    await page.keyboard.press('Escape');
    await menu.waitFor({ state: 'hidden' });
  }
  async function chooseMember() {
    await search.fill(member);
    const person = form.locator('[data-candidate-id="user:' + member + '"]');
    await person.getByRole('checkbox').or(person.getByRole('switch')).click();
    await selected.getByText('已选 1 位', { exact: true }).waitFor();
  }
  await verify('G01', 'recovery', async () => {
    await openFromPlus(page, '新建群聊', 'group-new');
    await name.fill('取消此次建群');
    const submit = button(form, '创建群聊');
    if (await submit.isEnabled()) {
      await submit.click();
      await page.getByText('至少选择一位成员', { exact: true }).waitFor();
    }
    assert.equal(await name.inputValue(), '取消此次建群');
    audit.noWrites();
    await search.fill('Code');
    const local = form.getByRole('switch', { name: /^Code(?: · Agent)?$/ });
    await local.click();
    await selected.getByText('已选 1 位', { exact: true }).waitFor();
    await name.fill('');
    if (await submit.isEnabled()) {
      await submit.click();
      await page.getByText('先给群聊起个名字', { exact: true }).waitFor();
    }
    assert.equal(await name.inputValue(), '');
    assert.equal(await local.isChecked(), true);
    await name.fill('取消此次建群');
    audit.noWrites();
    await button(form, '取消').click();
    await form.waitFor({ state: 'hidden' });
    await openFromPlus(page, '新建群聊', 'group-new');
    assert.equal(await name.inputValue(), '');
    await selected.getByText('已选 0 位', { exact: true }).waitFor();
    audit.noWrites();
  });
  await verify('G01', 'action', async () => {
    await checkOrganization();
    await name.fill(created);
    await chooseMember();
    await search.fill('Code');
    await selected.getByText('已选 1 位', { exact: true }).waitFor();
    assert.equal(await button(form, '创建群聊').isEnabled(), true);
    audit.confirm();
    await Promise.all([
      page.waitForRequest(/\/daemon\/request\/conversations\.create$/),
      button(form, '创建群聊').click(),
    ]);
  });
  await verify('G01', 'outcome', async () => {
    await chat(page).getByRole('heading', { name: created, exact: true }).waitFor({ state: 'attached' });
    await checkOrganization();
    await button(chat(page), '打开对象面板').filter({ hasText: created }).click();
    for (const account of names) await roster(page).getByText(account, { exact: true }).waitFor();
    assert.equal(await roster(page).locator(':scope > li').count(), 2);
    await button(panel(page), '管理成员').waitFor();
    assert.equal(newGroupWrites.length, 1);
    const current = page.getByRole('navigation', { name: '最近对话' })
      .locator('li[data-conversation-id]:has(> button[aria-current="true"])');
    await current.first().waitFor();
    assert.equal(await current.count(), 1);
    const opened = await current.getAttribute('data-conversation-id');
    facts.createdGroup = await audit.verify({ group, org, names, title: created, opened });
  });
}

async function selectPerson(page) {
  await openGroup(page, 2);
  await manage(page);
  await button(panel(page), '＋ 添加成员').click();
  const search = panel(page).getByRole('searchbox');
  const person = panel(page).getByRole('checkbox', { name: member + ' @' + member, exact: true });
  const agent = panel(page).getByRole('checkbox', { name: member, exact: true });
  await verify('G04', 'action', async () => {
    await search.fill(member);
    await agent.waitFor();
    await person.check();
    assert.equal(await agent.isChecked(), false);
  });
  await verify('G04', 'outcome', async () => {
    await search.fill(names[0]);
    await person.waitFor({ state: 'hidden' });
    await panel(page).getByLabel('已选成员').getByText('已选 1 位', { exact: true }).waitFor();
    await search.fill('@' + member);
    await person.waitFor();
    assert.ok(await person.isChecked());
    await search.fill(member);
    assert.equal(await agent.isChecked(), false);
  });
  await verify('G04', 'recovery', async () => {
    await person.uncheck();
    assert.ok(await button(panel(page), '下一步').isDisabled());
    await person.check();
    await button(await confirm(page), '取消').click();
    assert.deepEqual(writes, []);
  });
}

async function addition(a, b) {
  let reloads = 0;
  b.on('load', () => { reloads += 1; });
  await openGroup(a, 2);
  await verify('G05', 'action', async () => {
    await selection(a);
    await button(await confirm(a), '取消').click();
    await a.getByRole('dialog').waitFor({ state: 'hidden' });
  });
  await verify('G05', 'outcome', async () => {
    await panel(a).getByText('2 位成员', { exact: true }).waitFor();
    assert.equal(await recent(b).count(), 0);
    assert.deepEqual(writes, []);
    facts.cancelToManage = await button(panel(a), '＋ 添加成员').isVisible();
    assert.ok(facts.cancelToManage);
  }).catch(error => { if (checks.G05?.outcome !== 'FAIL') throw error; });
  await verify('G05', 'recovery', async () => {
    if (!await target(a).count()) await selection(a);
    else if (!await target(a).isChecked()) await target(a).check();
    await confirm(a);
    assert.deepEqual(writes, []);
  });
  await verify('G06', 'recovery', async () => {
    await a.reload({ waitUntil: 'domcontentloaded' });
    await a.locator('.app-frame').waitFor();
    assert.equal(await button(a.getByRole('dialog'), '确认添加').count(), 0);
    assert.deepEqual(writes, []);
    await openGroup(a, 2);
    await selection(a);
    await confirm(a);
  });
  await verify('G06', 'action', async () => {
    await button(a.getByRole('dialog'), '确认添加').click();
    await members(a, 3);
    assert.deepEqual(writes, ['add']);
  });
  if (cases.G08) {
    await verify('G08', 'action', async () => {
      await recent(b).waitFor({ timeout: 65_000 });
      assert.equal(reloads, 0);
    });
  }
  await verify('G06', 'outcome', () => openGroup(b, 3));
  if (cases.G08) {
    await verify('G08', 'outcome', async () => {
      await members(a, 3);
      await members(b, 3);
      assert.equal(await panel(b).getByRole('button', { name: /管理成员|添加成员|移除/ }).count(), 0);
    });
    await verify('G08', 'recovery', async () => {
      await closePanel(b);
      await members(b, 3);
      assert.equal(await panel(b).getByRole('button', { name: /管理成员|添加成员|移除/ }).count(), 0);
      assert.deepEqual(writes, ['add']);
      assert.equal(reloads, 0);
    });
  }
  await verify('G09', 'action', async () => {
    assert.equal(await panel(b).getByRole('button', { name: /管理成员|添加成员|移除/ }).count(), 0);
    await closePanel(b);
    await members(b, 3);
    assert.equal(await panel(b).getByRole('button', { name: /管理成员|添加成员|移除/ }).count(), 0);
    await manage(a);
    await button(panel(a), '＋ 添加成员').waitFor();
  });
  await closePanel(b);
  await closePanel(a);
  await members(a, 3);
  await manage(a);
  await verify('G07', 'action', async () => {
    await button(panel(a), '＋ 添加成员').click();
    const empty = panel(a).getByText(/所有成员都已在群里|当前没有可选成员/);
    await empty.or(panel(a).getByRole('searchbox')).first().waitFor();
    if (await panel(a).getByRole('searchbox').count()) {
      await panel(a).getByRole('searchbox').fill(member);
      await button(panel(a), '重新读取组织成员').waitFor();
      const choices = panel(a).getByRole('list', { name: '待添加成员' });
      await panel(a).getByText('没有匹配的成员').or(choices).or(empty).first().waitFor();
      const people = choices.locator(':scope > li').filter({ has: a.getByText(member, { exact: true }) });
      assert.equal(await people.getByRole('checkbox', { disabled: false }).count(), 0);
      assert.equal(await button(panel(a), '下一步').isEnabled(), false);
    }
    assert.ok(!await target(a).count() || await target(a).isDisabled());
    assert.deepEqual(writes, ['add']);
  }).catch(error => { if (checks.G07?.action !== 'FAIL') throw error; });
  await closePanel(a);
  await verify('G07', 'outcome', async () => {
    await members(a, 3);
    await members(b, 3);
    await closePanel(b);
    assert.deepEqual(writes, ['add']);
  });
  await verify('G07', 'recovery', async () => {
    await a.reload({ waitUntil: 'domcontentloaded' });
    await openGroup(a, 3);
    assert.deepEqual(writes, ['add']);
  });
}

async function removal(a, b) {
  const remove = async () => {
    await manage(a);
    await button(panel(a), '移除 ' + member).click();
    const dialog = a.getByRole('dialog');
    await dialog.getByText(title).first().waitFor();
    await dialog.getByText('@' + member, { exact: true }).waitFor();
    await dialog.getByText('移除后无法在本群发言，仍保留组织成员身份。', { exact: true }).waitFor();
    return dialog;
  };
  await verify('G19', 'action', async () => {
    await remove();
    assert.deepEqual(writes, ['add']);
  });
  await verify('G19', 'outcome', async () => {
    await panel(a).getByText('3 位成员', { exact: true }).waitFor();
    assert.equal(await button(panel(a), '移除 ' + names[0]).count(), 0);
  });
  await verify('G20', 'action', async () => {
    await button(a.getByRole('dialog'), '取消').click();
    await a.getByRole('dialog').waitFor({ state: 'hidden' });
    await members(a, 3);
    await members(b, 3);
    await closePanel(b);
    assert.deepEqual(writes, ['add']);
  });
  const box = chat(b).getByRole('textbox', { name: '发消息', exact: true });
  await verify('G20', 'outcome', async () => {
    await b.bringToFront();
    await box.fill('取消后可发言');
    await button(chat(b), '发送').click();
    await chat(a).locator('[data-message-id]').filter({ hasText: '取消后可发言' }).first().waitFor({ timeout: 45_000 });
  });
  await verify('G20', 'recovery', async () => {
    await members(b, 3);
    await closePanel(b);
    assert.deepEqual(writes, ['add']);
  });
  await verify('G19', 'recovery', async () => {
    await a.bringToFront();
    await remove();
    assert.deepEqual(writes, ['add']);
  });
  await box.fill('旧窗口草稿');
  await b.context().setOffline(true);
  await verify('G21', 'action', async () => {
    await button(a.getByRole('dialog'), '确认移除').click();
    await members(a, 2);
    assert.deepEqual(writes, ['add', 'remove']);
  });
  await verify('G25', 'action', async () => {
    const send = button(chat(b), '发送');
    if (await box.isVisible() && await box.isEditable() && await send.isVisible() && await send.isEnabled()) await send.click();
    await b.context().setOffline(false);
    await b.bringToFront();
    await verifyOldWindow(b, box, group);
  }).catch(error => { if (checks.G25?.action !== 'FAIL') throw error; });
  await b.context().setOffline(false);
  await verify('G25', 'recovery', async () => {
    await b.reload({ waitUntil: 'domcontentloaded' });
    await b.locator('.app-frame').waitFor();
    await openContacts(b);
    const people = b.locator('[data-contacts-group="members"]');
    await button(people, '给 ' + names[0] + ' 发消息').click();
    await box.waitFor();
    assert.equal(await box.inputValue(), '');
    await box.fill('移除后仅私聊');
    await button(chat(b), '发送').click();
    await chat(b).locator('[data-message-id]').filter({ hasText: '移除后仅私聊' }).first().waitFor();
    await withoutGroup(b, group).waitFor();
  });
}

const browser = await launchBrowser();
try {
  const a = await open(browser, urls[0]);
  const b = await open(browser, urls[1]);
  if (rejoin) {
    try {
      await rejoinViews(a, b, { rejoin, group, names, org, openGroup, closePanel, chat, button, facts });
    } catch (error) {
      facts.rejoinError = error.name;
    }
  } else if (cases.G10?.receipt || cases.G24?.receipt) {
    try {
      await runReceipts({
        a, b, cases, group, title, org, names, facts, verify, openGroup, members, selection,
        confirm, closePanel, manage, button, chat, panel,
      });
    } catch (error) {
      facts.receiptError = error.name;
    }
  } else if (cases.G04 && Object.keys(cases).length === 1) {
    await selectPerson(a).catch(error => { facts.selectionError = error.name; });
  } else if (cases.G26 || cases.G27 || cases.G28) {
    try {
      await departureViews(a, b, {
        cases, browser, urls, open, openGroup, members, closePanel, verify, title, org, group, names,
        button, chat, panel, roster, withoutGroup: page => withoutGroup(page, group), facts,
      });
    } catch (error) {
      facts.departureError = error.name;
    }
  } else if (Object.keys(cases).some(code => code !== 'G01')) {
    try {
      await addition(a, b);
    } catch (error) {
      facts.addError = error.name;
    }
    try {
      if (facts.addError && checks.G06?.outcome === 'PASS') {
        await closePanel(a);
        await openGroup(a, 3);
        await closePanel(b);
      }
      if (checks.G06?.outcome === 'PASS') await removal(a, b);
    } catch (error) {
      facts.removeError = error.name;
    } finally {
      await b.context().setOffline(false);
    }
  }
  if (cases.G01) await create(a).catch(error => { facts.createError = error.name; });
} finally {
  await browser.close();
}
facts.writes = writes;
process.stdout.write(JSON.stringify(facts));
