"use strict";
// npm install playwright; node record.cjs --prototype ./mobe.html --out ./take --record
// --trial rehearses the exact controls without publishing a recording asset.
const fs = require("node:fs"),
  path = require("node:path"),
  http = require("node:http"),
  crypto = require("node:crypto"),
  assert = require("node:assert/strict"),
  { spawnSync } = require("node:child_process");
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || "playwright");
const args = process.argv.slice(2),
  arg = (k) => args[args.indexOf(k) + 1],
  record = args.includes("--record");
if (!args.includes("--prototype")) throw Error("--prototype is required");
const source = path.resolve(arg("--prototype")),
  out = path.resolve(
    args.includes("--out")
      ? arg("--out")
      : path.join(__dirname, "take-" + Date.now()),
  );
const plan = JSON.parse(
    fs.readFileSync(path.join(__dirname, "recording-plan.json")),
  ),
  hash = (p) =>
    crypto.createHash("sha256").update(fs.readFileSync(p)).digest("hex"),
  sourceSha = hash(source);
const approvedFile = args.includes("--approval")
  ? path.resolve(arg("--approval"))
  : path.join(__dirname, "phase1-review.json");
if (!record) {
  const activeInput = JSON.parse(
    fs.readFileSync(path.join(__dirname, "rehearsal-input.json")),
  );
  assert.match(
    activeInput.sha256,
    /^[a-f0-9]{64}$/,
    "Active rehearsal input is not frozen",
  );
  assert.equal(
    sourceSha,
    activeInput.sha256,
    "Use the frozen active rehearsal prototype",
  );
}
if (record) {
  assert.equal(plan.prototype_sha256, sourceSha);
  const review = JSON.parse(fs.readFileSync(approvedFile));
  assert.equal(review.verdict, "通过");
  assert.equal(review.prototype_sha256 || review.sha256, sourceSha);
  assert.equal(
    review.recording_allowed ?? review.formal_recording_release,
    true,
  );
  const auth = JSON.parse(
    fs.readFileSync(path.join(__dirname, "capture-authorization.json")),
  );
  assert.equal(auth.prototype_sha256, sourceSha);
  assert.equal(auth.capture_allowed, true);
  assert.ok(auth.source_message);
  const chatHash = hash(path.join(__dirname, "chat-demo.html"));
  assert.equal(review.chat_sha256, chatHash);
  assert.equal(auth.chat_sha256, chatHash);
}
fs.mkdirSync(out, { recursive: true });
const frames = [],
  writes = [],
  events = [],
  ids = {},
  errors = [];
let origin = null,
  activeActor = "Alice",
  activePage,
  session,
  server,
  browser,
  beginWall;
const epoch = async (p) =>
  p.evaluate(() => (performance.timeOrigin + performance.now()) / 1000);
const mark = async (event, p, loc, extra = {}) => {
  const t = await epoch(p),
    box = loc ? await loc.boundingBox() : null;
  const e = {
    event,
    actor: activeActor,
    t: origin ? t - origin : null,
    epoch_s: t,
    selector: extra.selector || null,
    box,
    position: box
      ? { x: box.x + box.width / 2, y: box.y + box.height / 2 }
      : null,
    ...extra,
  };
  events.push(e);
  console.log(JSON.stringify({ event, t: e.t, actor: e.actor }));
  return e;
};
const at = async (t) => {
  const remaining = beginWall + t * (record ? 1 : 0.18) - Date.now() / 1000;
  if (remaining > 0) await new Promise((r) => setTimeout(r, remaining * 1000));
};
const click = async (p, loc, event, selector) => {
  assert.equal(await loc.count(), 1);
  await loc.waitFor();
  const b = await loc.boundingBox();
  if (b)
    await p.mouse.move(b.x + b.width / 2, b.y + b.height / 2, {
      steps: record ? 16 : 2,
    });
  const e = await mark(event, p, loc, { selector });
  await loc.click();
  e.end_t = (await epoch(p)) - origin;
};
const screenshot = async (p, name) =>
  p.screenshot({ path: path.join(out, name + ".png") });
