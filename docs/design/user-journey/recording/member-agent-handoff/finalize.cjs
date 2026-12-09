const fs = require("node:fs"),
  path = require("node:path"),
  assert = require("node:assert/strict"),
  crypto = require("node:crypto"),
  { spawnSync } = require("node:child_process");
const root = __dirname;
const outputIndex = process.argv.indexOf("--timeline-output");
const timelineOutput =
  outputIndex >= 0
    ? path.resolve(process.argv[outputIndex + 1])
    : path.join(root, "timeline.json");
assert(process.argv[2], "Specify the archived capture directory.");
const work = path.resolve(process.argv[2]);
const hash = (p) =>
  crypto.createHash("sha256").update(fs.readFileSync(p)).digest("hex");
const t = JSON.parse(fs.readFileSync(path.join(work, "events.json"))),
  capturedDurationInFrames = t.durationInFrames;
const at = (name) => {
  const e = t.events.find((e) => e.event === name);
  assert(e, name);
  return e;
};
assert.equal(t.source.mode, "real CDP capture");
assert.equal(
  hash(path.join(root, "recorded-preview.html")),
  t.source.prototypeSha256,
);
t.cues = t.cues.filter(
  (c) => !["result", "research-result", "estimate"].includes(c.id),
);
t.cues.find((c) => c.id === "alice").text = "原型演示：\nAlice 建群带 Agent。";
t.cues.find((c) => c.id === "quote").text =
  "小周用自己的 Code，\n接着原回答估算。";
for (const [id, name, text] of [
  [
    "research-result",
    "research.answer.visible",
    "Research 建议：\n各自记忆，共享结果。",
  ],
  [
    "estimate",
    "code.estimate.visible",
    "小周的 Code 估算：\nPostgres 单表，\n模拟约 2 天。",
  ],
]) {
  const f = at(name).frame;
  t.cues.push({ id, startFrame: f + 1, endFrame: f + 126, text });
}
for (const [id, name] of [
  ["alice", "group.create"],
  ["arrival", "alice.arrival.visible"],
  ["add-zhou", "group.member.add"],
  ["ask-research", "research.request.send"],
  ["approve", "code.request.approve"],
  ["quote", "code.request.send"],
]) {
  const c = t.cues.find((c) => c.id === id),
    e = at(name);
  c.endFrame = Math.max(c.endFrame, e.frame + 15);
}
t.cues.find((c) => c.id === "quote").startFrame = Math.max(
  0,
  at("research.answer.quote").frame - 10,
);
t.cues.sort((a, b) => a.startFrame - b.startFrame);
for (let i = 0; i < t.cues.length; i++)
  t.cues[i].endFrame = Math.min(
    t.cues[i].endFrame,
    t.cues[i + 1]?.startFrame || t.durationInFrames,
  );
t.durationInFrames = capturedDurationInFrames;
t.events = t.events.filter(
  (e) => !e.event.startsWith("group.name.") && e.frame < t.durationInFrames,
);
t.source.captureScriptSha256 = t.source.recordingScriptSha256;
t.source.replayScriptSha256 = hash(path.join(root, "record.cjs"));
t.source.currentScriptPlanSha256 = hash(path.join(root, "SCRIPT.md"));
t.source.edit = {
  startFrame: 0,
  endFrame: t.durationInFrames,
  sourceFrames: capturedDurationInFrames,
  reason: "Preserve the complete capture and its planned result-reading hold.",
};
const src = path.join(root, "public/member-agent-handoff.webm"),
  trim = path.join(root, "public/trim.webm");
if (process.argv.includes("--reuse-asset")) {
  const existing = JSON.parse(
    fs.readFileSync(path.join(root, "timeline.json")),
  );
  assert.equal(existing.source.assetSha256, hash(src));
  assert.equal(
    existing.source.captureScriptSha256 ||
      existing.source.recordingScriptSha256,
    t.source.recordingScriptSha256,
  );
  assert.equal(existing.durationInFrames, t.durationInFrames);
} else {
  const r = spawnSync(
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
      path.join(work, "frames.ffconcat"),
      "-vf",
      "fps=25,tpad=stop_mode=clone:stop_duration=0.1",
      "-frames:v",
      String(t.durationInFrames),
      "-c:v",
      "libvpx-vp9",
      "-crf",
      "22",
      "-b:v",
      "0",
      "-cpu-used",
      "4",
      "-row-mt",
      "1",
      "-threads",
      "4",
      "-an",
      trim,
    ],
    { stdio: "inherit" },
  );
  assert.equal(r.status, 0);
  fs.renameSync(trim, src);
}
t.source.assetSha256 = hash(src);
const sceneFrame = (name) => t.events.find((e) => e.event === name).frame;
t.scenes = [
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
    endFrame: t.durationInFrames,
    title: "引用 Research 原回答，由 Code 估算",
  },
];
fs.writeFileSync(timelineOutput, JSON.stringify(t, null, 2) + "\n");
console.log("Final timeline " + t.durationInFrames + " frames");
