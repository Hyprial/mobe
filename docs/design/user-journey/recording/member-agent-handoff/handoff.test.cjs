const fs = require("node:fs"),
  path = require("node:path"),
  assert = require("node:assert/strict");
const { pathToFileURL } = require("node:url");
const { chromium } = require(
  require.resolve("playwright", {
    paths: [__dirname, path.resolve(__dirname, "../withdraw-post")],
  }),
);
const source = path.join(__dirname, "preview.html"),
  url = pathToFileURL(source).href;
const snapshot = (p) =>
  p.evaluate(() => JSON.parse(JSON.stringify(HandoffDemo.snapshot())));
async function side(p) {
  const add = p.getByRole("button", { name: "新建", exact: true });
  if (!(await add.isVisible()))
    await p.getByRole("button", { name: "返回", exact: true }).click();
}
async function closeDetail(p) {
  await p.getByRole("button", { name: "返回对话", exact: true }).click();
}
async function memberPicker(p) {
  await p.getByRole("button", { name: "打开对象面板", exact: true }).click();
  await p.getByRole("button", { name: "＋ 添加成员", exact: true }).click();
}
async function members(p) {
  await memberPicker(p);
  await p
    .getByRole("button", { name: "群成员与 Agent 申请", exact: true })
    .click();
}
async function pickMembers(p, names) {
  await memberPicker(p);
  for (const name of names)
    await p.getByRole("checkbox", { name, exact: true }).check();
  await p.getByRole("button", { name: "确定", exact: true }).click();
}
async function send(p, text) {
  await p.locator('input[aria-label="发消息"]').fill(text);
  await p.locator('input[aria-label="发消息"]').press("Enter");
}
async function creationCases(browser, width) {
  const ctx = await browser.newContext({
    viewport: { width, height: 900 },
    isMobile: width === 390,
    hasTouch: width === 390,
  });
  await ctx.route(/^https?:/, (r) => r.abort());
  const p = await ctx.newPage();
  p.setDefaultTimeout(5000);
  await p.goto(url + "?viewer=alice", { waitUntil: "domcontentloaded" });
  await side(p);
  await p.getByRole("button", { name: "新建", exact: true }).click();
  await p.getByRole("button", { name: "新建群聊", exact: true }).click();
  await p.getByLabel("群聊名称").fill("无 Research 的评审");
  assert.equal(
    await p.getByRole("checkbox", { name: "小周", exact: true }).isDisabled(),
    true,
  );
  assert.equal(await p.getByText("已选 0 位", { exact: true }).count(), 1);
  await p
    .locator(".j-person")
    .filter({ has: p.getByText("Research", { exact: true }) })
    .click();
  assert.equal(
    await p
      .getByRole("checkbox", { name: "Research · Alice 的 Agent", exact: true })
      .isChecked(),
    true,
  );
  await p.getByRole("button", { name: "移除 Research", exact: true }).click();
  const candidateBox = await p.locator(".j-candidates").boundingBox(),
    selectedBox = await p.locator(".j-selected").boundingBox();
  assert.ok(
    width === 390
      ? selectedBox.y < candidateBox.y
      : selectedBox.x > candidateBox.x,
  );
  assert.ok(
    await p.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
  );
  await p.getByLabel("搜索联系人或 Agent").fill("Research");
  await p
    .getByRole("checkbox", { name: "Research · Alice 的 Agent", exact: true })
    .focus();
  await p.keyboard.press("Space");
  await p.getByLabel("搜索联系人或 Agent").fill("mobe");
  await p
    .getByRole("checkbox", { name: "mobe · Alice 的 Agent", exact: true })
    .check();
  assert.equal(await p.getByText("已选 2 位", { exact: true }).count(), 1);
  await p.getByLabel("搜索联系人或 Agent").fill("没有这个名字");
  assert.equal(
    await p.getByText("没有匹配的联系人或 Agent。", { exact: true }).count(),
    1,
  );
  assert.equal(await p.getByText("已选 2 位", { exact: true }).count(), 1);
  await p.getByRole("button", { name: "移除 Research", exact: true }).click();
  assert.equal((await snapshot(p)).members.length, 0);
  await p.getByRole("button", { name: "取消", exact: true }).click();
  await side(p);
  await p.getByRole("button", { name: "新建", exact: true }).click();
  await p.getByRole("button", { name: "新建群聊", exact: true }).click();
  assert.equal(await p.getByText("已选 0 位", { exact: true }).count(), 1);
  assert.equal(await p.getByLabel("搜索联系人或 Agent").inputValue(), "");
  assert.equal(await p.getByLabel("群聊名称").inputValue(), "设计评审群");
  await p.getByLabel("群聊名称").fill("无 Research 的评审");
  await p
    .getByRole("checkbox", { name: "mobe · Alice 的 Agent", exact: true })
    .check();

  const research = p.getByRole("checkbox", {
    name: "Research · Alice 的 Agent",
    exact: true,
  });
  assert.equal(await research.isChecked(), false, "新建群默认不选成员");

  if (process.env.HANDOFF_EVIDENCE_DIR) {
    fs.mkdirSync(process.env.HANDOFF_EVIDENCE_DIR, { recursive: true });
    await p.screenshot({
      path: path.join(
        process.env.HANDOFF_EVIDENCE_DIR,
        "picker-" + width + ".png",
      ),
      timeout: 15000,
    });
  }
  await p.getByRole("button", { name: "先创建组织", exact: true }).click();
  await p.getByRole("dialog").locator("input").fill("Acme");
  await p
    .getByRole("dialog")
    .getByRole("button", { name: "创建组织", exact: true })
    .click();
  assert.equal(
    await p.getByLabel("群聊名称").inputValue(),
    "无 Research 的评审",
  );
  assert.equal(await research.isChecked(), false);
  assert.equal(
    await p
      .getByRole("button", { name: "邀请小周加入组织", exact: true })
      .count(),
    0,
  );
  assert.equal((await snapshot(p)).members.length, 0);
  await p.reload({ waitUntil: "domcontentloaded" });
  await side(p);
  await p.getByRole("button", { name: "新建", exact: true }).click();
  await p.getByRole("button", { name: "新建群聊", exact: true }).click();
  assert.equal(
    await p.getByLabel("群聊名称").inputValue(),
    "无 Research 的评审",
  );
  assert.equal(await research.isChecked(), false);
  await p.getByRole("button", { name: "创建群聊", exact: true }).click();
  let data = await snapshot(p);
  assert.deepEqual(data.members, ["alice", "mobe"]);
  const gid = data.group.id;
  await send(p, "@Research 小团队怎么设计 memory？");
  await p.waitForTimeout(300);
  assert.equal(
    (await snapshot(p)).messages.length,
    0,
    "未入群Research不得回答",
  );
  await pickMembers(p, ["Research · Alice 的 Agent"]);
  await send(p, "@Research 小团队怎么设计 memory？");
  assert.equal(
    (await snapshot(p)).messages.filter((m) => m.author === "research").length,
    1,
  );
  await side(p);
  await p.getByRole("button", { name: "新建", exact: true }).click();
  await p.getByRole("button", { name: "新建群聊", exact: true }).click();
  await p.getByRole("button", { name: "打开已有群聊", exact: true }).click();
  assert.equal((await snapshot(p)).group.id, gid);
  assert.equal((await snapshot(p)).messages.length, 2);
  await p.reload({ waitUntil: "domcontentloaded" });
  assert.equal((await snapshot(p)).group.id, gid);
  assert.equal(
    (await snapshot(p)).members.filter((x) => x === "research").length,
    1,
  );
  await ctx.close();
  const c2 = await browser.newContext({
    viewport: { width, height: 900 },
    isMobile: width === 390,
    hasTouch: width === 390,
  });
  await c2.route(/^https?:/, (r) => r.abort());
  const a = await c2.newPage(),
    z = await c2.newPage();
  for (const q of [a, z]) q.setDefaultTimeout(5000);
  await a.goto(url + "?viewer=alice", { waitUntil: "domcontentloaded" });
  await side(a);
  await a.getByRole("button", { name: "加入 / 创建组织", exact: true }).click();
  await a.getByRole("dialog").locator("input").fill("Acme");
  await a
    .getByRole("dialog")
    .getByRole("button", { name: "创建组织", exact: true })
    .click();
  await side(a);
  await a.getByRole("button", { name: "新建", exact: true }).click();
  await a.getByRole("button", { name: "邀请成员", exact: true }).click();
  const invite = await a.getByLabel("组织邀请链接").inputValue();
  await closeDetail(a);
  await z.goto(invite, { waitUntil: "domcontentloaded" });
  await side(z);
  await z.getByRole("button", { name: "加入 / 创建组织", exact: true }).click();
  await z
    .getByRole("dialog")
    .getByRole("button", { name: "加入", exact: true })
    .click();
  await z.getByRole("dialog").locator("input").fill(invite);
  await z
    .getByRole("dialog")
    .getByRole("button", { name: "加入组织", exact: true })
    .click();
  await side(a);
  await a.getByRole("button", { name: "新建", exact: true }).click();
  await a.getByRole("button", { name: "新建群聊", exact: true }).click();
  await a.getByRole("checkbox", { name: "小周", exact: true }).click();
  assert.equal(
    await a.getByRole("checkbox", { name: /Code/ }).isDisabled(),
    true,
  );
  await a.getByRole("button", { name: "创建群聊", exact: true }).click();
  assert.deepEqual((await snapshot(a)).members, ["alice", "zhou"]);
  await z.waitForFunction(() =>
    HandoffDemo.snapshot().members.includes("zhou"),
  );
  await a.reload({ waitUntil: "domcontentloaded" });
  assert.deepEqual((await snapshot(a)).members, ["alice", "zhou"]);
  await c2.close();
  console.log(JSON.stringify({ width, creationCases: "PASS" }));
}

