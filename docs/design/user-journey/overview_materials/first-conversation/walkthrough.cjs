const { chromium } = require(
  require.resolve("playwright", {
    paths: [
      process.env.MOBE_DEPENDENCIES ||
        require("path").resolve(__dirname, "../../recording/withdraw-post"),
    ],
  }),
);
const assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch();
  try {
    for (const width of [390, 1440]) {
      const page = await browser.newPage({ viewport: { width, height: 850 } });
      await page.route(/^https?:/, route => route.abort());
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
      await click("立即加入");
      const restart = page.getByRole("button", {name:"重新开始"});
      const restartSize = await restart.evaluate(el => getComputedStyle(el).fontSize);
      const bounds = await restart.boundingBox();
      assert.ok(bounds.x < 32 && 850 - bounds.y - bounds.height < 32);
      if (width === 390) {
        await click("重新开始");
        await page.getByRole("heading", { name: "你好，我是 mobe" }).waitFor();
        assert.equal(await page.locator(".setup-steps").count(), 0);
        await click("立即加入");
        await click("注册示例账号");
        await click("注册并授权");
      } else {
        await click("使用示例账号登录");
      }
      await page.getByRole("heading", { name: "正在准备当前设备" }).waitFor();
      await click("返回账号登录");
      await page.getByRole("heading", { name: "登录 mobe 账号" }).waitFor();
      await click("使用示例账号登录");
      await page
        .getByRole("heading", { name: "为 mobe 配置 AI 引擎" })
        .waitFor();
      assert.equal(await page.locator(".setup-steps li.done").count(), 2);
      assert.equal(restartSize, await page.getByRole("button", {name:"使用示例密钥"}).evaluate(el => getComputedStyle(el).fontSize));
      await page.getByLabel("API 密钥", { exact: true }).fill("demo-before-guide");
      await click("我还没有这些引擎");
      const guide = page.getByRole("dialog", { name: "准备 Pi", exact: true });
      assert.equal(await guide.locator("ol > li").count(), 3);
      assert.equal(await guide.locator("li a").count(), 2);
      await page.keyboard.press("Escape");
      assert.equal(await page.getByLabel("API 密钥", { exact: true }).inputValue(), "demo-before-guide");
      await click("我还没有这些引擎");
      if (width === 390) {
        await click("使用 Pi");
        assert.equal(
          await page
            .getByRole("combobox", { name: "AI 引擎", exact: true })
            .inputValue(),
          "Pi",
        );
        await page.getByLabel("授权方式").selectOption("key");
        await page
          .getByLabel("API 密钥", { exact: true })
          .fill("demo-walkthrough");
      } else {
        await click("关闭");
        await page.getByLabel("授权方式").selectOption("login");
        const chooser = page.waitForEvent("filechooser");
        await click("选择登录文件");
        await (
          await chooser
        ).setFiles({
          name: "auth.json",
          mimeType: "application/json",
          buffer: Buffer.from("{}"),
        });
      }
      await click("连接");
      const samples = [
        ["想想晚饭吃什么", "鸡蛋"],
        ["写一条请假消息", "半天假"],
        ["列一份行李清单", "行李"],
        ["解释一个词", "云存储"],
        ["翻译一句话", "英文"],
        ["安排周末待办", "周末"],
      ];
      for (const [label, word] of samples) {
        await click(label);
        assert.ok(
          (
            await page
              .locator("textarea:visible,input:visible")
              .last()
              .inputValue()
          ).includes(word),
        );
        assert.equal(await page.locator(".chat-msg").count(), 0);
      }
      const box = page.locator("textarea:visible,input:visible").last();
      assert.match(await box.inputValue(), /周末/);
      await box.press("Enter");
      await page
        .getByText(/先去还书/)
        .first()
        .waitFor();
      const taskReply = page.locator(".chat-msg").filter({hasText: "先去还书"});
      const createAssistant = taskReply.getByRole("button", {name: /创建.*助手|创建.*Agent/});
      await createAssistant.waitFor();
      await box.fill("只有半小时，先做哪一件？");
      await box.press("Enter");
      await page
        .getByText(/半小时先去还书/)
        .first()
        .waitFor();
      await page.reload({ waitUntil: "domcontentloaded" });
      await page
        .getByText(/半小时先去还书/)
        .first()
        .waitFor();
      await createAssistant.waitFor();
      if (width === 1440) {
        const guide = page.getByRole("region", {name: "协作引导"});
        await guide.getByRole("button", {name: "加入或创建组织", exact:true}).click();
        await page.getByPlaceholder("例如 Acme").fill("周末协作");
        await click("创建组织");
        await guide.getByRole("button", {name: "邀请成员", exact:true}).waitFor();
        const firstCard = await guide.innerText();
        const inactiveDot = guide.locator(".first-guide-dot[aria-pressed=false]");
        const action = guide.locator(".first-guide-action");
        const before = await action.boundingBox();
        await guide.locator("p").hover();
        await page.mouse.wheel(0, 100);
        await guide.getByRole("button", {name:"创建群聊",exact:true}).waitFor();
        // Wait for the wheel gesture to end before scrolling in the other direction.
        await page.waitForTimeout(220);
        await page.mouse.wheel(0, -100);
        await guide.getByRole("button", {name:"邀请成员",exact:true}).waitFor();
        const dots = await guide.locator(".first-guide-dot").evaluateAll(nodes => nodes.map(node => {
          const { x, y, height } = node.getBoundingClientRect();
          return { x, y, height };
        }));
        assert.equal(dots[0].x, dots[1].x);
        assert.ok(dots[0].y + dots[0].height <= dots[1].y);
        const paragraph = await guide.locator("p").boundingBox();
        await page.mouse.move(paragraph.x + 100, paragraph.y + 12);
        await page.mouse.down();
        await page.mouse.move(paragraph.x + 30, paragraph.y + 12, {steps: 5});
        await page.mouse.up();
        assert.notEqual(await guide.innerText(), firstCard);
        await inactiveDot.click();
        assert.equal(await guide.innerText(), firstCard);
        await inactiveDot.click();
        assert.deepEqual(await action.boundingBox(), before);
        assert.equal(await guide.locator(".first-guide-dot[aria-pressed=true]").count(), 1);
        const cardBounds = await guide.boundingBox();
        const accountBounds = await page.getByRole("button", {name:"我的账号"}).boundingBox();
        const gap = accountBounds.y - cardBounds.y - cardBounds.height;
        assert.ok(gap >= 0 && gap <= 28);
        assert.notEqual(await guide.innerText(), firstCard);
        await guide.getByRole("button", {name: "关闭引导"}).click();
        await page.reload({ waitUntil: "domcontentloaded" });
        await createAssistant.waitFor();
        assert.equal(await guide.count(), 0);
        await click("显示使用提示");
        await guide.getByRole("button", {name:"创建群聊",exact:true}).waitFor();
        await guide.getByRole("button", {name:"关闭引导"}).click();
        await page.getByRole("button", { name: "新建", exact: true }).click();
        await page.getByRole("button", { name: "创建 Agent", exact: true }).waitFor();
        await page.reload({ waitUntil: "domcontentloaded" });
        await createAssistant.click();
        const nameField = page.getByLabel("Agent 名称", {exact: true});
        await nameField.fill("周末小帮手");
        await click("创建并试聊");
        const agentInput = page.getByLabel("发消息", {exact:true});
        await agentInput.fill("今天订会议室，周五整理材料");
        await agentInput.press("Enter");
        await page.locator(".chat-msg").filter({hasText:/今天订会议室/}).filter({hasText:/周五整理材料/}).nth(1).waitFor();
        page.once("dialog", dialog => dialog.accept());
        await click("重置体验");
        await page.getByRole("button", {name: "立即加入"}).waitFor();
        const resetState = await page.evaluate(() => ({
          history: window.firstRun.messages.length,
          organization: window.HandoffDemo.snapshot().org
        }));
        assert.deepEqual(resetState, { history: 0, organization: null });
      }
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
        await page.route(/^https?:/, route => route.abort());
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
        await click("立即加入");
        await click("使用示例账号登录");
        await page
          .getByRole("combobox", { name: "AI 引擎", exact: true })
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
        await page.getByRole("button", { name: "列一份行李清单" }).waitFor();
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
