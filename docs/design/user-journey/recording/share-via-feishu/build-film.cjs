"use strict";
const fs = require("node:fs"),
  path = require("node:path"),
  crypto = require("node:crypto"),
  assert = require("node:assert/strict"),
  { execFileSync } = require("node:child_process");
const out = path.resolve(process.argv[2]),
  plan = JSON.parse(
    fs.readFileSync(path.join(__dirname, "recording-plan.json")),
  ),
  e = JSON.parse(fs.readFileSync(path.join(out, "events.json"))),
  hash = (p) =>
    crypto.createHash("sha256").update(fs.readFileSync(p)).digest("hex");
const probe = JSON.parse(
  execFileSync("ffprobe", [
    "-v",
    "error",
    "-count_frames",
    "-show_streams",
    "-show_format",
    "-of",
    "json",
    path.join(out, "share.webm"),
  ]),
);
assert.equal(probe.streams.length, 1);
const s = probe.streams[0];
assert.equal(s.codec_type, "video");
assert.equal(s.width, 1920);
assert.equal(s.height, 1080);
assert.equal(s.r_frame_rate, "25/1");
assert.equal(Number(s.nb_read_frames), 1650);
assert.equal(Number(probe.format.duration), 66);
const style = {
  x: 1520,
  y: 820,
  width: 380,
  height: 120,
  fontSize: 30,
  fontFamily: "Source Han Sans CN",
  fontStyle: "normal",
  fontWeight: 400,
  color: "#ffffff",
  backgroundColor: "rgba(30,36,32,0.9215686274509803)",
  borderRadius: 16,
  paddingLeft: 22,
  paddingRight: 22,
  paddingTop: 15,
  paddingBottom: 15,
  lineHeight: 45,
  letterSpacing: 0,
  textAlign: "left",
  whiteSpace: "pre",
  textX: 1542,
  textY: 835,
  textAnchor: "left-ascender",
  fontAscent: 27,
  fontDescent: 4,
  baselines: [862, 907],
  originalRasterInclusiveEdges: true,
};
const film = {
  id: "ShareAndFind",
  title: plan.title,
  asset: "share.webm",
  fps: 25,
  width: 1920,
  height: 1080,
  durationInFrames: 1650,
  captions: plan.captions.map((c) => {
    const [eventName, filter] = c.after_event.split(":");
    const event = e.events.find(
      (item) => item.event === eventName && (!filter || item.filter === filter),
    );
    assert(event, "Missing actual caption event: " + c.after_event);
    const from = Math.max(
      Math.ceil(c.from_s * 25),
      Math.ceil(event.t * 25) + 9,
    );
    return {
      from,
      to: Math.min(1650, from + Math.ceil((c.to_s - c.from_s) * 25)),
      text: c.text,
      ...style,
    };
  }),
  scenes: plan.scenes.map((c) => ({
    id: c.id,
    from: Math.ceil(c.from_s * 25),
    to: Math.ceil(c.to_s * 25),
    title: c.title,
    actor: c.actor,
  })),
  steps: e.events.map(({ epoch_s, ...v }) => ({
    ...v,
    frame: Math.max(0, Math.ceil(v.t * 25)),
  })),
  observedIds: e.observed_ids,
  source: {
    prototype: e.prototype_basename,
    prototypeSha256: e.prototype_sha256,
    recordingScriptSha256: e.recording_script_sha256,
    recordingPlanSha256: e.plan_sha256,
    pipeline:
      "real browser PNG screencast, continuous actor segments; fps=25 before encoding; no captions or audio",
    chatDemoSha256: e.chat_sha256,
    clipboardReal: e.clipboard_real,
    roleHandoff:
      "Alice really copies the post link, pastes and sends it in a visibly labelled local Feishu demo. Zhou receives the same message and clicks its original href in his own demo page; no goto replaces the anchor click.",
  },
  assetSha256: hash(path.join(out, "share.webm")),
  styleNotes: [
    "字幕独立存放，不在WebM中烙入。from含、to不含，全部以25帧/秒计。",
    "沿用已验收两片的手工换行、右下角底板和字体；字体文件不随本单条JSON打包。",
    "本片实际点击标签为“喜欢”；字幕以任务已确认的“点赞”描述同一动作。",
  ],
};
for (let i = 0; i < film.captions.length; i++) {
  const c = film.captions[i];
  if (i + 1 < film.captions.length)
    c.to = Math.min(c.to, film.captions[i + 1].from);
  assert.ok(c.from >= 0 && c.to <= 1650 && c.to > c.from);
}
fs.writeFileSync(path.join(out, "film.json"), JSON.stringify(film, null, 2));
console.log(
  JSON.stringify({
    asset: film.assetSha256,
    frames: s.nb_read_frames,
    json: hash(path.join(out, "film.json")),
  }),
);
