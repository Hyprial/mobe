const fs = require("node:fs"),
  path = require("node:path"),
  http = require("node:http"),
  assert = require("node:assert/strict"),
  crypto = require("node:crypto"),
  { spawnSync } = require("node:child_process");
const { chromium } = require(
  require.resolve("playwright", {
    paths: [
      process.env.MOBE_DEPENDENCIES ||
        path.resolve(__dirname, "../../../withdraw-post"),
    ],
  }),
);
const root = __dirname,
  trial = process.argv.includes("--trial"),
  out = path.join(root, trial ? "trial-2" : "capture");
assert(!fs.existsSync(out), "Use a fresh output directory");
fs.mkdirSync(out, { recursive: true });
const hash = (p) =>
    crypto.createHash("sha256").update(fs.readFileSync(p)).digest("hex"),
  source = path.join(root, "preview.html"),
  sourceSha = hash(source),
  btn = (p, name) => p.getByRole("button", { name, exact: true }),
  snapshot = (p) => p.evaluate(() => HandoffDemo.snapshot());
let active = null,
  session = null,
  origin = 0,
  frames = [],
  writes = [],
  events = [],
  all = [],
  actor = "Alice",
  segment = null,
  dir = null;
const fps = 25;
const now = (p) =>
  p.evaluate(() => (performance.timeOrigin + performance.now()) / 1000);
