"use strict";
// Film 6 captures real prototype controls. Only the cursor is presentation code.
// Formal capture requires an explicitly reviewed prototype SHA; rehearsal never writes final media.
const fs = require("node:fs"),
  path = require("node:path"),
  os = require("node:os"),
  http = require("node:http"),
  crypto = require("node:crypto"),
  assert = require("node:assert/strict"),
  { spawnSync } = require("node:child_process");
const { chromium } = require(
  require.resolve("playwright", {
    paths: [__dirname, path.resolve(__dirname, "../withdraw-post")],
  }),
);
const argv = process.argv.slice(2);
const arg = (name) =>
  argv.includes(name) ? argv[argv.indexOf(name) + 1] : null;
const record = argv.includes("--record");
const encodeExisting = arg("--encode-existing");
if (encodeExisting)
  assert(record, "Re-encoding requires --record and the approved prototype.");
assert(!(record && argv.includes("--trial")), "Choose --record or --trial.");
const hash = (file) =>
  crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex");
const source = path.resolve(
  arg("--prototype") || path.join(__dirname, "preview.html"),
);
const approvedSha = arg("--approved-sha");
if (record)
  assert(
    /^[a-f0-9]{64}$/.test(approvedSha || ""),
    "Formal capture requires --approved-sha with the independently reviewed prototype hash.",
  );
const planHashes = Object.fromEntries(
  ["journey.yaml", "SCRIPT.md"]
    .filter((name) => fs.existsSync(path.join(__dirname, name)))
    .map((name) => [name, hash(path.join(__dirname, name))]),
);
if (record)
  assert.equal(
    Object.keys(planHashes).length,
    2,
    "The recording plan and SCRIPT.md must be present before formal capture.",
  );
const sourceSha = hash(source);
if (approvedSha)
  assert.equal(
    sourceSha,
    approvedSha,
    "Prototype differs from the approved recording version.",
  );
const work = encodeExisting
  ? path.resolve(encodeExisting)
  : arg("--work-dir")
    ? path.resolve(arg("--work-dir"))
    : fs.mkdtempSync(path.join(os.tmpdir(), "mobe-reply-recovery-"));
assert(
  encodeExisting || !fs.existsSync(work) || fs.readdirSync(work).length === 0,
  "Use an empty work directory.",
);
fs.mkdirSync(work, { recursive: true });
const fps = 25,
  width = 1920,
  height = 1080,
  frames = [],
  events = [],
  writes = [],
  cues = [],
  errors = [];
const ids = { text: "明早过原型时，也看一下共享记忆怎么更新。" };
let browser,
  server,
  session,
  activePage,
  origin = null,
  wallStart = null,
  mouse = { x: 1780, y: 830 };
