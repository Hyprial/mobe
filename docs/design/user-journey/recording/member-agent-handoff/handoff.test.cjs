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
const snapshot = (p) => p.evaluate(() => HandoffDemo.snapshot());
async function side(p) {
  const add = p.getByRole("button", { name: "新建", exact: true });
  if (!(await add.isVisible()))
    await p.getByRole("button", { name: "返回", exact: true }).click();
}
async function closeDetail(p) {
  await p.getByRole("button", { name: "返回对话", exact: true }).click();
}
async function members(p) {
  await p.getByRole("button", { name: "打开对象面板", exact: true }).click();
  await p.getByRole("button", { name: "＋ 添加成员", exact: true }).click();
}
async function send(p, text) {
  await p.locator('input[aria-label="发消息"]').fill(text);
  await p.locator('input[aria-label="发消息"]').press("Enter");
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

(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [1440, 390]) {
      const context = await browser.newContext({
        viewport: { width, height: 900 },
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
      await a.getByRole("button", { name: "创建群聊", exact: true }).click();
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
      assert.equal((await snapshot(z)).messages.length, 0);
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
      await members(a);
      await a
        .getByRole("button", { name: "添加小周到群", exact: true })
        .click();
      await closeDetail(a);
      await z.locator('input[aria-label="发消息"]').waitFor();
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