const pause = (p, ms) => p.waitForTimeout(trial ? Math.max(30, ms * 0.07) : ms);
async function mark(p, event, loc, extra = {}) {
  const t = (await now(p)) - origin,
    e = {
      event,
      actor,
      t,
      frame: Math.ceil(t * fps),
      locator: loc ? loc.toString() : null,
      box: loc ? await loc.boundingBox() : null,
      ...extra,
    };
  events.push(e);
  console.log(JSON.stringify({ segment, event, t: +t.toFixed(3) }));
  return e;
}
async function click(p, loc, event) {
  await loc.scrollIntoViewIfNeeded();
  const b = await loc.boundingBox();
  await p.mouse.move(b.x + b.width / 2, b.y + b.height / 2, {
    steps: trial ? 1 : 12,
  });
  await mark(p, event, loc);
  await loc.click();
}
async function type(p, loc, text, event) {
  await mark(p, event + ".begin", loc, { text });
  await loc.pressSequentially(text, { delay: trial ? 2 : 70 });
  await mark(p, event + ".complete", loc, { text });
}
async function stopCamera() {
  if (session) {
    await session.send("Page.stopScreencast");
    await session.detach();
    session = null;
  }
  await Promise.all(writes);
}
async function camera(p, who) {
  await stopCamera();
  actor = who;
  active = p;
  await p.bringToFront();
  if (trial) {
    if (!origin) origin = await now(p);
    return;
  }
  const cd = await p.context().newCDPSession(p);
  session = cd;
  const count = frames.length;
  cd.on("Page.screencastFrame", (f) => {
    if (!origin) origin = f.metadata.timestamp;
    const file = String(frames.length).padStart(6, "0") + ".png";
    frames.push({ file, time: f.metadata.timestamp, actor });
    writes.push(
      fs.promises.writeFile(
        path.join(dir, file),
        Buffer.from(f.data, "base64"),
      ),
    );
    cd.send("Page.screencastFrameAck", { sessionId: f.sessionId }).catch(
      () => {},
    );
  });
  await cd.send("Page.startScreencast", {
    format: "png",
    maxWidth: 1920,
    maxHeight: 1080,
    everyNthFrame: 1,
  });
  while (frames.length === count) await p.waitForTimeout(20);
}
async function begin(p, id, who) {
  segment = id;
  dir = path.join(out, id);
  fs.mkdirSync(dir, { recursive: true });
  frames = [];
  writes = [];
  events = [];
  origin = 0;
  await camera(p, who);
  await mark(p, "segment.begin", null);
}
function probe(p) {
  return JSON.parse(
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
        p,
      ],
      { encoding: "utf8" },
    ).stdout,
  );
}
async function end(p, ids = {}) {
  const finish = await now(p);
  await stopCamera();
  const durationInFrames = Math.ceil((finish - origin) * fps),
    meta = {
      id: segment,
      fps,
      width: 1920,
      height: 1080,
      durationInFrames,
      seconds: durationInFrames / fps,
      events,
      ids,
      sourceSha256: sourceSha,
      recordScriptSha256: hash(__filename),
    };
  fs.writeFileSync(
    path.join(dir, "events.json"),
    JSON.stringify(meta, null, 2) + "\n",
  );
  if (!trial) {
    const list = ["ffconcat version 1.0"];
    for (let i = 0; i < frames.length; i++) {
      const dt = (frames[i + 1]?.time || finish) - frames[i].time;
      if (dt > 0)
        list.push(
          "file '" + frames[i].file + "'",
          "option framerate 1000",
          "duration " + dt.toFixed(6),
        );
    }
    list.push("file '" + frames.at(-1).file + "'", "option framerate 1000");
    fs.writeFileSync(path.join(dir, "frames.ffconcat"), list.join("\n") + "\n");
    fs.writeFileSync(
      path.join(dir, "frames.json"),
      JSON.stringify({ origin, finish, frames }, null, 2) + "\n",
    );
    const file = path.join(root, segment + ".mp4"),
      r = spawnSync(
        "ffmpeg",
        [
          "-v",
          "error",
          "-y",
          "-f",
          "concat",
          "-safe",
          "0",
          "-i",
          path.join(dir, "frames.ffconcat"),
          "-vf",
          "fps=25,tpad=stop_mode=clone:stop_duration=0.1",
          "-frames:v",
          String(durationInFrames),
          "-c:v",
          "libx264",
          "-crf",
          "18",
          "-preset",
          "fast",
          "-pix_fmt",
          "yuv420p",
          "-an",
          file,
        ],
        { stdio: "inherit" },
      );
    assert.equal(r.status, 0);
    const q = probe(file);
    assert.equal(q.streams.length, 1);
    assert.equal(q.streams[0].width, 1920);
    assert.equal(q.streams[0].height, 1080);
    assert.equal(+q.streams[0].nb_read_frames, durationInFrames);
    meta.file = path.basename(file);
    meta.sha256 = hash(file);
  }
  all.push(meta);
  return meta;
}
async function memberPage(p) {
  await btn(p, "打开对象面板").click();
  await btn(p, "＋ 添加成员").click();
}
async function management(p) {
  await memberPage(p);
  await btn(p, "群成员与 Agent 申请").click();
}
async function send(p, text, event) {
  const input = p.locator('input[aria-label="发消息"]');
  await type(p, input, text, event + ".input");
  await click(p, btn(p, "发送"), event + ".send");
}
const feed = (p) => p.evaluate(() => MobeAliceFeed.snapshot());
const post = (p, id) => p.locator('article[data-post-id="' + id + '"]');
const card = (p, id) => p.locator('.chat-msg[data-message-id="' + id + '"]');
async function note(p, name, loc, data = {}) {
  await loc.waitFor();
  await loc.scrollIntoViewIfNeeded();
  await mark(p, name, loc, data);
  await p.screenshot({ path: path.join(dir, name + ".png") });
}
async function reply(p, id, text, event) {
  await click(
    p,
    post(p, id).getByRole("button", { name: "评论", exact: true }),
    event + ".open",
  );
  const input = p.getByRole("textbox", { name: "续写这段对话", exact: true });
  await type(p, input, text, event + ".input");
  await input.press("Enter");
  await p.mouse.move(1780, 830, { steps: 12 });
}
(async () => {
  const bytes = fs.readFileSync(source),
    server = http.createServer((req, res) => {
      res.writeHead(200, { "Content-Type": "text/html;charset=utf-8" });
      res.end(bytes);
    });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const url = "http://127.0.0.1:" + server.address().port + "/preview.html";
  const browser = await chromium.launch({
      args: [
        "--disable-background-timer-throttling",
        "--disable-renderer-backgrounding",
      ],
    }),
    context = await browser.newContext({
      viewport: { width: 1920, height: 1080 },
      deviceScaleFactor: 1,
      locale: "zh-CN",
    });
  await context.route("**/*", (r) =>
    new URL(r.request().url()).hostname === "127.0.0.1"
      ? r.continue()
      : r.abort(),
  );
  await context.addInitScript(require("./cursor.cjs"));
  const errors = [],
    a = await context.newPage(),
    z = await context.newPage();
  for (const p of [a, z]) {
    p.setDefaultTimeout(10000);
    p.on("pageerror", (e) => errors.push(e.message));
  }
  try {
    await a.goto(url + "?viewer=alice", { waitUntil: "domcontentloaded" });
    await z.goto(url + "?viewer=zhou&org=Acme", {
      waitUntil: "domcontentloaded",
    });
    const front = await snapshot(a),
      meeting = front.messages.find(
        (m) => m.author === "zhou" && /明早.*原型/.test(m.text),
      );
    assert(meeting);
    assert.equal(front.org.name, "Acme");
    assert(front.members.includes("code"));
    const originalMessages = front.messages.map((m) => m.id);
    await a.bringToFront();
    await card(a, meeting.id).scrollIntoViewIfNeeded();
    await begin(a, "D-alice-summary-publish", "Alice");
    await note(a, "meeting.previous.visible", card(a, meeting.id), {
      id: meeting.id,
      text: meeting.text,
      author: "小周",
      groupId: front.group.id,
      offlineContinuation: true,
    });
    await pause(a, 2000);
    await click(a, btn(a, "总结新消息"), "summary.request");
    await a.waitForFunction(() =>
      MobeAliceFeed.snapshot().threads.handoff.some((m) => m.recap),
    );
    let f = await feed(a),
      r1 = f.threads.handoff.find((m) => m.recap);
    assert.equal(r1.from, "research");
    assert(r1.recapSourceIds.includes(meeting.id));
    assert(r1.recap.summary.includes("2 天"));
    await note(a, "summary.result.visible", card(a, r1.id), {
      cardId: r1.id,
      summary: r1.recap.summary,
      sourceMessageIds: r1.recapSourceIds,
    });
    await pause(a, 6000);
    assert.equal((await feed(a)).posts.length, 0);
    await click(
      a,
      card(a, r1.id).getByRole("button", { name: "分享到动态", exact: true }),
      "summary.publish",
    );
    await a.waitForFunction(() => MobeAliceFeed.snapshot().posts.length === 1);
    let p1 = (await feed(a)).posts[0];
    assert.equal(p1.by, "me");
    assert.equal((await feed(a)).threads[p1.conv][p1.mid].id, r1.id);
    await pause(a, 2000);
    await click(
      a,
      card(a, r1.id).getByRole("button", { name: "查看动态", exact: true }),
      "summary.view_post",
    );
    await note(a, "original_post.visible", post(a, p1.id), {
      postId: p1.id,
      cardId: r1.id,
      author: "Alice",
      summary: p1.summary,
    });
    await pause(a, 4000);
    await end(a, {
      p1,
      r1,
      groupId: front.group.id,
      initialMessageIds: originalMessages,
    });
    await z.waitForFunction(
      (id) => MobeDec8Unread.status().unreadIds.includes(id),
      p1.id,
    );
    await begin(z, "E-zhou-reads-same-post", "小周");
    await note(z, "feed.dot.visible", z.locator("[data-dec8-feed-dot]"), {
      postId: p1.id,
    });
    await pause(z, 2400);
    await click(
      z,
      z
        .locator("aside.side button")
        .filter({ has: z.getByText("动态", { exact: true }) }),
      "feed.open",
    );
    await note(z, "same_post.unread.visible", post(z, p1.id), {
      postId: p1.id,
      summary: p1.summary,
    });
    assert.equal(
      (await feed(z)).posts.find((p) => p.id === p1.id).summary,
      p1.summary,
    );
    await pause(z, 5000);
    await z.waitForFunction(
      (id) => MobeDec8Unread.status().readIds.includes(id),
      p1.id,
    );
    await mark(z, "same_post.read", post(z, p1.id), {
      postId: p1.id,
      unread: await z.evaluate(() => MobeDec8Unread.status()),
    });
    await end(z, {
      postId: p1.id,
      groupId: front.group.id,
      sourceCardId: r1.id,
    });
    await a.bringToFront();
    await begin(a, "F-alice-reply-and-source", "Alice");
    const text = "明早看原型时，也看一下共享记忆怎么更新";
    await reply(a, p1.id, text, "alice.reply");
    await a.waitForFunction(
      (t) => MobeAliceFeed.snapshot().threads.handoff.some((m) => m.text === t),
      text,
    );
    const m1 = (await feed(a)).threads.handoff.find((m) => m.text === text);
    assert.equal(m1.from, "me");
    assert.equal(m1.quote.id, r1.id);
    assert.equal(m1.replyPostId, p1.id);
    await note(
      a,
      "alice.reply.same_message",
      post(a, p1.id).locator('.feed-reply[data-message-id="' + m1.id + '"]'),
      { messageId: m1.id, text, quoteId: r1.id },
    );
    await pause(a, 3500);
    await click(
      a,
      post(a, p1.id).getByRole("button", { name: /^在对话中查看：/ }),
      "alice.source.open",
    );
    await note(a, "alice.source.quoted_reply", card(a, m1.id), {
      messageId: m1.id,
      text,
      quoteId: r1.id,
    });
    assert.equal(
      await card(a, m1.id)
        .locator('[data-quote-id="' + r1.id + '"]')
        .count(),
      1,
    );
    await pause(a, 6000);
    await end(a, {
      postId: p1.id,
      sourceCardId: r1.id,
      messageId: m1.id,
      text,
      groupId: front.group.id,
    });
    await card(a, r1.id)
      .getByRole("button", { name: "查看动态", exact: true })
      .click();
    await begin(a, "G-new-conclusion-keeps-original", "Alice");
    const revision =
      "@Research 请重新整理：实现与联调合计 3 天，明早评审时间不变。";
    await reply(a, p1.id, revision, "revision");
    await a.waitForFunction(
      (id) =>
        MobeAliceFeed.snapshot().threads.handoff.some(
          (m) => m.recap && m.id !== id,
        ),
      r1.id,
    );
    const r2 = (await feed(a)).threads.handoff.find(
      (m) => m.recap && m.id !== r1.id,
    );
    assert.equal(r2.recapParentPostId, p1.id);
    assert.equal((await feed(a)).posts.length, 1);
    await click(
      a,
      post(a, p1.id).getByRole("button", { name: /^在对话中查看：/ }),
      "revision.source.open",
    );
    await pause(a, 1200);
    await note(a, "new_card.unpublished", card(a, r2.id), {
      cardId: r2.id,
      parentPostId: p1.id,
      summary: r2.recap.summary,
    });
    await pause(a, 5000);
    await click(
      a,
      card(a, r2.id).getByRole("button", { name: "分享到动态", exact: true }),
      "new_card.publish",
    );
    await pause(a, 1800);
    const p2 = (await feed(a)).posts.find((p) => p.id !== p1.id);
    assert.equal(p2.parentPostId, p1.id);
    await click(
      a,
      card(a, r2.id).getByRole("button", { name: "查看动态", exact: true }),
      "successor.view",
    );
    await note(a, "successor.visible", post(a, p2.id), {
      postId: p2.id,
      parentPostId: p1.id,
    });
    await pause(a, 5000);
    await click(
      a,
      post(a, p2.id).getByRole("button", { name: /^接续动态：/ }),
      "successor.original.open",
    );
    await note(a, "original.keeps_reply", post(a, p1.id), {
      postId: p1.id,
      keptReply: m1.id,
    });
    assert.equal(
      (await feed(a)).posts.find((p) => p.id === p1.id).summary,
      p1.summary,
    );
    assert.equal(
      await post(a, p1.id)
        .locator('.feed-reply[data-message-id="' + m1.id + '"]')
        .count(),
      1,
    );
    assert.equal(
      await post(a, p2.id)
        .locator('.feed-reply[data-message-id="' + m1.id + '"]')
        .count(),
      0,
    );
    await pause(a, 6500);
    await end(a, {
      p1,
      p2,
      originalReply: m1.id,
      originalSourceCard: r1.id,
      newSourceCard: r2.id,
      groupId: front.group.id,
    });
    assert.deepEqual(errors, []);
    assert.equal(hash(source), sourceSha);
    fs.writeFileSync(
      path.join(root, trial ? "trial.json" : "manifest.json"),
      JSON.stringify(
        {
          clips: all,
          pageErrors: errors,
          source: JSON.parse(fs.readFileSync(path.join(root, "source.json"))),
        },
        null,
        2,
      ) + "\n",
    );
  } catch (e) {
    await active
      ?.screenshot({ path: path.join(out, "failure.png") })
      .catch(() => {});
    fs.writeFileSync(
      path.join(out, "failure.json"),
      JSON.stringify({ error: e.stack, events }, null, 2),
    );
    throw e;
  } finally {
    await stopCamera();
    await browser.close();
    server.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
