"use strict";
// Real UI capture for the approved film-5 plan. No product state or message injection.
// Run node record.cjs --trial, or node record.cjs --record. FFmpeg and FFprobe must be available.
const fs = require("node:fs"),
  path = require("node:path"),
  os = require("node:os"),
  http = require("node:http"),
  crypto = require("node:crypto"),
  assert = require("node:assert/strict"),
  { spawnSync } = require("node:child_process");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const argv = process.argv.slice(2),
  arg = (k) => (argv.includes(k) ? argv[argv.indexOf(k) + 1] : null),
  record = !argv.includes("--trial");
assert(
  !(argv.includes("--record") && argv.includes("--trial")),
  "Choose --record or --trial.",
);
const source = path.resolve(
    arg("--prototype") || path.join(__dirname, "preview.html"),
  ),
  planFile = path.join(__dirname, "recording-plan.json"),
  hash = (p) =>
    crypto.createHash("sha256").update(fs.readFileSync(p)).digest("hex");
const sourceSha = hash(source),
  expected = "37fa0b8a93b46dc1ba18db5ef2582c6434940f38a430c63d0bbe400a5cdf6e48";
assert.equal(
  sourceSha,
  expected,
  "Use the approved exact preview; do not substitute a later candidate.",
);
const plan = JSON.parse(fs.readFileSync(planFile)),
  planSha = hash(planFile);
assert.equal(plan.id, "WithdrawPost");
assert.equal(plan.format.width, 1920);
assert.equal(plan.format.height, 1080);
assert.equal(plan.format.sound, false);
assert.equal(plan.scenes.length, 5);
assert.equal(
  planSha,
  "55e663cc66c026a7b5b2661925974fbf8b59405d2b43332afbdd956b7fc443b1",
  "Use the confirmed five-scene plan.",
);
const work = arg("--work-dir")
  ? path.resolve(arg("--work-dir"))
  : fs.mkdtempSync(path.join(os.tmpdir(), "mobe-delete-post-"));
assert(
  !fs.existsSync(work) || fs.readdirSync(work).length === 0,
  "Use a new or empty work directory.",
);
fs.mkdirSync(work, { recursive: true });
const fps = 25,
  width = 1920,
  height = 1080,
  events = [],
  frames = [],
  writes = [],
  cues = [],
  errors = [],
  ids = {
    p1: "film5-initial-post",
    r1: "seed:design:11",
    m1: "film5-original-feedback",
  };
let browser,
  server,
  session,
  activePage,
  actor = "Alice",
  origin = null,
  wallStart = null,
  mouse = { x: 1780, y: 830 },
  a,
  z,
  readonlyHTML = null;
