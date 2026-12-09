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
      for (const s of [
        "安装桌面应用",
        "打开 mobe",
        "登录或注册",
        ...(width === 390
          ? ["注册示例账号", "注册并授权"]
          : ["使用示例账号登录"]),
        "初始化当前设备",
        ...(width === 390
          ? ["我还没有这些工具", "模拟已准备好，返回接入"]
          : []),
        "连接已有的 Codex",
        "检查并连接",
        "开始和 mobe 聊天",
        "试用一段例子",
      ])
        await click(s);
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
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
