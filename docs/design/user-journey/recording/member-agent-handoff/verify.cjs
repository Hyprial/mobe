const fs = require("node:fs"),
  crypto = require("node:crypto"),
  assert = require("node:assert/strict"),
  { spawnSync } = require("node:child_process");
const hash = (p) =>
  crypto.createHash("sha256").update(fs.readFileSync(p)).digest("hex");
const t = JSON.parse(fs.readFileSync("timeline.json"));
assert.equal(
  hash("recorded-preview.html"),
  "706df234633b5ad11485868a01e2035ab0e54140596e268d30dc2a20cbb41f36",
);
assert.equal(t.source.prototypeSha256, hash("recorded-preview.html"));
assert.equal(t.fps, 25);
assert.equal(t.width, 1920);
assert.equal(t.height, 1080);
assert.ok(Number.isInteger(t.durationInFrames) && t.durationInFrames > 0);
assert.deepEqual(t.pageErrors, []);
let prev = 0;
for (const c of t.cues) {
  assert(
    c.startFrame >= prev &&
      c.endFrame > c.startFrame &&
      c.endFrame <= t.durationInFrames,
  );
  prev = c.endFrame;
}
for (const [cue, event] of [
  ["research-result", "research.answer.visible"],
  ["estimate", "code.estimate.visible"],
]) {
  assert.equal(
    t.cues.find((c) => c.id === cue).startFrame,
    t.events.find((e) => e.event === event).frame + 1,
  );
}
assert.deepEqual(t.observedIds.delivery.context, [
  { id: t.observedIds.researchId, text: t.observedIds.researchText },
]);
assert.equal(t.observedIds.delivery.ownerId, "zhou");
assert.equal(t.observedIds.delivery.resultId, t.observedIds.codeId);
assert.ok(t.observedIds.codeText.includes("2 天"));
assert(!t.events.some((e) => e.event.startsWith("group.name.")));
for (const p of [
  "public/member-agent-handoff.webm",
  "out/member-agent-handoff.mp4",
]) {
  const r = spawnSync(
    "ffprobe",
    ["-v", "error", "-count_frames", "-show_streams", "-of", "json", p],
    { encoding: "utf8" },
  );
  assert.equal(r.status, 0, r.stderr);
  const q = JSON.parse(r.stdout);
  assert.equal(q.streams.length, 1);
  const v = q.streams[0];
  assert.equal(v.codec_type, "video");
  assert.equal(v.width, 1920);
  assert.equal(v.height, 1080);
  assert.equal(v.r_frame_rate, "25/1");
  assert.equal(+v.nb_read_frames, t.durationInFrames);
  console.log(
    JSON.stringify({
      file: p,
      sha256: hash(p),
      frames: +v.nb_read_frames,
      audioStreams: 0,
    }),
  );
}
console.log(
  "PASS captions, source identity, one-message context, real event alignment and complete silent frames",
);

for (const [id, name] of [
  ["alice", "group.create"],
  ["arrival", "alice.arrival.visible"],
  ["add-zhou", "group.member.add"],
  ["ask-research", "research.request.send"],
  ["approve", "code.request.approve"],
  ["quote", "code.request.send"],
]) {
  const c = t.cues.find((c) => c.id === id),
    e = t.events.find((e) => e.event === name);
  assert(
    c.startFrame <= e.frame && e.frame < c.endFrame,
    id + " must cover " + name,
  );
}

{
  const c = t.cues.find((c) => c.id === "quote");
  for (const name of ["research.answer.quote", "code.request.input.begin"]) {
    const f = t.events.find((e) => e.event === name).frame;
    assert(c.startFrame <= f && f < c.endFrame, "quote must cover " + name);
  }
}

for (const [event, actor] of [
  ["group.member.search.complete", "Alice"],
  ["group.member.select", "Alice"],
  ["group.member.add", "Alice"],
  ["group.member.visible", "Alice"],
  ["code.management.open", "小周"],
  ["code.management.review", "Alice"],
  ["research.request.send", "小周"],
]) {
  assert.equal(t.events.find((e) => e.event === event)?.actor, actor, event);
}
assert.equal(
  t.events.find((e) => e.event === "group.member.search.complete").text,
  "小周",
);
assert.ok(!t.observedIds.membersBefore.includes("zhou"));
assert.ok(t.observedIds.membersAfter.includes("zhou"));
assert.ok(
  t.events.find((e) => e.event === "group.member.select").frame <
    t.events.find((e) => e.event === "group.member.add").frame,
);

const arrival = t.events.find(e => e.event === "alice.arrival.visible");
assert.equal(arrival.camera,"Alice");
assert.equal(t.events.find(e=>e.actor==="小周").event,"zhou.group.visible");
assert.ok(arrival.frame < t.events.find(e=>e.event==="group.member.add").frame);
