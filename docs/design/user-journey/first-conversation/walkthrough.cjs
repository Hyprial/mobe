const { chromium } = require(
  require.resolve("playwright", {
    paths: [
      process.env.MOBE_DEPENDENCIES ||
        require("path").resolve(__dirname, "../recording/withdraw-post"),
    ],
  }),
);
const assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [390, 1440]) {
      const page = await browser.newPage({ viewport: { width, height: 850 } });
      page.setDefaultTimeout(4500);
      page.on("pageerror", (e) => console.error(e.message));
      await page.goto(
        require("url").pathToFileURL(
          require("path").join(__dirname, "preview.html"),
        ).href,
        { waitUntil: "domcontentloaded" },
      );
      const click = (name) =>
        page.getByRole("button", { name, exact: true }).click();
      await page.getByRole("heading", { name: "你好，我是 mobe" }).waitFor();
      await click("登录或注册");
      if (width === 390) {
        await click("先回到 mobe");
        await click("返回授权页");
        await click("注册示例账号");
        await click("注册并授权");
      } else {
        await click("使用示例账号登录");
      }
      await page.getByRole("heading", { name: "正在准备当前设备" }).waitFor();
      if (width === 390) {
        await click("我还没有这些工具");
        await click("从 Pi 开始");
        await page.reload({ waitUntil: "domcontentloaded" });
        await click("已准备好，连接 Pi");
        assert.equal(
          await page
            .getByRole("combobox", { name: "AI 工具", exact: true })
            .inputValue(),
          "Pi",
        );
        await page.getByLabel("授权方式").selectOption("key");
        await page
          .getByLabel("API 密钥", { exact: true })
          .fill("demo-walkthrough");
      } else {
        await page.getByLabel("授权方式").selectOption("login");
        await click("使用示例文件");
      }
      await click("连接");
      await click("试用一段例子");
      const box = page.locator("textarea:visible,input:visible").last();
      assert.match(await box.inputValue(), /周五/);
      await box.press("Enter");
      await page
        .getByText(/为周五的演示/)
        .first()
        .waitFor();
      await box.fill("改到周四，先列最急的两件事");
      await box.press("Enter");
      await page
        .getByText(/按周四的安排/)
        .first()
        .waitFor();
      await page.reload({ waitUntil: "domcontentloaded" });
      await page
        .getByText(/按周四的安排/)
        .first()
        .waitFor();
      console.log(width, "pass");
      await page.close();
    }
    for (const [name, provider] of [
      ["Codex", "mobe"],
      ["Claude Code", "anthropic"],
      ["Pi", "openai"],
      ["Antigravity", "google"],
    ]) {
      for (const keyMode of [true, false]) {
        const page = await browser.newPage({ reducedMotion: "reduce" });
        const click = (text) =>
          page.getByRole("button", { name: text, exact: true }).click();
        await page.goto(
          require("url").pathToFileURL(
            require("path").join(__dirname, "preview.html"),
          ).href,
          { waitUntil: "domcontentloaded" },
        );
        await page.locator("img.first-wave").waitFor();
        assert.equal(await page.getByRole("button").count(), 1);
        await click("登录或注册");
        await click("使用示例账号登录");
        await page
          .getByRole("combobox", { name: "AI 工具", exact: true })
          .selectOption(name);
        await page
          .getByLabel("授权方式")
          .selectOption(keyMode ? "key" : "login");
        if (keyMode) {
          await page
            .getByLabel("API 密钥", { exact: true })
            .fill("demo-" + provider);
        } else {
          await click("使用示例文件");
        }
        await click("连接");
        await page.getByText("已连接 " + name, { exact: true }).waitFor();
        await page.getByRole("button", { name: "试用一段例子" }).waitFor();
        await page.close();
      }
    }
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