async function rejectCode(p, text, button) {
  const before = (await snapshot(p)).messages.length;
  await p.locator('input[aria-label="发消息"]').fill(text);
  if (button)
    await p.getByRole("button", { name: "发送", exact: true }).click();
  else await p.locator('input[aria-label="发消息"]').press("Enter");
  await p.waitForTimeout(300);
  assert.equal(
    await p.locator('input[aria-label="发消息"]').inputValue(),
    text,
    "拒绝后保留原文",
  );
  assert.equal((await snapshot(p)).messages.length, before);
}

async function inGroupCases(browser, width) {
  const context = await browser.newContext({
    viewport: { width, height: width === 390 ? 844 : 900 },
    isMobile: width === 390,
    hasTouch: width === 390,
  });
  await context.route(/^https?:/, (r) => r.abort());
  const a = await context.newPage(),
    z = await context.newPage(),
    errors = [];
  for (const p of [a, z]) {
    p.setDefaultTimeout(5000);
    p.on("pageerror", (e) => errors.push(e.message));
  }
  await a.goto(url + "?viewer=alice", { waitUntil: "domcontentloaded" });
  await side(a);
  await a.getByRole("button", { name: "加入 / 创建组织", exact: true }).click();
  await a.getByRole("dialog").locator("input").fill("Acme");
  await a
    .getByRole("dialog")
    .getByRole("button", { name: "创建组织", exact: true })
    .click();
  await side(a);
  await a.getByRole("button", { name: "新建", exact: true }).click();
  await a.getByRole("button", { name: "新建群聊", exact: true }).click();
  await a
    .getByRole("checkbox", { name: "Research · Alice 的 Agent", exact: true })
    .check();
  await a.getByRole("button", { name: "创建群聊", exact: true }).click();
  await send(a, "原有讨论需要保留。");
  const original = await snapshot(a);
  await memberPicker(a);
  assert.equal(await a.getByLabel("群聊名称").count(), 0);
  assert.equal(
    await a.getByRole("button", { name: "先创建组织", exact: true }).count(),
    0,
  );
  assert.equal(
    await a.getByRole("button", { name: "添加小周到群", exact: true }).count(),
    0,
  );
  assert.equal(
    await a
      .getByRole("checkbox", { name: "Research · Alice 的 Agent", exact: true })
      .isDisabled(),
    true,
  );
  assert.equal(
    await a
      .getByRole("checkbox", { name: "Research · Alice 的 Agent", exact: true })
      .isChecked(),
    true,
  );
  assert.equal(
    await a.getByRole("checkbox", { name: "小周", exact: true }).isDisabled(),
    true,
  );
  assert.equal(
    await a
      .getByRole("checkbox", { name: "Code · 小周的 Agent", exact: true })
      .isDisabled(),
    true,
  );
  assert.ok(
    await a.getByText("已在群 · Alice 的 MacBook", { exact: true }).count(),
  );
  await a
    .locator(".j-person")
    .filter({ has: a.getByText("mobe", { exact: true }) })
    .click();
  assert.equal(await a.getByText("已选 1 位", { exact: true }).count(), 1);
  assert.deepEqual((await snapshot(a)).members, original.members);
  await a.getByRole("button", { name: "取消", exact: true }).click();
  await memberPicker(a);
  assert.equal(await a.getByText("已选 0 位", { exact: true }).count(), 1);
  await a.getByRole("button", { name: "取消", exact: true }).click();
  await side(a);
  await a.getByRole("button", { name: "新建", exact: true }).click();
  await a.getByRole("button", { name: "邀请成员", exact: true }).click();
  const invite = await a.getByLabel("组织邀请链接").inputValue();
  await closeDetail(a);
  const recent = () =>
    a
      .locator("aside.side")
      .getByRole("button", { includeHidden: true })
      .filter({ hasText: "小周" });
  assert.equal(await recent().count(), 0, "仅发邀请不能新增小周");
  await a.waitForTimeout(550);
  assert.equal(await recent().count(), 0);
  const groupDraft = "草稿：稍后继续确认评审安排。";
  await a.locator('input[aria-label="发消息"]').fill(groupDraft);
  const duplicate = await context.newPage();
  duplicate.setDefaultTimeout(5000);
  duplicate.on("pageerror", (e) => errors.push(e.message));
  await duplicate.goto(invite, { waitUntil: "domcontentloaded" });
  await side(duplicate);
  await duplicate
    .getByRole("button", { name: "加入 / 创建组织", exact: true })
    .click();
  await duplicate
    .getByRole("dialog")
    .getByRole("button", { name: "加入", exact: true })
    .click();
  await duplicate.getByRole("dialog").locator("input").fill(invite);
  await z.goto(invite, { waitUntil: "domcontentloaded" });
  await side(z);
  await z.getByRole("button", { name: "加入 / 创建组织", exact: true }).click();
  await z
    .getByRole("dialog")
    .getByRole("button", { name: "加入", exact: true })
    .click();
  await z.getByRole("dialog").locator("input").fill(invite);
  await z
    .getByRole("dialog")
    .getByRole("button", { name: "加入组织", exact: true })
    .click();
  await a.waitForFunction(() =>
    HandoffDemo.snapshot().orgMembers.includes("zhou"),
  );
  await a.waitForFunction(() =>
    Array.from(document.querySelectorAll("aside.side button")).some((b) =>
      b.innerText.includes("已加入 Acme"),
    ),
  );
  assert.equal(await recent().count(), 1);
  assert.equal(
    (await recent().innerText()).replace(/\s+/g, " ").trim(),
    "小周 已加入 Acme",
  );
  assert.equal(
    await a.locator('input[aria-label="发消息"]').inputValue(),
    groupDraft,
    "接受事件保留当前群草稿",
  );
  assert.ok(
    !(await snapshot(a)).members.includes("zhou"),
    "接受组织不能自动入群",
  );
  const arrivalId = (await snapshot(a)).orgArrivals.zhou.id;
  await duplicate
    .getByRole("dialog")
    .getByRole("button", { name: "加入组织", exact: true })
    .click();
  await a.waitForTimeout(120);
  assert.equal((await snapshot(a)).orgArrivals.zhou.id, arrivalId);
  assert.equal(await recent().count(), 1);
  await duplicate.close();
  if (process.env.HANDOFF_EVIDENCE_DIR) {
    await side(a);
    await a.screenshot({
      path: path.join(
        process.env.HANDOFF_EVIDENCE_DIR,
        "arrival-" + width + ".png",
      ),
      timeout: 15000,
    });
    if (width === 390)
      await a
        .getByRole("button", { name: /设计评审群/ })
        .first()
        .click();
  }
  await side(a);
  await recent().click();
  assert.equal(
    await a.locator('input[aria-label="发消息"]').inputValue(),
    "",
    "群草稿不得进入新私聊",
  );
  await send(a, "欢迎加入，先确认评审安排。");
  await a.waitForTimeout(150);
  assert.equal((await snapshot(a)).directMessages.length, 1);
  assert.deepEqual((await snapshot(a)).messages, original.messages);
  await z.waitForFunction(
    () => HandoffDemo.snapshot().directMessages?.length === 1,
  );
  await side(z);
  await z
    .locator("aside.side")
    .getByRole("button")
    .filter({ hasText: "Alice" })
    .click();
  assert.equal(
    await z
      .locator(".chat-msg")
      .getByText("欢迎加入，先确认评审安排。", { exact: true })
      .count(),
    1,
  );
  await send(z, "收到，我会在群里确认。");
  await a.waitForFunction(
    () => HandoffDemo.snapshot().directMessages?.length === 2,
  );
  assert.equal(
    await a
      .locator(".chat-msg")
      .getByText("收到，我会在群里确认。", { exact: true })
      .count(),
    1,
  );
  await side(a);
  await a
    .getByRole("button", { name: /设计评审群/ })
    .first()
    .click();
  assert.equal(
    await a.locator('input[aria-label="发消息"]').inputValue(),
    groupDraft,
  );
  await a.reload({ waitUntil: "domcontentloaded" });
  await side(a);
  assert.equal(await recent().count(), 1);
  assert.equal((await snapshot(a)).orgArrivals.zhou.id, arrivalId);
  assert.equal((await snapshot(a)).directMessages.length, 2);
  if (width === 390)
    await a
      .getByRole("button", { name: /设计评审群/ })
      .first()
      .click();
  if (
    !(await a
      .getByRole("button", { name: "打开对象面板", exact: true })
      .isVisible())
  )
    await a
      .getByRole("button", { name: /设计评审群/ })
      .first()
      .click();
  await memberPicker(a);
  await a.getByLabel("搜索联系人或 Agent").fill("小周");
  await a.getByRole("checkbox", { name: "小周", exact: true }).focus();
  await a.keyboard.press("Space");
  await a.getByLabel("搜索联系人或 Agent").fill("mobe");
  await a
    .getByRole("checkbox", { name: "mobe · Alice 的 Agent", exact: true })
    .check();
  await a.getByLabel("搜索联系人或 Agent").fill("无结果");
  assert.equal(await a.getByText("已选 2 位", { exact: true }).count(), 1);
  await a.getByRole("button", { name: "移除 小周", exact: true }).click();
  assert.equal(await a.getByText("已选 1 位", { exact: true }).count(), 1);
  await a.getByLabel("搜索联系人或 Agent").fill("小周");
  await a.getByRole("checkbox", { name: "小周", exact: true }).check();
  await a.getByLabel("搜索联系人或 Agent").fill("");
  assert.deepEqual((await snapshot(a)).members, original.members);
  const cb = await a.locator(".j-candidates").boundingBox(),
    sb = await a.locator(".j-selected").boundingBox();
  assert.ok(width === 390 ? sb.y < cb.y : sb.x > cb.x);
  assert.ok(
    await a.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
  );
  if (process.env.HANDOFF_EVIDENCE_DIR) {
    fs.mkdirSync(process.env.HANDOFF_EVIDENCE_DIR, { recursive: true });
    await a.screenshot({
      path: path.join(
        process.env.HANDOFF_EVIDENCE_DIR,
        "in-group-" + width + ".png",
      ),
      timeout: 15000,
    });
  }
  await a.getByRole("button", { name: "确定", exact: true }).click();
  const added = await snapshot(a);
  assert.deepEqual(
    new Set(added.members),
    new Set(["alice", "research", "mobe", "zhou"]),
  );
  assert.equal(added.group.id, original.group.id);
  assert.deepEqual(added.messages, original.messages);
  assert.equal(added.records.length, original.records.length + 3);
  await z.waitForFunction(() =>
    HandoffDemo.snapshot().members.includes("zhou"),
  );
  assert.deepEqual((await snapshot(z)).messages, original.messages);
  await a.reload({ waitUntil: "domcontentloaded" });
  assert.deepEqual((await snapshot(a)).members, added.members);
  assert.deepEqual((await snapshot(a)).messages, original.messages);
  await memberPicker(a);
  assert.equal(
    await a.getByRole("checkbox", { name: "小周", exact: true }).isDisabled(),
    true,
  );
  assert.equal(
    await a.getByRole("button", { name: "确定", exact: true }).isDisabled(),
    true,
  );
  await a.getByRole("button", { name: "取消", exact: true }).click();
  await memberPicker(z);
  assert.equal(
    await z.getByRole("button", { name: "确定", exact: true }).isDisabled(),
    true,
  );
  assert.equal(
    (await z.evaluate(() => HandoffDemo.attempt("add-zhou"))).ok,
    false,
  );
  assert.equal(
    (await z.evaluate(() => HandoffDemo.attempt("approve-code"))).ok,
    false,
  );
  await z
    .getByRole("button", { name: "群成员与 Agent 申请", exact: true })
    .click();
  assert.equal(
    await z.getByRole("button", { name: "申请带入 Code", exact: true }).count(),
    1,
  );
  assert.deepEqual(errors, []);
  await context.close();
  const legacy = {
    v: 1,
    org: { id: "org-legacy", name: "Acme", owner: "alice" },
    group: { id: "group-legacy", name: "历史评审群" },
    orgMembers: ["alice", "zhou"],
    members: ["alice", "research"],
    messages: [
      { id: "legacy-research-1", author: "research", text: "原有方案保留。" },
    ],
    records: ["历史建群记录"],
    deliveries: [],
    invite: null,
    request: null,
  };
  const old = await browser.newContext({
    viewport: { width, height: width === 390 ? 844 : 900 },
    isMobile: width === 390,
    hasTouch: width === 390,
  });
  await old.route(/^https?:/, (r) => r.abort());
  await old.addInitScript((d) => {
    const k = "mobe-film7-native:v1:" + location.pathname;
    if (!localStorage.getItem(k)) localStorage.setItem(k, JSON.stringify(d));
  }, legacy);
  const p = await old.newPage();
  p.setDefaultTimeout(5000);
  await p.goto(url + "?viewer=alice", { waitUntil: "domcontentloaded" });
  await pickMembers(p, ["mobe · Alice 的 Agent"]);
  await p.reload({ waitUntil: "domcontentloaded" });
  const kept = await snapshot(p);
  assert.equal(kept.group.id, legacy.group.id);
  assert.deepEqual(kept.messages, legacy.messages);
  assert.equal(kept.records[0], legacy.records[0]);
  assert.deepEqual(kept.members, ["alice", "research", "mobe"]);
  await old.close();
  console.log(JSON.stringify({ width, inGroupCases: "PASS", legacy: "PASS" }));
}

