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
  out = path.join(root, trial ? "trial-a2" : "capture");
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
  const errors = [];
  const a = await context.newPage();
  a.on("pageerror", (e) => errors.push(e.message));
  a.setDefaultTimeout(6000);
  try {
    await a.goto(url + "?viewer=alice", { waitUntil: "domcontentloaded" });
    await begin(a, "A-alice-organization-research", "Alice");
    await pause(a, 1400);
    await click(a, btn(a, "加入 / 创建组织"), "organization.create.open");
    await type(
      a,
      a.getByRole("dialog").locator("input"),
      "Acme",
      "organization.name",
    );
    await click(
      a,
      a
        .getByRole("dialog")
        .getByRole("button", { name: "创建组织", exact: true }),
      "organization.create.confirm",
    );
    await pause(a, 1400);
    await click(
      a,
      a
        .locator("aside.side")
        .getByRole("button")
        .filter({ hasText: "Research" }),
      "research.private.open",
    );
    await send(a, "小团队的 memory 怎么设计？", "research.private");
    let d = await snapshot(a);
    assert.equal(d.privateResearch.length, 2);
    await mark(
      a,
      "research.private.answer.visible",
      a.locator(".chat-msg").last(),
      { id: d.privateResearch[1].id, text: d.privateResearch[1].text },
    );
    await pause(a, 5500);
    await click(a, btn(a, "打开对象面板"), "research.identity.open");
    await click(a, btn(a, "编辑"), "research.identity.details");
    assert.ok(
      (await a.locator("body").innerText()).includes("Alice 的 MacBook"),
    );
    await mark(a, "research.identity.visible", null, {
      owner: "Alice",
      device: "Alice 的 MacBook",
    });
    await pause(a, 3800);
    await btn(a, "返回对话").click();
    await pause(a, 600);
    await end(a, { privateResearch: d.privateResearch });
    await begin(a, "A2-create-invite-add", "Alice");
    await pause(a, 900);
    await click(a, btn(a, "新建"), "group.menu.open");
    await click(a, btn(a, "新建群聊"), "group.create.open");
    await click(
      a,
      a.getByRole("checkbox", {
        name: "Research · Alice 的 Agent",
        exact: true,
      }),
      "group.research.select",
    );
    await pause(a, 1000);
    await click(a, btn(a, "创建群聊"), "group.create.confirm");
    await pause(a, 1000);
    const groupId = (await snapshot(a)).group.id;
    await click(a, btn(a, "新建"), "organization.menu.open");
    await click(a, btn(a, "邀请成员"), "organization.invitation.create");
    const popup = context.waitForEvent("page");
    await click(a, btn(a, "打开小周邀请"), "organization.invitation.open");
    const z = await popup;
    z.setDefaultTimeout(6000);
    z.on("pageerror", (e) => errors.push(e.message));
    await z.waitForLoadState("domcontentloaded");
    const invitation = z.url();
    await a.bringToFront();
    await click(a, btn(a, "返回对话"), "organization.invitation.close");
    await pause(a, 1200);
    await btn(z, "加入 / 创建组织").click();
    await z
      .getByRole("dialog")
      .getByRole("button", { name: "加入", exact: true })
      .click();
    await z.getByRole("dialog").locator("input").fill(invitation);
    await z
      .getByRole("dialog")
      .getByRole("button", { name: "加入组织", exact: true })
      .click();
    await a.bringToFront();
    await a.waitForFunction(() =>
      HandoffDemo.snapshot().orgMembers.includes("zhou"),
    );
    const arrival = a
      .locator("aside.side")
      .getByRole("button")
      .filter({ hasText: "已加入 Acme" });
    await arrival.waitFor();
    await mark(a, "organization.invitation.accepted.background", arrival, {
      acceptedBy: "小周",
      offCamera: true,
      capturedActor: "Alice",
    });
    assert.ok(!(await snapshot(a)).members.includes("zhou"));
    await pause(a, 3200);
    await click(a, btn(a, "打开对象面板"), "group.members.panel");
    await click(a, btn(a, "＋ 添加成员"), "group.members.picker");
    await type(
      a,
      a.getByLabel("搜索联系人或 Agent"),
      "小周",
      "group.members.search",
    );
    await click(
      a,
      a.getByRole("checkbox", { name: "小周", exact: true }),
      "group.members.select",
    );
    assert.ok(!(await snapshot(a)).members.includes("zhou"));
    await pause(a, 1800);
    await click(a, btn(a, "确定"), "group.members.confirm");
    await pause(a, 2200);
    assert.ok((await snapshot(a)).members.includes("zhou"));
    assert.equal((await snapshot(a)).privateResearch.length, 2);
    await end(a, {
      groupId,
      privateResearch: (await snapshot(a)).privateResearch,
    });
    await z.waitForFunction(() =>
      HandoffDemo.snapshot().members.includes("zhou"),
    );
    await begin(z, "BC-compare-handoff-meeting", "小周");
    await pause(z, 1200);
    await send(
      z,
      "@Research 请比较独立和共享 memory 的优缺点，并给小团队建议。",
      "research.compare",
    );
    d = await snapshot(z);
    const answer = d.messages.find((m) => m.author === "research");
    assert.ok(
      answer.text.includes("独立 memory：") &&
        answer.text.includes("共享 memory："),
    );
    await mark(
      z,
      "research.comparison.visible",
      z.locator('.chat-msg[data-message-id="' + answer.id + '"]'),
      { id: answer.id, text: answer.text },
    );
    await pause(z, 10500);
    await mark(z, "feedback.clip.begin", null);
    await send(
      z,
      "实现成本要多久？我的 Code 可以接着估算，我把它加进来。",
      "zhou.feedback",
    );
    await pause(z, 4200);
    await mark(z, "feedback.clip.end", null);
    await management(z);
    await btn(z, "申请带入 Code").click();
    await pause(z, 1800);
    await click(z, btn(z, "提交申请"), "code.request.submit");
    await camera(a, "Alice");
    await management(a);
    await pause(a, 1500);
    await click(a, btn(a, "批准 Code 入群"), "code.approve");
    await pause(a, 1000);
    await btn(a, "返回对话").click();
    await camera(z, "小周");
    await z.waitForFunction(() =>
      HandoffDemo.snapshot().members.includes("code"),
    );
    const original = z.locator(
      '.chat-msg[data-message-id="' + answer.id + '"]',
    );
    await click(
      z,
      original.getByRole("button", { name: /^回复：/ }),
      "research.comparison.quote",
    );
    await pause(z, 1700);
    await send(z, "@Code 基于这个方案估算实现成本", "code.estimate");
    d = await snapshot(z);
    const estimate = d.messages.find((m) => m.author === "code");
    assert.deepEqual(d.deliveries[0].context, [
      { id: answer.id, text: answer.text },
    ]);
    assert.ok(estimate.text.includes("2 天"));
    await mark(
      z,
      "code.answer.visible",
      z.locator('.chat-msg[data-message-id="' + estimate.id + '"]'),
      { id: estimate.id, text: estimate.text, sourceId: answer.id },
    );
    await pause(z, 7500);
    await mark(z, "meeting.clip.begin", null);
    await pause(z, 1800);
    await send(z, "明早一起过原型。", "zhou.meeting");
    await pause(z, 4200);
    await mark(z, "meeting.clip.end", null);
    await end(z, {
      research: answer,
      code: estimate,
      delivery: d.deliveries[0],
      groupId: d.group.id,
    });
    const finalState = await snapshot(z);
    if (!trial)
      fs.writeFileSync(
        path.join(root, "after-handoff.json"),
        JSON.stringify(
          {
            state: finalState,
            groupId: finalState.group.id,
            M1: answer,
            M2: estimate,
            quotedSourceId: answer.id,
            codeDelivery: finalState.deliveries[0],
            meetingMessage: finalState.messages.find(
              (m) => m.text === "明早一起过原型。",
            ),
            sourceSha256: sourceSha,
            storageKeyPrefix: "mobe-film7-native:v1:",
            note: "Seed state using the receiving prototype pathname; preserve all message IDs and group ID.",
          },
          null,
          2,
        ) + "\n",
      );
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