const snapshot = async (p) => p.evaluate(() => MobeAliceFeed.snapshot());
async function capturePage(c, p, actor) {
  if (session) {
    await session.send("Page.stopScreencast");
    await session.detach();
  }
  activeActor = actor;
  activePage = p;
  await p.bringToFront();
  if (!record) return;
  session = await c.newCDPSession(p);
  session.on("Page.screencastFrame", (f) => {
    const name = String(frames.length).padStart(6, "0") + ".png";
    frames.push({ file: name, epoch_s: f.metadata.timestamp, actor });
    if (origin === null) {
      origin = f.metadata.timestamp;
      beginWall = Date.now() / 1000;
    }
    writes.push(
      fs.promises.writeFile(
        path.join(out, name),
        Buffer.from(f.data, "base64"),
      ),
    );
    session
      .send("Page.screencastFrameAck", { sessionId: f.sessionId })
      .catch(() => {});
  });
  await session.send("Page.startScreencast", {
    format: "png",
    maxWidth: 1920,
    maxHeight: 1080,
    everyNthFrame: 1,
  });
  while (!frames.some((f) => f.actor === actor)) await p.waitForTimeout(20);
}
const cursorInstall = () => {
  const install = () => {
    if (document.getElementById("recording-pointer")) return;
    const n = document.createElement("div");
    n.id = "recording-pointer";
    n.style.cssText =
      "position:fixed;left:1760px;top:700px;width:26px;height:32px;pointer-events:none;z-index:2147483647;filter:drop-shadow(0 1px 1px #0006)";
    n.innerHTML =
      '<svg width="26" height="32" viewBox="0 0 26 32"><path d="M2 1L2 25L8.6 18.7L13.4 30L18.4 27.7L13.4 16.8L23 16.8Z" fill="#fff" stroke="#1b1b20" stroke-width="1.8" stroke-linejoin="round"/></svg>';
    document.body.append(n);
    addEventListener(
      "mousemove",
      (e) => {
        n.style.left = e.clientX + "px";
        n.style.top = e.clientY + "px";
      },
      true,
    );
  };
  if (document.body) install();
  else addEventListener("DOMContentLoaded", install, { once: true });
};
(async () => {
  server = await require("./server.cjs").start(source);
  const url = server.origin + "/mobe.html",
    chat = server.origin + "/feishu.html";
  browser = await chromium.launch({
    headless: true,
    args: [
      "--disable-background-timer-throttling",
      "--disable-renderer-backgrounding",
    ],
  });
  const c = await browser.newContext({
    viewport: { width: 1920, height: 1080 },
    deviceScaleFactor: 1,
    locale: "zh-CN",
    timezoneId: "Asia/Singapore",
  });
  await c.grantPermissions(["clipboard-read", "clipboard-write"], {
    origin: server.origin,
  });
  await c.route("**/*", (r) =>
    new URL(r.request().url()).origin === server.origin
      ? r.continue()
      : r.abort(),
  );
  await c.addInitScript(cursorInstall);
  const a = await c.newPage(),
    z = await c.newPage();
  for (const p of [a, z]) {
    p.setDefaultTimeout(7000);
    p.on("pageerror", (e) => errors.push(e.message));
  }
  try {
    await a.goto(url + "?viewer=alice", { waitUntil: "domcontentloaded" });
    await a
      .getByRole("button", { name: "加入 / 创建组织", exact: true })
      .first()
      .click();
    await a
      .getByRole("dialog")
      .getByRole("button", { name: "创建组织", exact: true })
      .click();
    const orgName = await a.evaluate(() => MobeDec8Unread.status().org);
    assert.ok(
      typeof orgName === "string" && orgName.trim(),
      "The frozen prototype must bind an actual demo organization",
    );
    ids.organization_name = orgName;
    await z.goto(url + "?viewer=zhou&org=" + encodeURIComponent(orgName), {
      waitUntil: "domcontentloaded",
    });
    assert.equal(
      (await z.evaluate(() => MobeDec8Unread.status())).org,
      orgName,
    );
    await z.goto(chat + "?viewer=zhou");
    await a.bringToFront();
    await a.getByRole("button", { name: /^设计评审群/ }).click();
    const card = a.locator('.chat-msg[data-message-id="seed:design:11"]');
    await card.getByRole("button", { name: "分享到动态", exact: true }).click();
    await card.getByRole("button", { name: "查看动态", exact: true }).click();
    await a.locator("article:focus").waitFor();
    ids.post_id = await a.locator("article:focus").getAttribute("data-post-id");
    ids.source_card_id = "seed:design:11";
    ids.source_conversation_id = "design";
    const postSel = 'article[data-post-id="' + ids.post_id + '"]',
      ap = a.locator(postSel),
      zp = () => z.locator(postSel);
    const original = await ap.locator("p").first().innerText();
    await a.evaluate(() => document.fonts.ready);
    await a.waitForTimeout(4000);
    await a.mouse.move(1760, 700);
    await capturePage(c, a, "Alice");
    if (!record) {
      origin = await epoch(a);
      beginWall = Date.now() / 1000;
    }
    await mark("recording.start", a, ap, {
      post_id: ids.post_id,
      selector: postSel,
    });
    await screenshot(a, "00-alice-original");
    await at(3);
    await click(
      a,
      ap.getByRole("button", { name: "分享", exact: true }),
      "post.share_link",
      postSel + ' button[aria-label="分享"]',
    );
    await a.getByText("链接已复制。", { exact: true }).waitFor();
    const link = await a.evaluate(() => navigator.clipboard.readText());
    const payload = JSON.parse(
      Buffer.from(link.split("#mobe-post=")[1], "base64url"),
    );
    assert.equal(payload.post.id, ids.post_id);
    assert.equal(new URL(link).origin, server.origin);
    const clipboardHash = crypto
      .createHash("sha256")
      .update(link)
      .digest("hex");
    await mark(
      "clipboard.copy.success",
      a,
      a.getByText("链接已复制。", { exact: true }),
      {
        post_id: ids.post_id,
        clipboard_sha256: clipboardHash,
        clipboard_length: link.length,
        method: "native browser clipboard.readText; no replacement",
      },
    );
    await screenshot(a, "01-copy-success");
    await at(8);
    await mark("surface.open_demo_chat", a, null, {
      role: "Alice",
      surface: "飞书 · 演示会话",
    });
    await a.goto(chat + "?viewer=alice", { waitUntil: "domcontentloaded" });
    await at(9);
    const composer = a.getByRole("textbox", {
      name: "发送给演示联系人的消息",
      exact: true,
    });
    await click(a, composer, "chat.composer.focus", "#composer");
    await a.keyboard.press("ControlOrMeta+V");
    await a.waitForFunction(() => FeishuDemo.status().pending);
    let ac = await a.evaluate(() => FeishuDemo.status());
    const paste = ac.audit.find((e) => e.event === "composer.paste");
    assert.equal(ac.pending.url, link);
    assert.equal(paste.isTrusted, true);
    await mark("chat.paste.visible", a, composer, {
      post_id: ids.post_id,
      clipboard_sha256: clipboardHash,
      isTrusted: paste.isTrusted,
      selector: "#composer",
    });
    await screenshot(a, "02-pasted-preview");
    await at(13);
    await click(
      a,
      a.getByRole("button", { name: "发送", exact: true }),
      "chat.message.send",
      "#send",
    );
    await a.locator(".message.mine").waitFor();
    await z.locator(".message:not(.mine)").waitFor();
    ac = await a.evaluate(() => FeishuDemo.status());
    const sent = ac.messages[0];
    ids.chat_message_id = sent.id;
    assert.equal(sent.url, link);
    await mark("chat.message.sent", a, a.locator(".message.mine"), {
      post_id: ids.post_id,
      message_id: sent.id,
      selector: '.message[data-message-id="' + sent.id + '"]',
    });
    await screenshot(a, "03-alice-sent");
    await at(18);
    await capturePage(c, z, "小周");
    const received = await z.evaluate(() => FeishuDemo.status());
    assert.equal(received.messages[0].id, sent.id);
    await mark("chat.message.received", z, z.locator(".message:not(.mine)"), {
      post_id: ids.post_id,
      message_id: sent.id,
      from: "Alice",
      to: "小周",
      selector: '.message[data-message-id="' + sent.id + '"]',
    });
    await screenshot(z, "04-zhou-received");
    await at(23);
    const anchor = z.locator("a.link-card");
    assert.equal(await anchor.count(), 1);
    assert.equal(await anchor.getAttribute("href"), link);
    await click(
      z,
      anchor,
      "chat.original_link.click",
      'a.link-card[data-post-id="' + ids.post_id + '"]',
    );
    await zp().waitFor();
    await z.waitForFunction(
      (id) => document.querySelector("article:focus")?.dataset.postId === id,
      ids.post_id,
    );
    const linkClick = await z.evaluate(() =>
      JSON.parse(sessionStorage.getItem("mobe-feishu-demo-v1:last-click")),
    );
    assert.equal(linkClick.isTrusted, true);
    assert.equal(linkClick.postId, ids.post_id);
    assert.equal(linkClick.href, link);
    const receiver = await z.evaluate(() => MobeDec8Unread.status());
    assert.equal(receiver.viewer, "zhou");
    assert.equal(receiver.org, orgName);
    assert.equal(await zp().locator("p").first().innerText(), original);
    await mark("share.original.visible", z, zp(), {
      post_id: ids.post_id,
      viewer: receiver.viewer,
      org: receiver.org,
      link_click_trusted: true,
      selector: postSel,
    });
    await screenshot(z, "05-original-from-message");
    await at(29);
    await click(
      z,
      zp().getByRole("button", { name: "喜欢", exact: true }),
      "post.like",
      postSel + ' button[aria-label="喜欢"]',
    );
    assert.equal((await snapshot(z)).liked[ids.post_id], true);
    await at(33);
    await click(
      z,
      zp().getByRole("button", { name: "收藏", exact: true }),
      "post.save",
      postSel + ' button[aria-label="收藏"]',
    );
    assert.equal((await snapshot(z)).saved[ids.post_id], true);
    await screenshot(z, "06-liked-saved");
    await at(38);
    await mark("browser.reload", z, null, { method: "browser reload" });
    await z.reload({ waitUntil: "domcontentloaded" });
    await zp().waitFor();
    const after = await snapshot(z);
    assert.equal(after.liked[ids.post_id], true);
    assert.equal(after.saved[ids.post_id], true);
    await mark("personal.relations.restored", z, zp(), {
      post_id: ids.post_id,
      liked: true,
      saved: true,
      selector: postSel,
    });
    await screenshot(z, "07-after-refresh");
    for (const item of [
      { label: "我赞过的", kind: "liked", t: 44 },
      { label: "我的收藏", kind: "saved", t: 55 },
    ]) {
      await at(item.t);
      await click(
        z,
        z.locator('summary[aria-label="筛选"]'),
        "feed.filter.open",
        'summary[aria-label="筛选"]',
      );
      await screenshot(z, item.kind + "-options");
      await at(item.t + 2);
      await click(
        z,
        z.getByRole("button", { name: item.label, exact: true }),
        "feed.filter.select",
        'button:has-text("' + item.label + '")',
      );
      assert.equal(await z.locator("article[data-post-id]").count(), 1);
      await mark("feed.filter.result", z, zp(), {
        filter: item.label,
        post_id: ids.post_id,
        selector: postSel,
      });
      await at(item.t + 4);
      await click(
        z,
        zp().locator("p").first(),
        "feed.result.open",
        postSel + " p",
      );
      await z.waitForFunction(
        (id) => document.querySelector("article:focus")?.dataset.postId === id,
        ids.post_id,
      );
      await mark("feed.original.opened", z, zp(), {
        filter: item.label,
        post_id: ids.post_id,
        selector: postSel,
      });
      await screenshot(z, item.kind + "-opened");
    }
    await at(66);
    await mark("recording.end", z, zp());
    const end = await epoch(z);
    if (session) {
      await session.send("Page.stopScreencast");
      await session.detach();
      session = null;
    }
    await Promise.all(writes);
    assert.equal(hash(source), sourceSha);
    assert.equal(
      hash(path.join(__dirname, "chat-demo.html")),
      server.chatSha256,
    );
    assert.deepEqual(errors, []);
    const evidence = {
      id: "ShareAndFind",
      mode: record ? "formal recording" : "UI rehearsal only",
      input_kind: record ? "recording-candidate" : "active-rehearsal",
      prototype_sha256: sourceSha,
      prototype_basename: path.basename(source),
      chat_sha256: server.chatSha256,
      origin,
      end,
      duration_s: end - origin,
      events,
      observed_ids: ids,
      clipboard_sha256: clipboardHash,
      clipboard_real: true,
      chat_audits: { alice: ac.audit, received: received.audit, linkClick },
      frames,
      page_errors: errors,
      plan_sha256: hash(path.join(__dirname, "recording-plan.json")),
      recording_script_sha256: hash(__filename),
    };
    fs.writeFileSync(
      path.join(out, "events.json"),
      JSON.stringify(evidence, null, 2),
    );
    fs.writeFileSync(
      path.join(out, "capture.json"),
      JSON.stringify(
        { origin, end, duration_s: end - origin, frames },
        null,
        2,
      ),
    );
    if (record) {
      const timeline = require("./timeline.cjs").buildTimeline(
        frames,
        origin,
        end,
      );
      fs.writeFileSync(
        path.join(out, "encoding-boundary.json"),
        JSON.stringify(timeline, null, 2),
      );
      const concat = ["ffconcat version 1.0"];
      for (const frame of timeline.selected) {
        concat.push(
          "file '" + frame.file + "'",
          "option framerate 1000",
          "duration " + frame.duration_s.toFixed(6),
        );
      }
      concat.push(
        "file '" + timeline.selected.at(-1).file + "'",
        "option framerate 1000",
      );
      fs.writeFileSync(
        path.join(out, "frames.ffconcat"),
        concat.join("\n") + "\n",
      );
      const r = spawnSync(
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
          path.join(out, "frames.ffconcat"),
          "-vf",
          "fps=25,tpad=stop_mode=clone:stop_duration=66",
          "-t",
          "66",
          "-r",
          "25",
          "-fps_mode",
          "cfr",
          "-c:v",
          "libvpx-vp9",
          "-b:v",
          "0",
          "-crf",
          "18",
          "-cpu-used",
          "4",
          "-row-mt",
          "1",
          "-threads",
          "4",
          "-pix_fmt",
          "yuv420p",
          "-an",
          path.join(out, "share.webm"),
        ],
        { stdio: "inherit" },
      );
      assert.equal(r.status, 0);
    }
    console.log("READY " + out);
  } catch (e) {
    await screenshot(activePage || a, "failure").catch(() => {});
    fs.writeFileSync(
      path.join(out, "failure.json"),
      JSON.stringify({ error: e.stack, events, ids }, null, 2),
    );
    throw e;
  } finally {
    if (session) await session.send("Page.stopScreencast").catch(() => {});
    await Promise.allSettled(writes);
    await browser.close();
    await server.close();
  }
})().catch((e) => {
  console.error(e.stack);
  process.exitCode = 1;
});
