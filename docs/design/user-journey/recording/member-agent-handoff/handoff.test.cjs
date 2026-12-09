const fs = require("node:fs");
const assert = require("node:assert/strict");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { chromium } = require(
  require.resolve("playwright", {
    paths: [__dirname, path.resolve(__dirname, "../withdraw-post")],
  }),
);
const source = path.resolve(
  process.argv[2] || path.join(__dirname, "preview.html"),
);
const url = pathToFileURL(source).href;
(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [1440, 390]) {
      const context = await browser.newContext({
        viewport: { width, height: width === 390 ? 844 : 900 },
        isMobile: width === 390,
        hasTouch: width === 390,
      });
      const a = await context.newPage(),
        z = await context.newPage();
      a.setDefaultTimeout(4000);
      z.setDefaultTimeout(4000);
      await a.goto(url + "?viewer=alice");
      assert.equal(
        await a.locator("[data-handoff-app]").count(),
        1,
        "第7支原型入口",
      );
      const errors = [];
      for (const page of [a, z])
        page.on("pageerror", (error) => errors.push(error.message));
      await a.getByRole("button", { name: "创建组织", exact: true }).click();
      await a.getByLabel("组织名称").fill("Acme");
      await a.getByRole("button", { name: "确认创建", exact: true }).click();
      await z.goto(url + "?viewer=zhou");
      assert.equal(
        await z.getByRole("button", { name: "加入组织", exact: true }).count(),
        0,
        "未签发邀请时不能加入",
      );
      assert.equal(
        (await z.evaluate(() => HandoffDemo.attempt("join-org"))).ok,
        false,
      );
      await a.getByRole("button", { name: "创建群聊", exact: true }).click();
      await a.getByLabel("群聊名称").fill("设计评审群");
      await a.getByLabel("Research · Alice 的 Agent").check();
      await a.getByRole("button", { name: "确认建群", exact: true }).click();
      await a
        .getByRole("button", { name: "邀请组织成员", exact: true })
        .click();
      const invite = await a.getByLabel("组织邀请链接").inputValue();
      await a.getByRole("button", { name: "关闭", exact: true }).click();
      await z.goto(invite);
      assert.equal(await z.locator("[data-message-id]").count(), 0);
      await z.getByRole("button", { name: "加入组织", exact: true }).click();
      assert.equal(await z.locator("[data-message-id]").count(), 0);
      assert.equal(
        await z
          .getByRole("button", { name: "添加小周到群", exact: true })
          .count(),
        0,
      );
      if (width === 390)
        await a.getByRole("button", { name: "群成员", exact: true }).click();
      await a
        .getByRole("button", { name: "添加小周到群", exact: true })
        .click();
      if (width === 390)
        await a
          .getByRole("button", { name: "关闭成员面板", exact: true })
          .click();
      await z.locator("[data-composer]").waitFor();
      const send = async (p, t) => {
        await p.locator("[data-composer]").fill(t);
        await p.getByRole("button", { name: "发送", exact: true }).click();
      };
      await send(a, "内部备注：预算80万。");
      await send(z, "@Research 小团队该怎么设计 memory 架构？");
      await z.locator('[data-author="research"]').waitFor();
      const m1 = await z
        .locator('[data-author="research"]')
        .last()
        .getAttribute("data-message-id");
      if (width === 390)
        await z.getByRole("button", { name: "群成员", exact: true }).click();
      await z
        .getByRole("button", { name: "申请带入 Code", exact: true })
        .click();
      await z.getByRole("button", { name: "提交申请", exact: true }).click();
      assert.equal(
        await z
          .getByRole("button", { name: "批准 Code 入群", exact: true })
          .count(),
        0,
      );
      if (width === 390)
        await a.getByRole("button", { name: "群成员", exact: true }).click();
      await a
        .getByRole("button", { name: "批准 Code 入群", exact: true })
        .click();
      await z.locator('.members [data-member-id="code-zhou"]').waitFor();
      if (width === 390) {
        await a
          .getByRole("button", { name: "关闭成员面板", exact: true })
          .click();
        await z
          .getByRole("button", { name: "关闭成员面板", exact: true })
          .click();
      }
      await z
        .locator('[data-message-id="' + m1 + '"] button[data-quote]')
        .click();
      await send(z, "@Code 基于这个方案估算实现成本");
      await z.locator('[data-author="code"]').waitFor();
      let result = await z.locator('[data-author="code"]').last().innerText();
      assert.ok(result.includes("2 天"));
      assert.equal(
        await z
          .locator('[data-author="code"] [data-quote-id="' + m1 + '"]')
          .count(),
        1,
      );
      await send(z, "@Research 小团队的 memory 架构，只允许内存存储");
      await z.locator('[data-author="research"]').nth(1).waitFor();
      const m2 = await z
        .locator('[data-author="research"]')
        .last()
        .getAttribute("data-message-id");
      await z
        .locator('[data-message-id="' + m2 + '"] button[data-quote]')
        .click();
      assert.ok(
        await z.locator(".messages").evaluate((n) => n.scrollTop > 0),
        "引用后保留原消息位置",
      );
      await send(z, "@Code 基于这个方案估算实现成本");
      await z.locator('[data-author="code"]').nth(1).waitFor();
      result = await z.locator('[data-author="code"]').last().innerText();
      assert.ok(result.includes("1 天"));
      assert.ok(result.includes("内存"));
      assert.ok(
        (await a.locator("[data-author=research]").last().innerText()).includes(
          "内存",
        ),
      );
      if (process.env.HANDOFF_EVIDENCE_DIR) {
        fs.mkdirSync(process.env.HANDOFF_EVIDENCE_DIR, { recursive: true });
        await z.screenshot({
          path: path.join(
            process.env.HANDOFF_EVIDENCE_DIR,
            "handoff-" + width + ".png",
          ),
        });
      }
      await z.reload();
      assert.equal(
        await z.locator('.members [data-member-id="code-zhou"]').count(),
        1,
      );
      const snap = await z.evaluate(() => HandoffDemo.snapshot());
      assert.equal(snap.deliveries.length, 2);
      assert.equal(snap.deliveries[1].context.length, 1);
      assert.equal(snap.deliveries[1].context[0].id, m2);
      assert.ok(!JSON.stringify(snap.deliveries).includes("预算80万"));
      const guard = await z.evaluate(() => HandoffDemo.attempt("approve-code"));
      assert.equal(guard.ok, false);
      assert.equal(
        (await z.evaluate(() => HandoffDemo.snapshot())).members.filter(
          (x) => x === "code-zhou",
        ).length,
        1,
      );
      await a.getByRole("button", { name: "重置演示", exact: true }).click();
      await a.getByRole("button", { name: "确认重置", exact: true }).click();
      await z
        .getByText("请 Alice 创建组织并发送组织邀请。", { exact: true })
        .waitFor();
      assert.equal(
        await a.evaluate(
          () => document.documentElement.scrollWidth > innerWidth,
        ),
        false,
      );
      console.log(
        JSON.stringify({
          width,
          status: "PASS",
          researchMessages: [m1, m2],
          differentEstimates: true,
        }),
      );
      assert.deepEqual(errors, []);
      await context.close();
    }
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
