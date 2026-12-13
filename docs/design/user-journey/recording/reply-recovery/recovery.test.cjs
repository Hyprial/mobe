const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const { pathToFileURL } = require("node:url");
const { chromium } = require(
  require.resolve("playwright", {
    paths: [__dirname, path.resolve(__dirname, "../withdraw-post")],
  }),
);
const id = "film5-initial-post";
const text = "明早看原型时，也看一下共享记忆怎么更新。";
const results = [];
const source = path.resolve(
  process.argv[2] || path.join(__dirname, "preview.html"),
);
const fixture = pathToFileURL(source).href;
const article = (p) => p.locator(`article[data-post-id="${id}"]`);
const state = (p) => p.evaluate(() => MobeReplyRecovery.snapshot());
async function controls(p) {
  const d = p.locator("[data-recovery-controls]");
  if (!(await d.evaluate((e) => e.open))) await d.locator("summary").click();
}
async function mode(p, value) {
  await controls(p);
  await p.locator("[data-recovery-mode]").selectOption(value);
  await p.locator("[data-recovery-controls] summary").click();
}
async function compose(p, value = text) {
  await article(p)
    .getByRole("button", { name: /^评论$|^回复$/ })
    .first()
    .click();
  await p.locator('input[aria-label="续写这段对话"]').fill(value);
}
async function submit(p) {
  await article(p).locator("[data-recovery-send]").click();
}
async function assertOnce(p, attempt) {
  assert.equal(
    await article(p)
      .locator(`.feed-reply[data-message-id="${attempt.messageId}"]`)
      .count(),
    1,
  );
  const snap = await p.evaluate(() => MobeAliceFeed.snapshot());
  assert.equal(
    snap.threads.design.filter((m) => m.id === attempt.messageId).length,
    1,
  );
  assert.equal(
    snap.threads.design.find((m) => m.id === attempt.messageId).quote.id,
    "seed:design:11",
  );
}
(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [1440, 390]) {
      for (const scenario of [
        "automatic",
        "comment-actions",
        "lost-ack",
        "not-written",
        "unverifiable",
        "normal",
        "draft",
        "isolation",
        "retry-permission",
        "retry-deleted",
        "repeat",
        "permission",
        "deleted",
      ]) {
        const ctx = await browser.newContext({
          viewport: { width, height: width === 390 ? 844 : 900 },
          hasTouch: width === 390,
          isMobile: width === 390,
        });
        const p = await ctx.newPage();
        p.setDefaultTimeout(5000);
        const errors = [];
        p.on("pageerror", (e) => errors.push(e.message));
        await p.goto(fixture);
        assert.equal(
          await p.locator("[data-recovery-controls]").count(),
          1,
          "模拟连接控件必须可见",
        );
        assert.equal((await state(p)).viewer, "zhou");
        if (scenario === "automatic") {
          await compose(p);
          await submit(p);
          const attempt = (await state(p)).attempts[id];
          assert.equal(attempt.status, "pending");
          assert.equal(
            await p.locator('input[aria-label="续写这段对话"]').inputValue(),
            text,
          );
          assert.equal(
            await article(p)
              .locator("[data-recovery-status] strong")
              .innerText(),
            "连接中断，正在等待确认",
          );
          await p.waitForFunction(
            () =>
              MobeReplyRecovery.snapshot().attempts["film5-initial-post"]
                .status === "sent",
            null,
            { timeout: 11000 },
          );
          assert.equal((await state(p)).attempts[id].id, attempt.id);
          await assertOnce(p, attempt);
          assert.equal(
            await article(p).locator("[data-recovery-status]").count(),
            0,
          );
          await p.reload();
          await assertOnce(p, attempt);
        } else if (scenario === "comment-actions") {
          await mode(p, "normal");
          await compose(p);
          await submit(p);
          const attempt = (await state(p)).attempts[id];
          const row = article(p).locator(
            '.feed-reply[data-message-id="' + attempt.messageId + '"]',
          );
          for (const action of ["reply", "share", "like", "save"])
            assert.equal(
              await row
                .locator('[data-comment-action="' + action + '"]')
                .count(),
              1,
            );
          await row.locator("[data-comment-action=like]").click();
          await row.locator("[data-comment-action=save]").click();
          await p.reload();
          assert.equal(
            await row
              .locator("[data-comment-action=like]")
              .getAttribute("aria-pressed"),
            "true",
          );
          assert.equal(
            await row
              .locator("[data-comment-action=save]")
              .getAttribute("aria-pressed"),
            "true",
          );
          for (const label of ["我赞过的", "我的收藏"]) {
            await p.locator('summary[aria-label="筛选"]').click();
            await p.getByRole("button", { name: label, exact: true }).click();
            assert.equal(await article(p).count(), 1);
          }
          await row.locator("[data-comment-action=share]").click();
          const link = await p
            .locator('textarea[aria-label="分享链接"]')
            .inputValue();
          const url = new URL(link);
          assert.equal(url.searchParams.get("comment"), attempt.messageId);
          await p
            .getByRole("button", { name: "关闭分享", exact: true })
            .click();
          const target = await ctx.newPage();
          await target.goto(link);
          await target.locator("[data-comment-focused]").waitFor();
          assert.equal(
            await target
              .locator("[data-comment-focused]")
              .getAttribute("data-message-id"),
            attempt.messageId,
          );
          assert.equal(
            await target
              .locator("[data-comment-focused] .message-quote")
              .count(),
            0,
          );
          await target
            .locator("[data-comment-focused] [data-comment-action=reply]")
            .click();
          assert.equal(
            await target
              .locator('[aria-label="续写引用"] .message-quote-text')
              .count(),
            0,
          );
          await target
            .locator('input[aria-label="续写这段对话"]')
            .fill("接着这条评论再问一句。");
          await submit(target);
          const follow = (await state(target)).attempts[id];
          const snap = await target.evaluate(() => MobeAliceFeed.snapshot());
          assert.equal(
            snap.threads.design.find((m) => m.id === follow.messageId).quote.id,
            attempt.messageId,
          );
        } else if (scenario === "draft") {
          await compose(p, "还没有发送的草稿");
          await p.reload();
          assert.equal(
            await p.locator('input[aria-label="续写这段对话"]').inputValue(),
            "还没有发送的草稿",
          );
          await controls(p);
          await p.locator("[data-recovery-disconnect]").click();
          await p.locator("[data-recovery-reconnect]").click();
          assert.equal(Object.keys((await state(p)).attempts).length, 0);
        } else if (scenario === "isolation") {
          await compose(p, "只属于小周原帖的草稿");
          const other = await p.evaluate(
            () =>
              MobeAliceFeed.snapshot().posts.find(
                (x) => x.id !== "film5-initial-post" && x.conv === "design",
              ).id,
          );
          const second = p.locator('article[data-post-id="' + other + '"]');
          await second
            .getByRole("button", { name: "评论", exact: true })
            .click();
          assert.equal(
            await p.locator('input[aria-label="续写这段对话"]').inputValue(),
            "",
          );
          await p
            .locator('input[aria-label="续写这段对话"]')
            .fill("另一帖的草稿");
          await article(p)
            .getByRole("button", { name: "评论", exact: true })
            .click();
          assert.equal(
            await p.locator('input[aria-label="续写这段对话"]').inputValue(),
            "只属于小周原帖的草稿",
          );
          const a = await ctx.newPage();
          await a.goto(fixture + "?viewer=alice");
          await compose(a);
          assert.equal(
            await a.locator('input[aria-label="续写这段对话"]').inputValue(),
            text,
          );
          assert.equal(Object.keys((await state(a)).drafts).length, 1);
          assert.equal(
            (await state(p)).drafts[id].text,
            "只属于小周原帖的草稿",
          );
        } else if (scenario.startsWith("retry-")) {
          await mode(p, "not-written");
          await compose(p);
          await submit(p);
          await controls(p);
          await p.locator("[data-recovery-reconnect]").click();
          assert.equal((await state(p)).attempts[id].status, "not-written");
          await p.locator("[data-recovery-controls] summary").click();
          assert.equal(
            await article(p).locator("[data-recovery-retry]").count(),
            1,
          );
          if (scenario === "retry-permission") {
            await controls(p);
            await p.locator("[data-recovery-revoke]").click();
          } else {
            const a = await ctx.newPage();
            await a.goto(fixture + "?viewer=alice");
            await article(a).locator('summary[aria-label="更多"]').click();
            await article(a)
              .getByRole("button", { name: "删除动态", exact: true })
              .click();
            await a
              .getByRole("dialog", { name: "删除动态确认" })
              .getByRole("button", { name: "确认删除" })
              .click();
            await p.waitForFunction(() =>
              MobeWithdrawPreview.status().withdrawn.includes(
                "film5-initial-post",
              ),
            );
          }
          assert.equal(
            (await state(p)).attempts[id].status,
            "blocked",
            "失去回复资格后立即移除重试状态",
          );
          assert.equal((await state(p)).attempts[id].text, text);
          assert.equal(await p.locator("[data-recovery-retry]").count(), 0);
          await p.reload();
          assert.equal((await state(p)).attempts[id].status, "blocked");
          assert.equal(Object.keys((await state(p)).ledger).length, 0);
        } else if (scenario === "repeat") {
          await mode(p, "normal");
          await compose(p);
          await article(p).locator("[data-recovery-send]").dblclick();
          const first = (await state(p)).attempts[id];
          await assertOnce(p, first);
          assert.equal(Object.keys((await state(p)).ledger).length, 1);
          await compose(p);
          await submit(p);
          const second = (await state(p)).attempts[id];
          assert.notEqual(first.id, second.id);
          assert.notEqual(first.messageId, second.messageId);
          await assertOnce(p, first);
          await assertOnce(p, second);
          await p.reload();
          await assertOnce(p, first);
          await assertOnce(p, second);
        } else {
          await mode(
            p,
            ["permission", "deleted"].includes(scenario)
              ? "lost-ack"
              : scenario,
          );
          await compose(p);
          await submit(p);
          let snap = await state(p),
            attempt = snap.attempts[id];
          assert.ok(attempt.id);
          if (scenario === "normal") {
            assert.equal(attempt.status, "sent");
            await assertOnce(p, attempt);
            assert.equal(
              await article(p).locator("[data-recovery-status]").count(),
              0,
              "已确认后移除状态框",
            );
          } else {
            assert.equal(attempt.status, "pending");
            assert.equal(attempt.text, text);
            assert.equal(
              await article(p).locator("[data-recovery-retry]").count(),
              0,
            );
            assert.equal(
              (await state(p)).ledger[attempt.id]?.messageId || null,
              scenario === "lost-ack" ||
                ["permission", "deleted"].includes(scenario)
                ? attempt.messageId
                : null,
            );
            await p.reload();
            assert.equal((await state(p)).attempts[id].id, attempt.id);
            assert.equal(
              await p.locator('input[aria-label="续写这段对话"]').inputValue(),
              text,
            );
            if (scenario === "permission") {
              await controls(p);
              await p.locator("[data-recovery-revoke]").click();
            }
            if (scenario === "deleted") {
              const a = await ctx.newPage();
              await a.goto(fixture + "?viewer=alice");
              await article(a).locator('summary[aria-label="更多"]').click();
              await article(a)
                .getByRole("button", { name: "删除动态", exact: true })
                .click();
              await a
                .getByRole("dialog", { name: "删除动态确认" })
                .getByRole("button", { name: "确认删除" })
                .click();
              await p.waitForFunction(() =>
                MobeWithdrawPreview.status().withdrawn.includes(
                  "film5-initial-post",
                ),
              );
            }
            await controls(p);
            await p.locator("[data-recovery-reconnect]").click();
            snap = await state(p);
            attempt = snap.attempts[id];
            if (scenario === "lost-ack") {
              assert.equal(attempt.status, "sent");
              await p.locator("[data-recovery-controls] summary").click();
              await assertOnce(p, attempt);
              await p.reload();
              await assertOnce(p, attempt);
              await controls(p);
              await p.locator("[data-recovery-reconnect]").dblclick();
              assert.equal(Object.keys((await state(p)).ledger).length, 1);
              await p.locator("[data-recovery-controls] summary").click();
              await article(p)
                .getByRole("button", { name: /^在对话中查看：/ })
                .click();
              assert.equal(
                await p
                  .locator(`.chat-msg[data-message-id="${attempt.messageId}"]`)
                  .count(),
                1,
              );
              assert.equal(
                await p
                  .locator(
                    `.chat-msg[data-message-id="${attempt.messageId}"] [data-quote-id="seed:design:11"]`,
                  )
                  .count(),
                1,
              );
            }
            if (scenario === "not-written") {
              assert.equal(attempt.status, "not-written");
              assert.equal(Object.keys(snap.ledger).length, 0);
              await p.locator("[data-recovery-controls] summary").click();
              await article(p).locator("[data-recovery-retry]").click();
              await assertOnce(p, attempt);
              assert.equal((await state(p)).attempts[id].id, attempt.id);
              assert.equal(Object.keys((await state(p)).ledger).length, 1);
            }
            if (scenario === "unverifiable") {
              assert.equal(attempt.status, "pending");
              assert.equal(await p.locator("[data-recovery-retry]").count(), 0);
              await p.locator("[data-recovery-query]").first().dblclick();
              assert.equal((await state(p)).attempts[id].status, "pending");
              assert.equal(Object.keys((await state(p)).ledger).length, 0);
            }
            if (["permission", "deleted"].includes(scenario)) {
              assert.equal(attempt.status, "blocked");
              assert.equal(attempt.text, text);
              assert.equal(await p.locator("[data-recovery-retry]").count(), 0);
            }
          }
        }
        assert.deepEqual(errors, []);
        results.push({ width, scenario, status: "PASS" });
        await ctx.close();
      }
    }
  } finally {
    await browser.close();
  }
  console.log(
    JSON.stringify(
      {
        sha256: crypto
          .createHash("sha256")
          .update(fs.readFileSync(source))
          .digest("hex"),
        results,
      },
      null,
      2,
    ),
  );
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
