"use strict";
// Film 7 captures real prototype controls. Only the cursor is presentation code.
// Formal capture requires an explicitly reviewed prototype SHA; rehearsal never writes final media.
const fs = require("node:fs"),
  path = require("node:path"),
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
  arg("--prototype") || path.join(__dirname, "recorded-preview.html"),
);
const approvedSha = arg("--approved-sha");
if (record)
  assert(
    /^[a-f0-9]{64}$/.test(approvedSha || ""),
    "Formal capture requires --approved-sha with the independently reviewed prototype hash.",
  );
const planHashes = Object.fromEntries(
  ["SCRIPT.md"]
    .filter((name) => fs.existsSync(path.join(__dirname, name)))
    .map((name) => [name, hash(path.join(__dirname, name))]),
);
if (record)
  assert.equal(
    Object.keys(planHashes).length,
    1,
    "The recording plan and SCRIPT.md must be present before formal capture.",
  );
const sourceSha = hash(source);
if (approvedSha)
  assert.equal(
    sourceSha,
    approvedSha,
    "Prototype differs from the approved recording version.",
  );
fs.mkdirSync(path.join(__dirname, "raw"), { recursive: true });
const work = encodeExisting
  ? path.resolve(encodeExisting)
  : arg("--work-dir")
    ? path.resolve(arg("--work-dir"))
    : fs.mkdtempSync(path.join(__dirname, "raw", "take-"));
assert(
  encodeExisting || !fs.existsSync(work) || fs.readdirSync(work).length === 0,
  "Use an empty work directory.",
);
fs.mkdirSync(work, { recursive: true });
if (!encodeExisting) {
  fs.copyFileSync(__filename, path.join(work, "capture-script.cjs"));
  fs.copyFileSync(
    path.join(__dirname, "SCRIPT.md"),
    path.join(work, "SCRIPT.md"),
  );
}
const fps = 25,
  width = 1920,
  height = 1080,
  frames = [],
  events = [],
  writes = [],
  cues = [],
  errors = [];
const ids = {};
let browser,
  server,
  session,
  activePage,
  origin = null,
  wallStart = null,
  mouse = { x: 1780, y: 830 };