function readonlyOldMessageHTML(url, title) {
  const escape = (text) =>
    String(text).replace(
      /[&<>"']/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[c],
    );
  return `<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>飞书会话 · Alice</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:white;color:#20242d;font:16px/1.6 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
header{height:76px;display:flex;align-items:center;gap:16px;padding:0 28px;border-bottom:1px solid #e6e9ef}
header strong{font-size:22px}.badge{padding:4px 12px;border-radius:24px;background:#edf3ff;color:#3262ba;font-size:14px}
.account{margin-left:auto;display:flex;gap:12px;align-items:center}.avatar{display:grid;place-items:center;flex:none;width:44px;height:44px;border-radius:14px;background:#e0e9ff;color:#2451a1;font-weight:600}
.layout{height:calc(100vh - 76px);display:grid;grid-template-columns:300px 1fr 360px}
.sidebar{background:#f4f6fa;padding:28px 18px;border-right:1px solid #e6e9ef}.side-label{font-size:13px;color:#7c8697;margin:0 12px 16px}
.thread{display:flex;gap:12px;padding:16px 14px;border-radius:12px;background:#e5edfb}.thread small{display:block;color:#79859a}
main{display:flex;flex-direction:column;min-width:0}.chat-head{padding:24px 40px;border-bottom:1px solid #e6e9ef}.chat-head h1{font-size:20px;margin:0}.chat-head p{font-size:13px;color:#7b8594;margin:3px 0 0}
.messages{flex:1;padding:36px 48px}.date{text-align:center;font-size:13px;color:#79859a;margin:0 0 28px}.message{display:flex;gap:14px}.body{max-width:720px}.by{font-size:14px;color:#6c7789;margin-bottom:8px}
.bubble{background:#f0f3f8;border:1px solid #e5eaf2;border-radius:16px;padding:18px 20px;min-width:460px}
.bubble p{margin:0 0 12px;font-size:16px}.link{display:block;text-decoration:none;color:#2456bd;cursor:pointer;font-size:19px;font-weight:600;line-height:1.6;max-width:700px}
.link:focus-visible{outline:3px solid #3370ff;outline-offset:5px}.source{display:block;margin-top:12px;color:#79859a;font-size:13px;font-weight:400}
footer{border-top:1px solid #e6e9ef;padding:24px 40px;color:#728098;background:#fafbfc;font-size:14px}
.aside{border-left:1px solid #edf0f5;background:#fafbfc;padding:28px}.aside h2{font-size:15px;margin:0 0 16px}.aside p{font-size:14px;color:#7b8594}.person{display:flex;gap:10px;align-items:center;padding:10px 0}
</style>
<header><strong>飞书 · 本地演示</strong><div class="account"><span class="avatar">周</span><b>小周</b></div></header>
<div class="layout"><aside class="sidebar"><div class="side-label">私聊</div><div class="thread"><span class="avatar">A</span><div><b>Alice</b><small>此前保存的旧消息</small></div></div></aside>
<main aria-label="只读会话"><div class="chat-head"><h1>Alice</h1></div><section class="messages" aria-label="聊天记录"><div class="date">此前</div><article class="message" data-message-id="old-p1-link"><span class="avatar">A</span><div class="body"><div class="by">Alice</div><div class="bubble"><p>这份设计评审小结，发你看一下。</p><a class="link" data-post-id="film5-initial-post" aria-label="打开旧消息中的原帖链接" href="${escape(url)}">${escape(title)}<span class="source">mobe 动态 · 打开原帖</span></a></div></div></article></section></main>
<aside class="aside"><h2>会话成员</h2><div class="person"><span class="avatar">A</span>Alice</div><div class="person"><span class="avatar">周</span>小周</div></aside></div>
<script>document.querySelector('a.link').addEventListener('click',function(event){sessionStorage.setItem('film5:readonly-old-message-click',JSON.stringify({href:this.href,isTrusted:event.isTrusted,messageId:'old-p1-link',postId:this.dataset.postId,epoch_s:(performance.timeOrigin+performance.now())/1000}));});</script>
</html>`;
}

const now = async (page) =>
    page.evaluate(() => (performance.timeOrigin + performance.now()) / 1000),
  frameAt = (t) => Math.max(0, Math.ceil(t * fps));
const cursor = () => {
  let node,
    x = 1780,
    y = 830;
  const paint = () => {
    if (!document.body) return requestAnimationFrame(paint);
    const dialog = document.querySelector("dialog[open]");
    if (!node || !node.isConnected) {
      node = document.createElement("div");
      node.id = "film-recording-cursor";
      node.setAttribute("aria-hidden", "true");
      node.style.cssText =
        "width:24px;height:30px;pointer-events:none;z-index:2147483647;filter:drop-shadow(0 1px 1px #0007)";
      node.innerHTML =
        '<svg width="24" height="30" viewBox="0 0 26 32"><path d="M2 1L2 25L8.6 18.7L13.4 30L18.4 27.7L13.4 16.8L23 16.8Z" fill="white" stroke="#1b1b20" stroke-width="1.8" stroke-linejoin="round"/></svg>';
    }
    const parent = dialog || document.body;
    if (node.parentNode !== parent) parent.append(node);
    const rect = dialog?.getBoundingClientRect(),
      px = dialog ? x - rect.left + dialog.scrollLeft : x,
      py = dialog ? y - rect.top + dialog.scrollTop : y;
    node.style.position = dialog ? "absolute" : "fixed";
    if (node.style.left !== px + "px") node.style.left = px + "px";
    if (node.style.top !== py + "px") node.style.top = py + "px";
    requestAnimationFrame(paint);
  };
  addEventListener(
    "mousemove",
    (e) => {
      x = e.clientX;
      y = e.clientY;
    },
    true,
  );
  requestAnimationFrame(paint);
};
const mark = async (event, page, loc, extra = {}) => {
  const epoch = await now(page),
    box = loc ? await loc.boundingBox() : null;
  const item = {
    event,
    actor,
    t: epoch - origin,
    frame: frameAt(epoch - origin),
    box,
    ...extra,
  };
  events.push(item);
  console.log(JSON.stringify({ event, actor, t: item.t.toFixed(3) }));
  return item;
};
const cue = (id, event, text, seconds = 4) =>
  cues.push({
    id,
    startFrame: event.frame + 9,
    endFrame: event.frame + 9 + Math.round(seconds * fps),
    text,
  });
const waitUntil = async (seconds) => {
  const wait = wallStart + seconds * (record ? 1 : 0.16) - Date.now() / 1000;
  if (wait > 0) await new Promise((r) => setTimeout(r, wait * 1000));
};
const move = async (page, x, y) => {
  await page.mouse.move(x, y, { steps: record ? 18 : 2 });
  mouse = { x, y };
};
const click = async (page, loc, event) => {
  assert.equal(await loc.count(), 1, event + " requires one control");
  await loc.scrollIntoViewIfNeeded();
  const box = await loc.boundingBox();
  assert(box);
  await move(page, box.x + box.width / 2, box.y + box.height / 2);
  const e = await mark(event, page, loc);
  await loc.click();
  e.endFrame = frameAt((await now(page)) - origin);
  return e;
};
const visible = async (event, page, loc, extra = {}) => {
  await loc.waitFor();
  const box = await loc.boundingBox();
  assert(
    box &&
      box.x >= -1 &&
      box.y >= -1 &&
      box.x + box.width <= width + 1 &&
      box.y + box.height <= height + 1,
    event + " must be inside the full viewport",
  );
  return mark(event, page, loc, extra);
};
const snapshot = (page) => page.evaluate(() => MobeAliceFeed.snapshot()),
  post = (page, id = ids.p1) =>
    page.locator('article[data-post-id="' + id + '"]'),
  r1 = (page) => page.locator('.chat-msg[data-message-id="' + ids.r1 + '"]');
const photo = (page, name) =>
  page.screenshot({ path: path.join(work, name + ".png") });
async function capture(page, nextActor) {
  if (session) {
    await session.send("Page.stopScreencast");
    await session.detach();
    session = null;
  }
  activePage = page;
  actor = nextActor;
  await page.bringToFront();
  if (!record) {
    if (origin === null) {
      origin = await now(page);
      wallStart = Date.now() / 1000;
    }
    return;
  }
  session = await page.context().newCDPSession(page);
  session.on("Page.screencastFrame", (f) => {
    const file = String(frames.length).padStart(6, "0") + ".png";
    frames.push({ file, epoch_s: f.metadata.timestamp, actor: nextActor });
    if (origin === null) {
      origin = f.metadata.timestamp;
      wallStart = Date.now() / 1000;
    }
    writes.push(
      fs.promises.writeFile(
        path.join(work, file),
        Buffer.from(f.data, "base64"),
      ),
    );
    session
      ?.send("Page.screencastFrameAck", { sessionId: f.sessionId })
      .catch(() => {});
  });
  await session.send("Page.startScreencast", {
    format: "png",
    maxWidth: width,
    maxHeight: height,
    everyNthFrame: 1,
  });
  while (!frames.some((f) => f.actor === nextActor))
    await page.waitForTimeout(20);
}
async function choose(page, label) {
  await click(page, page.locator('summary[aria-label="筛选"]'), "filter.open");
  await click(
    page,
    page.getByRole("button", { name: label, exact: true }),
    "filter." + label,
  );
}
async function deleted(page, event) {
  const node = post(page);
  await node.getByText("这条动态已删除。", { exact: true }).waitFor();
  assert.equal(
    await node.getByRole("button", { name: "评论", exact: true }).count(),
    0,
  );
  assert.equal(await node.locator(".feed-reply").count(), 0);
  assert.equal(
    await page
      .getByRole("textbox", { name: "续写这段对话", exact: true })
      .count(),
    0,
  );
  assert(!(await node.innerText()).includes(ids.originalSummary));
  return visible(event, page, node, {
    postId: ids.p1,
    bodyVisible: false,
    commentEditorVisible: false,
  });
}
(async () => {
  const bytes = fs.readFileSync(source);
  server = http.createServer((req, res) => {
    const route = new URL(req.url, "http://localhost").pathname;
    if (route === "/feishu-readonly.html" && readonlyHTML) {
      res.writeHead(200, {
        "Content-Type": "text/html;charset=utf-8",
        "Cache-Control": "no-store",
      });
      res.end(readonlyHTML);
      return;
    }
    if (route != "/preview.html") {
      res.writeHead(404).end();
      return;
    }
    res.writeHead(200, {
      "Content-Type": "text/html;charset=utf-8",
      "Cache-Control": "no-store",
    });
    res.end(bytes);
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const base = "http://127.0.0.1:" + server.address().port + "/preview.html";
  browser = await chromium.launch({
    args: [
      "--disable-background-timer-throttling",
      "--disable-renderer-backgrounding",
    ],
  });
  const context = await browser.newContext({
    viewport: { width, height },
    deviceScaleFactor: 1,
    locale: "zh-CN",
    timezoneId: "Asia/Singapore",
    permissions: ["clipboard-read", "clipboard-write"],
  });
  await context.route("**/*", (r) =>
    new URL(r.request().url()).hostname === "127.0.0.1"
      ? r.continue()
      : r.abort(),
  );
  await context.addInitScript(cursor);
  a = await context.newPage();
  z = await context.newPage();
  for (const p of [a, z]) {
    p.setDefaultTimeout(8000);
    p.on("pageerror", (e) => errors.push(e.message));
  }
  try {
    await a.goto(base + "?viewer=alice", { waitUntil: "domcontentloaded" });
    await z.goto(base + "?viewer=zhou&org=Acme", {
      waitUntil: "domcontentloaded",
    });
    await post(a).waitFor();
    await post(z).waitFor();
    assert.equal(
      await post(z).locator('summary[aria-label="更多"]').count(),
      0,
    );
    ids.originalSummary = (await snapshot(a)).posts.find(
      (p) => p.id === ids.p1,
    ).summary;
    assert.equal(
      await post(a)
        .locator('.feed-reply[data-message-id="' + ids.m1 + '"]')
        .count(),
      1,
    );
    await a.bringToFront();
    await post(a).getByRole("button", { name: "分享", exact: true }).click();
    await a.getByRole("status").filter({ hasText: "链接已复制。" }).waitFor();
    const oldLink = await a.evaluate(() => navigator.clipboard.readText());
    assert.equal(
      JSON.parse(Buffer.from(new URL(oldLink).hash.slice(11), "base64url")).post
        .id,
      ids.p1,
    );
    const oldHash = new URL(oldLink).hash;
    ids.oldLinkSha256 = crypto
      .createHash("sha256")
      .update(oldHash)
      .digest("hex");
    readonlyHTML = readonlyOldMessageHTML(
      oldLink,
      (await snapshot(a)).posts.find((p) => p.id === ids.p1).title,
    );
    fs.writeFileSync(path.join(work, "feishu-readonly.html"), readonlyHTML);
    await z.goto(base.replace("/preview.html", "/feishu-readonly.html"), {
      waitUntil: "domcontentloaded",
    });
    assert.equal(
      await z.locator("button,input,textarea,[contenteditable=true]").count(),
      0,
    );
    assert.equal(
      await z
        .getByRole("link", { name: "打开旧消息中的原帖链接" })
        .getAttribute("href"),
      oldLink,
    );
    await a.bringToFront();
    await a.waitForTimeout(2800);
    await move(a, 1780, 830);
    await capture(a, "Alice");
    let e = await visible("original.visible", a, post(a), {
      postId: ids.p1,
      commentId: ids.m1,
      priorShareLinkSaved: true,
    });
    cue("original", e, "Alice 已发布的小结下，\n已有小周的留言。", 3);
    await photo(a, "00-original");
    await waitUntil(2);
    await click(
      a,
      post(a).locator('summary[aria-label="更多"]'),
      "delete.more",
    );
    await waitUntil(3);
    await click(
      a,
      post(a).getByRole("button", { name: "删除动态", exact: true }),
      "delete.request",
    );
    const dialog = a.getByRole("dialog", { name: "删除动态确认" });
    e = await visible("delete.confirmation.visible", a, dialog);
    assert.equal(
      (await dialog.innerText()).replace(/\s+/g, " ").trim(),
      "删除这条动态？ 删除后不能重新发布。 取消 确认删除",
    );
    cue("cancel-first", e, "删除后不能重新发布。", 4);
    await photo(a, "01-confirm-cancel");
    const before = await snapshot(a);
    await waitUntil(7.5);
    await click(
      a,
      dialog.getByRole("button", { name: "取消", exact: true }),
      "delete.cancel",
    );
    assert.deepEqual(await snapshot(a), before);
    e = await visible("cancel.original.preserved", a, post(a));
    assert.equal(
      await post(a)
        .locator('.feed-reply[data-message-id="' + ids.m1 + '"]')
        .count(),
      1,
    );
    cue("cancelled", e, "取消后，原文仍在。\n小周的留言也保留。", 2.4);
    await photo(a, "02-cancelled");
    await waitUntil(10.4);
    await click(
      a,
      post(a).locator('summary[aria-label="更多"]'),
      "delete.more.again",
    );
    await click(
      a,
      post(a).getByRole("button", { name: "删除动态", exact: true }),
      "delete.request.again",
    );
    await dialog.waitFor();
    await waitUntil(12.5);
    await click(
      a,
      dialog.getByRole("button", { name: "确认删除", exact: true }),
      "delete.confirm",
    );
    await post(a).waitFor({ state: "detached" });
    e = await mark("all.deleted_post.absent", a, null, {
      postId: ids.p1,
      renderedCount: await post(a).count(),
    });
    await photo(a, "03-deleted-all");
    await waitUntil(13.7);
    await capture(z, "小周");
    const oldMessageLink = z.getByRole("link", {
      name: "打开旧消息中的原帖链接",
    });
    e = await visible(
      "feishu.readonly_old_message.visible",
      z,
      z.locator('[data-message-id="old-p1-link"]'),
      { postId: ids.p1, readonly: true, remoteSend: false },
    );
    cue("feishu-old-message", e, "小周查看飞书演示中的\n一条旧消息。", 2.2);
    await photo(z, "04-feishu-readonly");
    await waitUntil(16.5);
    const navigation = z.waitForURL(
      (url) => url.pathname === "/preview.html" && url.hash === oldHash,
    );
    await click(z, oldMessageLink, "feishu.old_message.link_click");
    await navigation;
    const clickRecord = JSON.parse(
      await z.evaluate(() =>
        sessionStorage.getItem("film5:readonly-old-message-click"),
      ),
    );
    assert.equal(clickRecord.href, oldLink);
    assert.equal(clickRecord.isTrusted, true);
    assert.equal(clickRecord.postId, ids.p1);
    await mark("feishu.old_message.actual_navigation", z, null, {
      ...clickRecord,
      href: undefined,
      oldLinkSha256: ids.oldLinkSha256,
    });
    assert.equal(
      (await z.evaluate(() => MobeWithdrawPreview.status())).viewer,
      "zhou",
    );
    e = await deleted(z, "old_link.deleted.visible");
    cue("link-deleted", e, "点击先前保存的链接，\n原帖已显示“已删除”。", 3);
    await photo(z, "05-link-deleted");
    await waitUntil(20.5);
    await capture(a, "Alice");
    e = await mark(
      "actor.alice.visible",
      a,
      a.getByRole("navigation", { name: "第5支试玩" }),
    );
    await click(
      a,
      a.locator(".side").getByRole("button", { name: /^设计评审群/ }),
      "source.group.open",
    );
    await r1(a).scrollIntoViewIfNeeded();
    const oldMessage = a.locator('.chat-msg[data-message-id="' + ids.m1 + '"]');
    await oldMessage.scrollIntoViewIfNeeded();
    e = await visible("source.readonly.visible", a, r1(a), {
      sourceId: ids.r1,
    });
    assert.equal(
      await r1(a).locator("[data-recap-deleted]").innerText(),
      "动态已删除",
    );
    assert.equal(
      await r1(a)
        .getByRole("button", { name: /分享到动态|查看动态|重新发布/ })
        .count(),
      0,
    );
    await visible("source.original_comment.visible", a, oldMessage, {
      commentId: ids.m1,
      text: await oldMessage.innerText(),
    });
    cue("source-kept", e, "原群小结和留言保留，\n原卡不可再发布。", 5);
    await photo(a, "06-source-readonly");
    await waitUntil(25.5);
    const input = a.locator('input[aria-label="发消息"]');
    await click(a, input, "new_progress.focus");
    const first = "新的进展：键盘导航检查已完成。";
    await input.pressSequentially(first, { delay: record ? 65 : 2 });
    await input.press("Enter");
    e = await mark("new_progress.first.sent", a, null, { text: first });
    await a.waitForFunction(
      (text) =>
        MobeAliceFeed.snapshot().threads.design.some((m) => m.text === text),
      first,
    );
    cue("new-progress", e, "Alice 补充\n本轮的新进展。", 4);
    await waitUntil(28.5);
    const second = "下一步补充焦点顺序和错误提示的验证。";
    await click(a, input, "new_progress.second.focus");
    await input.pressSequentially(second, { delay: record ? 58 : 2 });
    await input.press("Enter");
    await a.waitForFunction(
      (text) =>
        MobeAliceFeed.snapshot().threads.design.some((m) => m.text === text),
      second,
    );
    await mark("new_progress.second.sent", a, null, { text: second });
    await waitUntil(31.5);
    const priorCards = new Set(
      (await snapshot(a)).threads.design
        .filter((m) => m.recap)
        .map((m) => m.id),
    );
    await click(
      a,
      a.getByRole("button", { name: "总结新消息", exact: true }),
      "summary.request",
    );
    await a.getByRole("button", { name: "正在总结…", exact: true }).waitFor();
    await visible(
      "summary.busy.visible",
      a,
      a.getByRole("button", { name: "正在总结…", exact: true }),
    );
    await a.waitForFunction(
      (old) =>
        MobeAliceFeed.snapshot().threads.design.some(
          (m) => m.recap && !old.includes(m.id),
        ),
      [...priorCards],
    );
    const r2 = (await snapshot(a)).threads.design.find(
      (m) => m.recap && !priorCards.has(m.id),
    );
    assert(r2 && r2.id !== ids.r1);
    ids.r2 = r2.id;
    assert.equal(r2.postId, null);
    assert(r2.recap.summary.includes("键盘导航"));
    const newCard = a.locator('.chat-msg[data-message-id="' + ids.r2 + '"]');
    await newCard.scrollIntoViewIfNeeded();
    e = await visible("new_card.unpublished.visible", a, newCard, {
      sourceId: ids.r2,
    });
    cue("new-card", e, "Research 生成新小结，\n仍需手动发布。", 3.5);
    await photo(a, "07-new-unpublished");
    await waitUntil(36.4);
    await click(
      a,
      newCard.getByRole("button", { name: "分享到动态", exact: true }),
      "new_card.publish",
    );
    ids.p2 = (await snapshot(a)).threads.design.find(
      (m) => m.id === ids.r2,
    ).postId;
    assert(ids.p2 && ids.p2 !== ids.p1);
    const fresh = (await snapshot(a)).posts.find((p) => p.id === ids.p2);
    assert.equal(fresh.replies, 0);
    assert.equal(fresh.parentPostId, null);
    e = await mark("new_post.persisted", a, newCard, {
      postId: ids.p2,
      sourceId: ids.r2,
      oldPostId: ids.p1,
    });
    cue("published", e, "Alice 从新卡\n手动发布新动态。", 3.5);
    await waitUntil(39.5);
    await click(
      a,
      newCard.getByRole("button", { name: "查看动态", exact: true }),
      "new_post.view",
    );
    await post(a, ids.p2).waitFor();
    e = await visible("new_post.visible", a, post(a, ids.p2), {
      postId: ids.p2,
    });
    assert.equal(await post(a).count(), 0);
    cue("new-source", e, "新动态来自新小结，\n原卡仍不可发布。", 4);
    await photo(a, "08-new-post");
    assert.equal(await post(a, ids.p2).locator(".feed-reply").count(), 0);
    await move(a, 1780, 830);
    await waitUntil(47);
    const end = await now(a);
    await mark("recording.end", a, post(a, ids.p2));
    if (session) {
      await session.send("Page.stopScreencast");
      await session.detach();
      session = null;
    }
    await Promise.all(writes);
    assert.deepEqual(errors, []);
    assert.equal(hash(source), sourceSha);
    assert.equal(hash(planFile), planSha);
    const durationInFrames = Math.ceil((end - origin) * fps);
    if (record)
      assert(
        durationInFrames >= 38 * fps && durationInFrames <= 60 * fps,
        "Retiming is needed; never trim away the proof.",
      );
    for (let i = 0; i < cues.length; i++) {
      if (i + 1 < cues.length)
        cues[i].endFrame = Math.min(cues[i].endFrame, cues[i + 1].startFrame);
      cues[i].endFrame = Math.min(cues[i].endFrame, durationInFrames);
      assert(cues[i].startFrame < cues[i].endFrame);
    }
    const evidence = {
      fps,
      width,
      height,
      durationInFrames,
      cues,
      events,
      observedIds: ids,
      source: {
        prototype: "preview.html",
        prototypeSha256: sourceSha,
        planSha256: planSha,
        recordingScriptSha256: hash(__filename),
        mode: record ? "real CDP capture" : "UI rehearsal only",
        camera: "fixed full viewport",
        roleHandoff:
          "Alice product page → Zhou read-only local Feishu demo → Alice product page",
        readonlyFixture: "record.cjs#readonlyOldMessageHTML",
        readonlyFixtureSha256: crypto
          .createHash("sha256")
          .update(readonlyHTML)
          .digest("hex"),
        realFeishuSend: false,
        offlineBoundary:
          "same-browser prototype state; no remote revocation service",
      },
      pageErrors: errors,
    };
    fs.writeFileSync(
      path.join(work, "events.json"),
      JSON.stringify(evidence, null, 2),
    );
    if (record) {
      assert(frames.length > 100, "A screenshot album is not acceptable.");
      const ordered = frames.slice().sort((x, y) => x.epoch_s - y.epoch_s);
      const concat = ["ffconcat version 1.0"];
      for (let i = 0; i < ordered.length; i++) {
        const dt = (ordered[i + 1]?.epoch_s || end) - ordered[i].epoch_s;
        if (dt <= 0) continue;
        concat.push(
          "file '" + ordered[i].file + "'",
          "option framerate 1000",
          "duration " + dt.toFixed(6),
        );
      }
      concat.push(
        "file '" + ordered.at(-1).file + "'",
        "option framerate 1000",
      );
      fs.writeFileSync(
        path.join(work, "frames.ffconcat"),
        concat.join("\n") + "\n",
      );
      fs.writeFileSync(
        path.join(work, "frames.json"),
        JSON.stringify({ origin, end, frames: ordered }, null, 2),
      );
      const raw = path.join(work, "withdraw-post.webm");
      const run = spawnSync(
        "ffmpeg",
        [
          "-y",
          "-v",
          "error",
          "-f",
          "concat",
          "-safe",
          "0",
          "-i",
          path.join(work, "frames.ffconcat"),
          "-vf",
          "fps=25",
          "-frames:v",
          String(durationInFrames),
          "-c:v",
          "libvpx-vp9",
          "-b:v",
          "0",
          "-crf",
          "22",
          "-cpu-used",
          "4",
          "-row-mt",
          "1",
          "-threads",
          "4",
          "-pix_fmt",
          "yuv420p",
          "-an",
          raw,
        ],
        { stdio: "inherit" },
      );
      assert.equal(run.status, 0);
      const probe = JSON.parse(
        spawnSync(
          "ffprobe",
          [
            "-v",
            "error",
            "-count_frames",
            "-show_streams",
            "-show_format",
            "-of",
            "json",
            raw,
          ],
          { encoding: "utf8" },
        ).stdout,
      );
      assert.equal(probe.streams.length, 1);
      const video = probe.streams[0];
      assert.equal(video.codec_type, "video");
      assert.equal(video.width, width);
      assert.equal(video.height, height);
      assert.equal(video.r_frame_rate, "25/1");
      assert.equal(Number(video.nb_read_frames), durationInFrames);
      fs.mkdirSync(path.join(__dirname, "public"), { recursive: true });
      fs.copyFileSync(raw, path.join(__dirname, "public/withdraw-post.webm"));
      evidence.source.assetSha256 = hash(raw);
      evidence.source.capturedFrames = frames.length;
      fs.writeFileSync(
        path.join(__dirname, "timeline.json"),
        JSON.stringify(evidence, null, 2) + "\n",
      );
      console.log(
        JSON.stringify(
          {
            asset: "public/withdraw-post.webm",
            sha256: hash(raw),
            seconds: durationInFrames / fps,
            frames: durationInFrames,
            timelineSha256: hash(path.join(__dirname, "timeline.json")),
            work,
          },
          null,
          2,
        ),
      );
    } else console.log("TRIAL PASSED " + work);
  } catch (error) {
    await activePage
      ?.screenshot({ path: path.join(work, "failure.png") })
      .catch(() => {});
    fs.writeFileSync(
      path.join(work, "failure.json"),
      JSON.stringify({ error: error.stack, events, observedIds: ids }, null, 2),
    );
    throw error;
  } finally {
    if (session) await session.send("Page.stopScreencast").catch(() => {});
    await Promise.allSettled(writes);
    await browser.close();
    server.close();
  }
})().catch((error) => {
  console.error(error.stack);
  process.exitCode = 1;
});
