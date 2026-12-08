// 准备：两个真实身份先点赞、收藏目标帖和一条对照帖。
// 删除：Alice 用实际菜单确认删除，小周接收同机状态。
// 列表：逐个筛选并刷新；对照帖保留，铃铛不增加。
// 旧链接：仅明确访问时显示无正文、无评论操作的删除提示。
// 原群：小结和原留言保留，卡片只有静态删除状态。
// 离开目标及权限：清除地址锚点后不残留，错组织与访客不导入目标。
// 权限夹具：沿用同一已取得动态的组织身份，仅移除原群成员资格。
// 这是持久化前置数据，不替代任何点赞、删除或链接点击。
"use strict";
const fs = require("node:fs"),
  path = require("node:path"),
  http = require("node:http"),
  assert = require("node:assert/strict"),
  crypto = require("node:crypto");
const { chromium } = require("playwright");
const source = path.resolve(
  process.argv[2] || path.join(__dirname, "preview.html"),
);
const bytes = fs.readFileSync(source),
  failures = [],
  cases = [];
const check = (name, actual, expected) => {
  cases.push({ name, actual, expected });
  if (JSON.stringify(actual) !== JSON.stringify(expected))
    failures.push({ name, actual, expected });
};
const snapshot = (page) => page.evaluate(() => MobeAliceFeed.snapshot());
const post = (page, id) => page.locator('article[data-post-id="' + id + '"]');
const filter = async (page, label) => {
  await page.locator('summary[aria-label="筛选"]').click();
  await page.getByRole("button", { name: label, exact: true }).click();
};
const goFeed = async (page) => {
  const back = page.getByRole("button", { name: "返回", exact: true });
  if (await back.isVisible()) await back.click();
  await page.getByRole("button", { name: "动态", exact: true }).click();
};