let actor = "Alice";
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
    locator: loc ? loc.toString() : null,
    ...extra,
  };
  events.push(item);
  console.log(JSON.stringify({ event, actor, t: item.t.toFixed(3) }));
  return item;
};
const cue = (id, event, text, seconds = 4, offset = 9) =>
  cues.push({
    id,
    startFrame: event.frame + offset,
    endFrame: event.frame + offset + Math.round(seconds * fps),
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
const photo = (page, name) =>
  page.screenshot({ path: path.join(work, name + ".png") });
async function runStory(a, base) {
  const btn = (p, name) => p.getByRole("button", { name, exact: true });
  const snap = (p) => p.evaluate(() => HandoffDemo.snapshot());
  const type = async (p, loc, text, event) => {
    await mark(event + ".begin", p, loc, { text });
    await loc.pressSequentially(text, { delay: record ? 85 : 2 });
    await mark(event + ".complete", p, loc, { text });
  };
  const panel = async (p) => {
    await click(p, btn(p, "打开对象面板"), "members.panel.open");
    await click(p, btn(p, "＋ 添加成员"), "members.open");
  };
  const close = async (p) => click(p, btn(p, "返回对话"), "detail.close");
  await a.goto(base + "?viewer=alice", { waitUntil: "domcontentloaded" });
  await btn(a, "加入 / 创建组织").click();
  await a.getByRole("dialog").locator("input").fill("Acme");
  await a
    .getByRole("dialog")
    .getByRole("button", { name: "创建组织", exact: true })
    .click();
  await capture(a, "Alice");
  actor = "Alice";
  cue(
    "alice",
    await mark("alice.ready", a, null),
    "原型演示：\nAlice 建群带 Agent。",
    4,
  );
  await waitUntil(3);
  await click(a, btn(a, "新建"), "group.menu.open");
  await click(a, btn(a, "新建群聊"), "group.create.open");
  await click(
    a,
    a.getByRole("checkbox", { name: "Research · Alice 的 Agent", exact: true }),
    "group.research.select",
  );
  await waitUntil(8);
  await click(a, btn(a, "创建群聊"), "group.create");
  ids.groupId = (await snap(a)).group.id;
  assert.deepEqual((await snap(a)).members, ["alice", "research"]);
  await waitUntil(11);
  await click(a, btn(a, "新建"), "organization.menu.open");
  await click(a, btn(a, "邀请成员"), "organization.invite");
  const invite = await a.getByLabel("组织邀请链接").inputValue();
  await waitUntil(15);
  const popup = a.context().waitForEvent("page");
  await click(a, btn(a, "打开小周邀请"), "organization.invite.open");
  const z = await popup;
  z.setDefaultTimeout(10000);
  z.on("pageerror", (e) => errors.push(e.message));
  await z.waitForLoadState("domcontentloaded");
  await capture(z, "小周");
  actor = "小周";
  cue(
    "zhou",
    await mark("zhou.invite.visible", z, null),
    "切到小周：\n先接受组织邀请。",
    4,
  );
  await click(z, btn(z, "加入 / 创建组织"), "organization.join.open");
  await click(
    z,
    z.getByRole("dialog").getByRole("button", { name: "加入", exact: true }),
    "organization.join.tab",
  );
  await z.getByRole("dialog").locator("input").fill(invite);
  await mark(
    "organization.invite.input.complete",
    z,
    z.getByRole("dialog").locator("input"),
    { source: "Alice real invitation" },
  );
  await waitUntil(22);
  await click(
    z,
    z
      .getByRole("dialog")
      .getByRole("button", { name: "加入组织", exact: true }),
    "organization.join",
  );
  assert.ok((await snap(z)).orgMembers.includes("zhou"));
  assert.ok(!(await snap(z)).members.includes("zhou"));
  await waitUntil(26);
  await capture(a, "Alice");
  actor = "Alice";
  await close(a);
  cue(
    "add-zhou",
    await mark("alice.group.return", a, null),
    "Alice 再把小周\n加入评审群。",
    4,
  );
  await panel(a);
  await waitUntil(28);
  await type(
    a,
    a.getByLabel("搜索联系人或 Agent"),
    "小周",
    "group.member.search",
  );
  await waitUntil(30);
  await click(
    a,
    a.getByRole("checkbox", { name: "小周", exact: true }),
    "group.member.select",
  );
  assert.ok(!(await snap(a)).members.includes("zhou"));
  assert.equal(await a.getByText("已选 1 位", { exact: true }).count(), 1);
  ids.membersBefore = (await snap(a)).members;
  await photo(a, "member-selected");
  await waitUntil(32);
  await click(a, btn(a, "确定"), "group.member.add");
  assert.ok((await snap(a)).members.includes("zhou"));
  ids.membersAfter = (await snap(a)).members;
  await mark(
    "group.member.visible",
    a,
    a.locator('input[aria-label="发消息"]'),
    { groupId: ids.groupId, members: ids.membersAfter },
  );
  await waitUntil(36);
  await capture(z, "小周");
  actor = "小周";
  await z.waitForFunction(() =>
    HandoffDemo.snapshot().members.includes("zhou"),
  );
  cue(
    "ask-research",
    await mark("zhou.group.visible", z, null),
    "小周直接向\nResearch 提问。",
    4,
  );
  await waitUntil(40);
  const input = z.locator('input[aria-label="发消息"]');
  await type(
    z,
    input,
    "@Research 小团队该怎么设计 memory 架构？",
    "research.request.input",
  );
  await click(z, btn(z, "发送"), "research.request.send");
  let d = await snap(z);
  ids.requestId = d.messages.find((m) => m.author === "zhou").id;
  ids.researchId = d.messages.find((m) => m.author === "research").id;
  ids.researchText = d.messages.find((m) => m.id === ids.researchId).text;
  const researchObserved = await visible(
    "research.answer.visible",
    z,
    z.locator('.chat-msg[data-message-id="' + ids.researchId + '"]'),
    { messageId: ids.researchId, text: ids.researchText },
  );
  cue(
    "research-result",
    researchObserved,
    "Research 建议：\n各自记忆，共享结果。",
    5,
    1,
  );
  await photo(z, "research-answer");
  await waitUntil(55);
  await panel(z);
  await click(z, btn(z, "群成员与 Agent 申请"), "code.management.open");
  await click(z, btn(z, "申请带入 Code"), "code.request.open");
  cue(
    "code-owner",
    await mark("code.ownership.visible", z, null),
    "Code 属于小周，\n入群需要 Alice 批准。",
    4,
  );
  await waitUntil(61);
  await click(z, btn(z, "提交申请"), "code.request.submit");
  await waitUntil(65);
  await capture(a, "Alice");
  actor = "Alice";
  cue(
    "approve",
    await mark("alice.approval.begin", a, null),
    "切到 Alice：\n批准 Code 入群。",
    4,
  );
  await panel(a);
  await click(a, btn(a, "群成员与 Agent 申请"), "code.management.review");
  await waitUntil(70);
  await click(a, btn(a, "批准 Code 入群"), "code.request.approve");
  await waitUntil(73);
  await close(a);
  await capture(z, "小周");
  actor = "小周";
  await z.waitForFunction(() =>
    HandoffDemo.snapshot().members.includes("code"),
  );
  const source = z.locator(
    '.chat-msg[data-message-id="' + ids.researchId + '"]',
  );
  await source.scrollIntoViewIfNeeded();
  await waitUntil(76);
  await click(
    z,
    source.getByRole("button", { name: /^回复：/ }),
    "research.answer.quote",
  );
  cue(
    "quote",
    await mark("quote.selected", z, null, { messageId: ids.researchId }),
    "小周用自己的 Code，\n接着原回答估算。",
    4,
  );
  await photo(z, "quote-selected");
  await waitUntil(81);
  await type(z, input, "@Code 基于这个方案估算实现成本", "code.request.input");
  await waitUntil(86);
  await click(z, btn(z, "发送"), "code.request.send");
  d = await snap(z);
  ids.codeId = d.messages.find((m) => m.author === "code").id;
  ids.codeText = d.messages.find((m) => m.id === ids.codeId).text;
  ids.delivery = d.deliveries[0];
  assert.deepEqual(ids.delivery.context, [
    { id: ids.researchId, text: ids.researchText },
  ]);
  assert.ok(ids.codeText.includes("2 天"));
  assert.equal(d.messages.length, 4);
  const codeObserved = await visible(
    "code.estimate.visible",
    z,
    z.locator('.chat-msg[data-message-id="' + ids.codeId + '"]'),
    { messageId: ids.codeId, text: ids.codeText, sourceId: ids.researchId },
  );
  cue(
    "estimate",
    codeObserved,
    "小周的 Code 估算：\nPostgres 单表，\n模拟约 2 天。",
    5,
    1,
  );
  await photo(z, "code-estimate");
  await z.waitForTimeout(record ? 14600 : 2336);
  await mark("handoff.complete", z, null);
  await photo(z, "final");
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
  const raw = path.join(work, "member-agent-handoff.webm");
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
  fs.copyFileSync(
    raw,
    path.join(__dirname, "public/member-agent-handoff.webm"),
  );
  fs.writeFileSync(
    path.join(__dirname, "timeline.json"),
    JSON.stringify(evidence, null, 2) + "\n",
  );
  console.log(
    JSON.stringify(
      {
        asset: "public/member-agent-handoff.webm",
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
      assert.deepEqual(errors, []);
      assert.equal(hash(source), sourceSha);
      for (const [name, sha] of Object.entries(planHashes))
        assert.equal(
          hash(path.join(__dirname, name)),
          sha,
          "Recording plan changed during capture.",
        );
      const durationInFrames = Math.ceil((end - origin) * fps);
      for (const [id, name] of [
        ["alice", "group.create"],
        ["zhou", "organization.join"],
        ["add-zhou", "group.member.add"],
        ["ask-research", "research.request.send"],
        ["approve", "code.request.approve"],
        ["quote", "code.request.send"],
      ]) {
        const c = cues.find((c) => c.id === id),
          e = events.find((e) => e.event === name);
        if (c && e) c.endFrame = Math.max(c.endFrame, e.frame + 15);
      }
      cues.find((c) => c.id === "quote").startFrame = Math.max(
        0,
        events.find((e) => e.event === "research.answer.quote").frame - 10,
      );
      for (let i = 0; i < cues.length; i++) {
        cues[i].endFrame = Math.min(
          cues[i].endFrame,
          cues[i + 1]?.startFrame || durationInFrames,
          durationInFrames,
        );
        assert(cues[i].startFrame < cues[i].endFrame);
        for (const line of cues[i].text.split("\n"))
          assert(
            [...line].length <= 20,
            "Caption line exceeds 20 characters: " + line,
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
          prototype: path.basename(source),
          prototypeSha256: sourceSha,
          planSha256: planHashes,
          recordingScriptSha256: hash(__filename),
          mode: record ? "real CDP capture" : "UI rehearsal only",
          camera: "fixed full viewport",
          fault:
            "local deterministic Agent simulation; no real backend or device connection",
        },
        pageErrors: errors,
      };
      const sceneFrame = (name) =>
        evidence.events.find((e) => e.event === name).frame;
      evidence.scenes = [
        {
          id: "J01",
          startFrame: 0,
          endFrame: sceneFrame("group.member.add"),
          title: "Alice 建群并邀请小周加入组织",
        },
        {
          id: "J02",
          startFrame: sceneFrame("group.member.add"),
          endFrame: sceneFrame("code.request.open"),
          title: "小周入群并向 Research 提问",
        },
        {
          id: "J03",
          startFrame: sceneFrame("code.request.open"),
          endFrame: sceneFrame("research.answer.quote"),
          title: "小周申请自己的 Code，Alice 批准",
        },
        {
          id: "J04",
          startFrame: sceneFrame("research.answer.quote"),
          endFrame: evidence.durationInFrames,
          title: "引用 Research 原回答，由 Code 估算",
        },
      ];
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
