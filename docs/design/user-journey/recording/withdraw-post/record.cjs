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
  expected = "52e560f32ae5ab235c687a87f5cbda0e82205467f486eb80c28f6b2885e76bae";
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
assert.equal(plan.scenes.length, 6);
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
  z;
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
    if (new URL(req.url, "http://localhost").pathname != "/preview.html") {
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
    assert.equal((await snapshot(z)).saved[ids.p1], true);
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
    await a.waitForTimeout(2800);
    await move(a, 1780, 830);
    await capture(a, "Alice");
    let e = await visible("original.visible", a, post(a), {
      postId: ids.p1,
      commentId: ids.m1,
      priorShareLinkSaved: true,
      zhouSaved: true,
    });
    cue("original", e, "Alice 已发布的小结下，\n已有小周的留言。", 3);
    await photo(a, "00-original");
    await waitUntil(3.5);
    await click(
      a,
      post(a).locator('summary[aria-label="更多"]'),
      "delete.more",
    );
    await waitUntil(4.5);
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
    await waitUntil(10);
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
    cue("cancelled", e, "取消后，原文仍在。\n小周的留言也保留。", 3.5);
    await photo(a, "02-cancelled");
    await waitUntil(14);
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
    await waitUntil(17);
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
    cue("deleted", e, "确认删除，\n原帖退出“全部”列表。", 3.5);
    await photo(a, "03-deleted-all");
    await waitUntil(22);
    await capture(z, "小周");
    e = await visible(
      "actor.zhou.visible",
      z,
      z.getByRole("navigation", { name: "第5支试玩" }),
    );
    cue("zhou-handoff", e, "换到小周，\n核对收藏和旧链接。", 3);
    await waitUntil(25.5);
    await choose(z, "我的收藏");
    e = await deleted(z, "saved.old_deleted.visible");
    cue("saved-deleted", e, "从收藏打开原帖，\n只见“已删除”占位。", 3.8);
    await photo(z, "04-saved-deleted");
    await waitUntil(30);
    await mark("old_link.open", z, null, {
      method: "browser navigation to the exact previously copied URL",
    });
    await z.goto(oldLink, { waitUntil: "domcontentloaded" });
    assert.equal(
      (await z.evaluate(() => MobeWithdrawPreview.status())).viewer,
      "zhou",
    );
    assert.equal(new URL(z.url()).hash, oldHash);
    e = await deleted(z, "old_link.deleted.visible");
    cue("link-deleted", e, "事先保存的旧链接，\n也只显示“已删除”。", 4);
    await photo(z, "05-link-deleted");
    await waitUntil(35);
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
    await waitUntil(42);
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
    await waitUntil(47);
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
    await waitUntil(52);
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
    await waitUntil(57);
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
    await waitUntil(61);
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
    await waitUntil(67);
    await capture(z, "小周");
    await choose(z, "我的收藏");
    e = await deleted(z, "saved.still_points_to_original");
    assert.equal((await snapshot(z)).saved[ids.p1], true);
    cue("old-favorite", e, "原收藏仍指向\n已删除的旧动态。", 3.5);
    await photo(z, "09-old-favorite-stays");
    await waitUntil(72);
    await mark("old_link.reopen", z, null, {
      method: "browser navigation to the exact previously copied URL",
    });
    await z.goto(oldLink, { waitUntil: "domcontentloaded" });
    assert.equal(
      (await z.evaluate(() => MobeWithdrawPreview.status())).viewer,
      "zhou",
    );
    assert.equal(new URL(z.url()).hash, oldHash);
    e = await deleted(z, "old_link.still_points_to_original");
    cue("old-link-stays", e, "旧链接仍指向\n已删除的旧动态。", 3.5);
    await waitUntil(77);
    await choose(z, "全部");
    await post(z).waitFor({ state: "detached" });
    await post(z, ids.p2).scrollIntoViewIfNeeded();
    e = await visible("new_post.no_old_relations", z, post(z, ids.p2), {
      postId: ids.p2,
      oldPostId: ids.p1,
      replyCount: 0,
      saved: false,
    });
    const last = await snapshot(z);
    assert.equal(last.saved[ids.p2], undefined);
    assert.equal(last.posts.find((p) => p.id === ids.p2).replies, 0);
    assert.equal(await post(z, ids.p2).locator(".feed-reply").count(), 0);
    assert.equal(last.saved[ids.p1], true);
    cue("independent-new-post", e, "新动态没有继承\n旧帖的回复和收藏。", 6);
    await photo(z, "10-new-post-independent");
    await move(z, 1780, 830);
    await waitUntil(86);
    const end = await now(z);
    await mark("recording.end", z, post(z, ids.p2));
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
        durationInFrames >= 60 * fps && durationInFrames <= 95 * fps,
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
        roleHandoff: "actual Alice and Zhou pages in the same isolated browser",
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