(async () => {
  const server = http.createServer((req, res) => {
    res.writeHead(200, {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
    });
    res.end(bytes);
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const url = "http://127.0.0.1:" + server.address().port + "/preview.html";
  const browser = await chromium.launch({ headless: true });
  try {
    for (const width of [1440, 390]) {
      const context = await browser.newContext({
        viewport: { width, height: width === 390 ? 844 : 900 },
        hasTouch: width === 390,
        isMobile: width === 390,
      });
      await context.route("**/*", (route) =>
        new URL(route.request().url()).origin === new URL(url).origin
          ? route.continue()
          : route.abort(),
      );
      const a = await context.newPage(),
        z = await context.newPage(),
        errors = [];
      for (const page of [a, z]) {
        page.setDefaultTimeout(6000);
        page.on("pageerror", (e) => errors.push(e.message));
      }
      await a.goto(url + "?viewer=alice");
      const org = await a.evaluate(() => MobeWithdrawPreview.status().org);
      await z.goto(url + "?viewer=zhou&org=" + encodeURIComponent(org));
      const id = "film5-initial-post",
        original = (await snapshot(a)).posts.find((p) => p.id === id);
      assert.ok(original);
      const control = (await snapshot(z)).posts.find((p) => p.id !== id).id;
      const oldLink = await z.evaluate(() => MobeWithdrawPreview.oldLink());
      const bells = [];
      for (const [role, page] of [
        ["Alice", a],
        ["小周", z],
      ]) {
        for (const pid of [id, control])
          for (const [key, label] of [
            ["liked", "喜欢"],
            ["saved", "收藏"],
          ]) {
            if (!(await snapshot(page))[key][pid])
              await post(page, pid)
                .getByRole("button", { name: label, exact: true })
                .click();
          }
        for (const label of ["我赞过的", "我的收藏"]) {
          await filter(page, label);
          check(
            width + ":" + role + ":before:" + label,
            await post(page, id).count(),
            1,
          );
          check(
            width + ":" + role + ":control-before:" + label,
            await post(page, control).count(),
            1,
          );
        }
        await filter(page, "全部");
        bells.push(
          (
            await page.locator('button[aria-label="通知"]').textContent()
          ).trim(),
        );
      }
      await post(a, id).locator('summary[aria-label="更多"]').click();
      await post(a, id)
        .getByRole("button", { name: "删除动态", exact: true })
        .click();
      await a
        .getByRole("dialog", { name: "删除动态确认" })
        .getByRole("button", { name: "确认删除", exact: true })
        .click();
      await z.waitForFunction(
        (id) => MobeWithdrawPreview.status().withdrawn.includes(id),
        id,
      );
      for (const [index, [role, page]] of [
        ["Alice", a],
        ["小周", z],
      ].entries()) {
        for (const label of ["全部", "我赞过的", "我的收藏"]) {
          await filter(page, label);
          await page.reload();
          check(
            width + ":" + role + ":deleted:" + label,
            await post(page, id).count(),
            0,
          );
          check(
            width + ":" + role + ":control-after:" + label,
            await post(page, control).count(),
            1,
          );
          check(
            width + ":" + role + ":no-tombstone:" + label,
            await page.locator("[data-withdrawn-post]").count(),
            0,
          );
        }
        check(
          width + ":" + role + ":bell-unchanged",
          (
            await page.locator('button[aria-label="通知"]').textContent()
          ).trim(),
          bells[index],
        );
        check(
          width + ":" + role + ":no-delete-unread",
          await page.evaluate(
            (id) => MobeDec8Unread.status().unreadIds.includes(id),
            id,
          ),
          false,
        );
      }
      await z.goto(oldLink);
      await z.locator('[data-withdrawn-post="' + id + '"]').waitFor();
      check(
        width + ":old-link:placeholder",
        await post(z, id)
          .getByText("这条动态已删除。", { exact: true })
          .count(),
        1,
      );
      check(
        width + ":old-link:no-original",
        (await post(z, id).innerText()).includes(original.summary),
        false,
      );
      check(
        width + ":old-link:no-comment",
        await post(z, id)
          .getByRole("button", { name: "评论", exact: true })
          .count(),
        0,
      );
      check(
        width + ":old-link:no-old-comment",
        (await post(z, id).innerText()).includes("这份小结我已看过。"),
        false,
      );
      await filter(z, "全部");
      await z.reload();
      check(
        width + ":return-all-refresh:no-placeholder",
        await z.locator("[data-withdrawn-post]").count(),
        0,
      );
      await z.goto(oldLink);
      await post(z, id)
        .getByRole("button", { name: "查看原群", exact: true })
        .click();
      check(
        width + ":group:source-kept",
        await z.locator('.chat-msg[data-message-id="seed:design:11"]').count(),
        1,
      );
      check(
        width + ":group:comment-kept",
        await z
          .locator('.chat-msg[data-message-id="film5-original-feedback"]')
          .count(),
        1,
      );
      const card = z.locator('.chat-msg[data-message-id="seed:design:11"]');
      check(
        width + ":group:static-deleted",
        await card.getByText("动态已删除", { exact: true }).count(),
        1,
      );
      check(
        width + ":group:no-republish",
        await card
          .getByRole("button", { name: /分享到动态|查看动态|重新发布/ })
          .count(),
        0,
      );
      await goFeed(z);
      await z.reload();
      check(
        width + ":leave-group-refresh:no-placeholder",
        await z.locator("[data-withdrawn-post]").count(),
        0,
      );
      await z.goto(oldLink);
      await z.evaluate(() => {
        location.hash = "";
      });
      await z.waitForFunction(
        () => !document.querySelector("[data-withdrawn-post]"),
      );
      check(width + ":clear-hash:no-placeholder", await post(z, id).count(), 0);
      const wrongOrg = await context.newPage(),
        wrongURL = new URL(oldLink);
      wrongURL.searchParams.set("org", "other-organization");
      await wrongOrg.goto(wrongURL.href);
      check(
        width + ":wrong-org:no-placeholder",
        await wrongOrg.locator("[data-withdrawn-post]").count(),
        0,
      );
      check(
        width + ":wrong-org:no-original",
        await post(wrongOrg, id).count(),
        0,
      );
      const guest = await context.newPage(),
        guestURL = new URL(oldLink);
      guestURL.searchParams.set("viewer", "guest");
      await guest.goto(guestURL.href);
      await guest.waitForFunction(
        () => MobeWithdrawPreview.status().viewer === "guest",
      );
      check(
        width + ":guest:no-tombstone",
        await guest.locator("[data-withdrawn-post]").count(),
        0,
      );
      check(width + ":guest:no-original", await post(guest, id).count(), 0);
      const storage = await context.storageState();
      const roleKey = await z.evaluate(() => MobeDec8Unread.status().roleKey);
      for (const origin of storage.origins)
        for (const row of origin.localStorage) {
          if (row.name !== roleKey) continue;
          const saved = JSON.parse(row.value);
          saved.state.ents.design.members =
            saved.state.ents.design.members.filter((member) => member !== "me");
          saved.state.order = saved.state.order.filter(
            (conv) => conv !== "design",
          );
          row.value = JSON.stringify(saved);
        }
      const outsideContext = await browser.newContext({
        storageState: storage,
        viewport: { width, height: 900 },
      });
      const outside = await outsideContext.newPage();
      await outside.goto(oldLink);
      check(
        width + ":outside-group:deleted-visible",
        await outside.locator("[data-withdrawn-post]").count(),
        1,
      );
      check(
        width + ":outside-group:no-enter-group",
        await post(outside, id)
          .getByRole("button", { name: "查看原群", exact: true })
          .count(),
        0,
      );
      check(
        width + ":outside-group:no-body",
        (await post(outside, id).innerText()).includes(original.summary),
        false,
      );
      check(
        width + ":outside-group:no-comment",
        await post(outside, id)
          .getByRole("button", { name: /评论|回复|喜欢|收藏|分享/ })
          .count(),
        0,
      );
      await outsideContext.close();
      check(width + ":page-errors", errors, []);
      await context.close();
    }
  } finally {
    await browser.close();
    await new Promise((resolve) => server.close(resolve));
  }
  console.log(
    JSON.stringify(
      {
        sha256: crypto.createHash("sha256").update(bytes).digest("hex"),
        checks: cases.length,
        failures,
      },
      null,
      2,
    ),
  );
  assert.deepEqual(failures, []);
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