const actor = "小周";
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
  assert.equal(
    await loc.evaluate((node) => !!node.closest("[data-recovery-controls]")),
    false,
    "Recording must never operate the debug panel.",
  );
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
async function capture(page, nextActor) {
  if (session) {
    await session.send("Page.stopScreencast");
    await session.detach();
    session = null;
  }
  activePage = page;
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
const recovery = (page) => page.evaluate(() => MobeReplyRecovery.snapshot());
const feed = (page) => page.evaluate(() => MobeAliceFeed.snapshot());
const currentPost = (page) =>
  page.locator('article[data-post-id="film5-initial-post"]');
const status = (page) => page.locator("[data-recovery-status]");
const photo = (page, name) =>
  page.screenshot({ path: path.join(work, name + ".png") });
async function runStory(page, base) {
  await page.goto(base, { waitUntil: "domcontentloaded" });
  await currentPost(page).waitFor();
  assert.equal((await recovery(page)).viewer, "zhou");
  ids.postId = "film5-initial-post";
  ids.sourceMessageId = "seed:design:11";
  ids.conv = "design";
  assert.equal(
    Object.keys((await recovery(page)).attempts).length,
    0,
    "Use a fresh isolated browser context.",
  );
  assert.equal((await recovery(page)).mode, "lost-ack");
  assert.equal(await page.locator("[data-recovery-controls][open]").count(), 0);
  await currentPost(page)
    .getByRole("button", { name: /^在对话中查看：/ })
    .click();
  const recap = page.locator(
    '.chat-msg[data-message-id="' + ids.sourceMessageId + '"]',
  );
  await recap.waitFor();
  await recap.scrollIntoViewIfNeeded();
  await move(page, 1780, 830);
  await page.waitForTimeout(1000);
  events.length = 0;
  await capture(page, "小周");
  let observed = await visible("source_recap.visible", page, recap, {
    postId: ids.postId,
    sourceMessageId: ids.sourceMessageId,
  });
  cue("context", observed, "小周想补充\n原型检查内容。", 3);
  await photo(page, "00-source-recap");
  await waitUntil(3);
  await click(
    page,
    recap.getByRole("button", { name: "查看动态", exact: true }),
    "source_recap.open_post",
  );
  await visible("post.visible", page, currentPost(page), {
    postId: ids.postId,
  });
  await waitUntil(5);
  await click(
    page,
    currentPost(page)
      .getByRole("button", { name: /^评论$|^回复$/ })
      .first(),
    "reply.compose.open",
  );
  const input = page.locator('input[aria-label="续写这段对话"]');
  await input.waitFor();
  await mark("reply.input.begin", page, input, { text: ids.text });
  await input.pressSequentially(ids.text, { delay: record ? 75 : 4 });
  assert.equal(await input.inputValue(), ids.text);
  await mark("reply.input.complete", page, input, { text: ids.text });
  await waitUntil(10);
  await click(
    page,
    currentPost(page).locator("[data-recovery-send]"),
    "reply.send",
  );
  await move(page, 1780, 830);
  await page.waitForFunction(() =>
    Object.values(MobeReplyRecovery.snapshot().attempts).some(
      (x) => x.status === "pending",
    ),
  );
  const pending = (await recovery(page)).attempts[ids.postId];
  assert.equal(pending.status, "pending");
  assert.equal(pending.text, ids.text);
  ids.submissionId = pending.id;
  ids.messageId = pending.messageId;
  assert.equal(
    (await recovery(page)).ledger[pending.id].messageId,
    pending.messageId,
    "The reply was written; its acknowledgement is missing.",
  );
  assert.equal(
    await currentPost(page).locator("[data-recovery-retry]").count(),
    0,
  );
  observed = await visible("reply.pending.visible", page, status(page), {
    submissionId: ids.submissionId,
    messageId: ids.messageId,
    text: pending.text,
    authoritativeWritten: true,
  });
  cue("pending", observed, "发送结果待确认，\n原文仍然保留。", 4);
  await photo(page, "01-pending");
  await waitUntil(13);
  await mark("page.refresh", page, null, {
    submissionId: ids.submissionId,
    postId: ids.postId,
  });
  await page.reload({ waitUntil: "domcontentloaded" });
  await currentPost(page).waitFor();
  const restored = (await recovery(page)).attempts[ids.postId];
  assert.equal(restored.id, ids.submissionId);
  assert.equal(restored.status, "pending");
  assert.equal((await recovery(page)).viewer, "zhou");
  assert.equal(
    await page.locator('input[aria-label="续写这段对话"]').inputValue(),
    ids.text,
  );
  observed = await visible(
    "reply.pending_restored.visible",
    page,
    status(page),
    {
      submissionId: restored.id,
      messageId: restored.messageId,
      text: restored.text,
      viewer: "zhou",
      postId: ids.postId,
    },
  );
  cue("refresh", observed, "刷新后回到原帖，\n待确认记录还在。", 4);
  await photo(page, "02-refresh-pending");
  await mark("connection.auto_recovery.wait", page, status(page), {
    submissionId: ids.submissionId,
    recoveryDelayMs: 8000,
    userTriggered: false,
  });
  await page.waitForFunction(() =>
    Object.values(MobeReplyRecovery.snapshot().attempts).some(
      (x) => x.status === "sent",
    ),
  );
  const sent = (await recovery(page)).attempts[ids.postId];
  assert(
    (await recovery(page)).queries.some(
      (query) => query.submissionId === ids.submissionId,
    ),
    "Reconnect must query the original submission.",
  );
  assert.equal(Object.keys((await recovery(page)).ledger).length, 1);
  assert.equal(sent.id, ids.submissionId);
  assert.equal(sent.messageId, ids.messageId);
  const toast = page.getByRole("status").filter({ hasText: "已确认发送" });
  observed = await visible("reply.sent_toast.visible", page, toast, {
    submissionId: sent.id,
    messageId: sent.messageId,
    status: sent.status,
  });
  cue("confirmed", observed, "连接恢复后，\n确认这条回复已发送。", 4);
  await photo(page, "03-confirmed");
  await toast.waitFor({ state: "hidden" });
  await mark("reply.sent_toast.dismissed", page, null, {
    messageId: ids.messageId,
  });
  assert.equal(
    await status(page).count(),
    0,
    "Confirmed state must not leave a permanent banner.",
  );
  await waitUntil(26);
  const reply = currentPost(page).locator(
    '.feed-reply[data-message-id="' + ids.messageId + '"]',
  );
  await reply.waitFor();
  assert((await reply.innerText()).includes(ids.text));
  const snapshot = await feed(page),
    matches = snapshot.threads[ids.conv].filter((x) => x.id === ids.messageId);
  assert.equal(matches.length, 1);
  assert.equal(matches[0].text, ids.text);
  assert.equal(matches[0].replyPostId, ids.postId);
  assert.equal(matches[0].quote.id, ids.sourceMessageId);
  assert.equal(
    snapshot.threads[ids.conv].filter((x) => x.text === ids.text).length,
    1,
  );
  ids.author = matches[0].from;
  observed = await visible("reply.original.visible", page, reply, {
    messageId: ids.messageId,
    text: matches[0].text,
    quoteId: matches[0].quote.id,
    author: matches[0].from,
    occurrences: 1,
  });
  cue("same-reply", observed, "核查找回原回复，\n没有重复发送。", 4);
  await photo(page, "04-original-reply");
  await waitUntil(31);
  await click(
    page,
    currentPost(page).getByRole("button", { name: /^在对话中查看：/ }),
    "reply.open_conversation",
  );
  const message = page.locator(
    '.chat-msg[data-message-id="' + ids.messageId + '"]',
  );
  await message.waitFor();
  await message.scrollIntoViewIfNeeded();
  assert((await message.innerText()).includes(ids.text));
  const quote = message.locator(
    '[data-quote-id="' + ids.sourceMessageId + '"]',
  );
  await quote.waitFor();
  assert.equal(await message.count(), 1);
  observed = await visible("conversation.same_reply.visible", page, message, {
    messageId: ids.messageId,
    submissionId: ids.submissionId,
    quoteId: ids.sourceMessageId,
    text: ids.text,
  });
  cue("group", observed, "群里仍是同一条，\n引用原来的小结。", 5);
  await photo(page, "05-group-same-reply");
  await move(page, 1780, 830);
  if (!record) await page.waitForTimeout(600);
  await waitUntil(40);
  await mark("recording.end", page, message, {
    messageId: ids.messageId,
    quoteId: ids.sourceMessageId,
  });
}

function encodeCaptured(evidence, capturedFrames) {
  const { durationInFrames } = evidence;
  evidence.source.captureScriptSha256 ||= evidence.source.recordingScriptSha256;
  evidence.source.recordingScriptSha256 = hash(__filename);
  evidence.source.encoding = {
    filter: "fps=25,tpad=stop_mode=clone:stop_duration=0.1",
    frameLimit: durationInFrames,
    retimed: false,
  };
  const raw = path.join(work, "reply-recovery.webm");
  const encoded = spawnSync(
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
      "fps=25,tpad=stop_mode=clone:stop_duration=0.1",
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
  assert.equal(encoded.status, 0);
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
  evidence.source.assetSha256 = hash(raw);
  evidence.source.capturedFrames = capturedFrames;
  fs.mkdirSync(path.join(__dirname, "public"), { recursive: true });
  fs.copyFileSync(raw, path.join(__dirname, "public/reply-recovery.webm"));
  fs.writeFileSync(
    path.join(__dirname, "timeline.json"),
    JSON.stringify(evidence, null, 2) + "\n",
  );
  console.log(
    JSON.stringify(
      {
        asset: "public/reply-recovery.webm",
        sha256: hash(raw),
        durationInFrames,
        seconds: durationInFrames / fps,
        timelineSha256: hash(path.join(__dirname, "timeline.json")),
        work,
      },
      null,
      2,
    ),
  );
}
if (encodeExisting) {
  const evidence = JSON.parse(fs.readFileSync(path.join(work, "events.json")));
  const captured = JSON.parse(fs.readFileSync(path.join(work, "frames.json")));
  assert.equal(evidence.source.prototypeSha256, sourceSha);
  assert.equal(evidence.source.mode, "real CDP capture");
  assert.equal(evidence.fps, fps);
  assert.equal(evidence.width, width);
  assert.equal(evidence.height, height);
  assert.deepEqual(evidence.source.planSha256, planHashes);
  assert.equal(evidence.pageErrors.length, 0);
  assert(captured.frames.length > 100);
  encodeCaptured(evidence, captured.frames.length);
} else
  (async () => {
    const bytes = fs.readFileSync(source);
    server = http.createServer((req, res) => {
      if (new URL(req.url, "http://localhost").pathname !== "/preview.html")
        return res.writeHead(404).end();
      res.writeHead(200, {
        "Content-Type": "text/html;charset=utf-8",
        "Cache-Control": "no-store",
      });
      res.end(bytes);
    });
    await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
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
    });
    await context.route("**/*", (route) =>
      new URL(route.request().url()).hostname === "127.0.0.1"
        ? route.continue()
        : route.abort(),
    );
    await context.addInitScript(cursor);
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.on("pageerror", (error) => errors.push(error.message));
    activePage = page;
    try {
      await runStory(page, base);
      const end = await now(page);
      if (session) {
        await session.send("Page.stopScreencast");
        await session.detach();
        session = null;
      }
      await Promise.all(writes);
      assert.equal(
        await page.locator("[data-recovery-controls][open]").count(),
        0,
      );
      assert(
        !events.some(
          (event) =>
            event.event.startsWith("recovery.controls") ||
            event.event === "connection.recover_and_query",
        ),
      );
      assert.deepEqual(errors, []);
      assert.equal(hash(source), sourceSha);
      for (const [name, sha] of Object.entries(planHashes))
        assert.equal(
          hash(path.join(__dirname, name)),
          sha,
          "Recording plan changed during capture.",
        );
      const durationInFrames = Math.ceil((end - origin) * fps);
      for (let i = 0; i < cues.length; i++) {
        cues[i].endFrame = Math.min(
          cues[i].endFrame,
          cues[i + 1]?.startFrame || durationInFrames,
          durationInFrames,
        );
        assert(cues[i].startFrame < cues[i].endFrame);
        for (const line of cues[i].text.split("\n"))
          assert(
            [...line].length <= 11,
            "Caption line exceeds 11 characters: " + line,
          );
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
          planSha256: planHashes,
          recordingScriptSha256: hash(__filename),
          mode: record ? "real CDP capture" : "UI rehearsal only",
          camera: "fixed full viewport",
          fault:
            "prototype's local acknowledgement-loss simulation; no real service outage",
        },
        pageErrors: errors,
      };
      fs.writeFileSync(
        path.join(work, "events.json"),
        JSON.stringify(evidence, null, 2) + "\n",
      );
      if (record) {
        assert(frames.length > 100, "Continuous UI frames are required.");
        const ordered = frames.slice().sort((a, b) => a.epoch_s - b.epoch_s),
          concat = ["ffconcat version 1.0"];
        for (let i = 0; i < ordered.length; i++) {
          const dt = (ordered[i + 1]?.epoch_s || end) - ordered[i].epoch_s;
          if (dt > 0)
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
        encodeCaptured(evidence, frames.length);
      } else console.log("TRIAL PASSED " + work);
    } catch (error) {
      await activePage
        ?.screenshot({ path: path.join(work, "failure.png") })
        .catch(() => {});
      fs.writeFileSync(
        path.join(work, "failure.json"),
        JSON.stringify(
          { error: error.stack, events, observedIds: ids },
          null,
          2,
        ),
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