(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [1440, 390]) {
      await creationCases(browser, width);
      await inGroupCases(browser, width);
      const context = await browser.newContext({
        viewport: { width, height: width === 390 ? 844 : 900 },
        isMobile: width === 390,
        hasTouch: width === 390,
      });
      await context.route(/^https?:/, (route) => route.abort());
      const a = await context.newPage(),
        z = await context.newPage();
      const errors = [];
      for (const p of [a, z]) {
        p.setDefaultTimeout(5000);
        p.on("pageerror", (e) => errors.push(e.message));
      }
      await a.goto(url + "?viewer=alice", {
        waitUntil: "domcontentloaded",
        timeout: 20000,
      });
      await side(a);
      await a
        .getByRole("button", { name: "加入 / 创建组织", exact: true })
        .click();
      await a.getByRole("dialog").locator("input").fill("Acme");
      await a
        .getByRole("dialog")
        .getByRole("button", { name: "创建组织", exact: true })
        .click();
      await side(a);
      await a.getByRole("button", { name: "新建", exact: true }).click();
      await a.getByRole("button", { name: "新建群聊", exact: true }).click();
      await a.getByLabel("群聊名称").fill("设计评审群");
      await a
        .getByRole("checkbox", {
          name: "Research · Alice 的 Agent",
          exact: true,
        })
        .check();
      await a.getByRole("button", { name: "创建群聊", exact: true }).click();
      assert.deepEqual((await snapshot(a)).members, ["alice", "research"]);
      await side(a);
      await side(a);
      await a.getByRole("button", { name: "新建", exact: true }).click();
      await a.getByRole("button", { name: "邀请成员", exact: true }).click();
      const invite = await a.getByLabel("组织邀请链接").inputValue();
      await closeDetail(a);
      await z.goto(invite, { waitUntil: "domcontentloaded", timeout: 20000 });
      assert.equal((await snapshot(z)).messages.length, 0);
      await side(z);
      await z
        .getByRole("button", { name: "加入 / 创建组织", exact: true })
        .click();
      await z
        .getByRole("dialog")
        .getByRole("button", { name: "加入", exact: true })
        .click();
      await z.getByRole("dialog").locator("input").fill("错误的邀请码");
      await z
        .getByRole("dialog")
        .getByRole("button", { name: "加入组织", exact: true })
        .click();
      assert.equal(
        (await snapshot(z)).orgMembers.includes("zhou"),
        false,
        "填写错误码不得凭URL加入",
      );
      await z.getByRole("dialog").locator("input").fill(invite);
      await z
        .getByRole("dialog")
        .getByRole("button", { name: "加入组织", exact: true })
        .click();
      const joined = await snapshot(z);
      assert.ok(joined.orgMembers.includes("zhou"));
      assert.deepEqual(joined.members, ["alice", "research"]);
      assert.equal(joined.messages.length, 0);
      assert.equal(
        (await z.evaluate(() => HandoffDemo.attempt("add-zhou"))).ok,
        false,
      );
      if (
        !(await a
          .getByRole("button", { name: "打开对象面板", exact: true })
          .isVisible())
      )
        await a
          .getByRole("button", { name: /设计评审群/ })
          .first()
          .click();
      await pickMembers(a, ["小周"]);
      await z.locator('input[aria-label="发消息"]').waitFor();
      assert.ok((await snapshot(z)).members.includes("zhou"));
      await send(a, "内部备注：预算80万。");
      await send(z, "@Research 小团队该怎么设计 memory 架构？");
      await z.waitForFunction(() =>
        HandoffDemo.snapshot().messages.some((m) => m.author === "research"),
      );
      let data = await snapshot(z),
        m1 = data.messages.find((m) => m.author === "research").id;
      await rejectCode(z, "@code 基于这个方案估算实现成本", false);
      await rejectCode(z, "@Code 基于这个方案估算实现成本", true);
      await members(z);
      await z
        .getByRole("button", { name: "申请带入 Code", exact: true })
        .click();
      await z.getByRole("button", { name: "提交申请", exact: true }).click();
      assert.equal(
        (await z.evaluate(() => HandoffDemo.attempt("approve-code"))).ok,
        false,
      );
      await members(a);
      await a
        .getByRole("button", { name: "批准 Code 入群", exact: true })
        .click();
      await closeDetail(a);
      await z.waitForFunction(() =>
        HandoffDemo.snapshot().members.includes("code"),
      );
      await rejectCode(z, "@code 基于这个方案估算实现成本", true);
      await rejectCode(z, "@Code 基于这个方案估算实现成本", false);
      await z
        .locator('.chat-msg[data-message-id="' + m1 + '"]')
        .getByRole("button", { name: /^回复：/ })
        .click();
      await send(z, "@Code 基于这个方案估算实现成本");
      await z.waitForFunction(
        () => HandoffDemo.snapshot().deliveries.length === 1,
      );
      data = await snapshot(z);
      assert.ok(
        data.messages.find((m) => m.author === "code").text.includes("2 天"),
      );
      await send(z, "@Research 小团队的 memory 架构，只允许内存存储");
      data = await snapshot(z);
      const m2 = data.messages.filter((m) => m.author === "research").at(-1).id;
      await z
        .locator('.chat-msg[data-message-id="' + m2 + '"]')
        .getByRole("button", { name: /^回复：/ })
        .click();
      await send(z, "@Code 基于这个方案估算实现成本");
      data = await snapshot(z);
      assert.ok(
        data.messages
          .filter((m) => m.author === "code")
          .at(-1)
          .text.includes("1 天"),
      );
      assert.deepEqual(data.deliveries[1].context, [
        { id: m2, text: data.messages.find((m) => m.id === m2).text },
      ]);
      assert.ok(!JSON.stringify(data.deliveries).includes("预算80万"));
      await z.reload();
      assert.equal(
        (await snapshot(z)).members.filter((k) => k === "code").length,
        1,
      );
      await members(z);
      await z.getByRole("button", { name: /^Code · 小周的 Agent/ }).click();
      assert.ok(
        (await z.locator("body").innerText()).includes("小周的 Mac mini"),
      );
      await closeDetail(z);
      if (process.env.HANDOFF_EVIDENCE_DIR) {
        fs.mkdirSync(process.env.HANDOFF_EVIDENCE_DIR, { recursive: true });
        await z.screenshot({
          timeout: 15000,
          path: path.join(
            process.env.HANDOFF_EVIDENCE_DIR,
            "native-" + width + ".png",
          ),
        });
      }
      await side(a);
      await a.getByRole("button", { name: "我的账号", exact: true }).click();
      await a.getByRole("button", { name: "用户设置", exact: true }).click();
      await a
        .getByRole("button", { name: "重置本机演示", exact: true })
        .click();
      const beforeReset = (await snapshot(a)).group.id;
      await closeDetail(a);
      assert.equal((await snapshot(a)).group.id, beforeReset);
      await a
        .getByRole("button", { name: "重置本机演示", exact: true })
        .click();
      await a.getByRole("button", { name: "确认重置", exact: true }).click();
      await z.waitForFunction(() => HandoffDemo.snapshot().group === null);
      assert.equal((await snapshot(z)).messages.length, 0);
      assert.deepEqual(errors, []);
      assert.equal(
        await z.evaluate(
          () => document.documentElement.scrollWidth > innerWidth,
        ),
        false,
      );
      console.log(
        JSON.stringify({
          width,
          status: "PASS",
          source: "PR272 current.html native layout",
          researchMessages: [m1, m2],
        }),
      );
      await context.close();
    }
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
