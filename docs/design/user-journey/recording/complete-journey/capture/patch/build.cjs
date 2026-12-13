const fs = require("node:fs"),
  path = require("node:path"),
  crypto = require("node:crypto");
const source =
  process.argv[2] ||
  path.resolve(__dirname, "../../../member-agent-handoff/preview.html");
let s = fs.readFileSync(source, "utf8");
const original = crypto.createHash("sha256").update(s).digest("hex");
function r(a, b) {
  if (s.split(a).length !== 3) throw Error("Unexpected source " + a);
  s = s.split(a).join(b);
}
r(
  "    const th={};Object.keys(E).forEach(k=>th[k]=[]);",
  "    const th={};Object.keys(E).forEach(k=>th[k]=[]);if(role==='alice')th.research=(d.privateResearch||[]).map(m=>({id:m.id,from:m.author==='alice'?'me':'research',text:m.text}));",
);
r(
  "  jSay(id,text,context) {",
  `  jSay(id,text,context) {
    if(id==='research'&&this._jRole==='alice'){this._j=this.jRead();if(!this._j.orgMembers.includes('alice'))return null;const t=String(text).trim();if(!t)return null;const d=structuredClone(this._j),q={id:'private-'+crypto.randomUUID(),author:'alice',text:t},answer={id:'private-'+crypto.randomUUID(),author:'research',text:/memory|记忆/i.test(t)?'建议各 Agent 保留独立记忆，通过共享 blackboard 交换结果。小团队可以先用 Postgres 一张表。':'针对“'+t+'”：先明确目标，再拆分验证步骤。'};d.privateResearch=(d.privateResearch||[]).concat([q,answer]);if(!this.jSave(d,{conv:'research',view:'chat',m:'main',draft:'',chatQuotes:{}}))return null;return q;}`,
);
r(
  ":/memory|记忆|架构/i.test(t)?",
  ":/比较|优缺点/.test(t)?'独立 memory：上下文清晰、互不干扰，但结果容易重复。共享 memory：便于协作，但需要处理权限、冲突和过期信息。建议每个 Agent 保留独立 memory，通过共享 blackboard 交换结果；小团队先用 Postgres 一张表。':/memory|记忆|架构/i.test(t)?",
);
fs.writeFileSync(path.join(__dirname, "preview.html"), s);
fs.writeFileSync(
  path.join(__dirname, "source.json"),
  JSON.stringify(
    {
      originalSha256: original,
      patchSha256: crypto.createHash("sha256").update(s).digest("hex"),
      adaptation:
        "Only Alice-owned Research private conversation adds persisted local rule reply; original layout, ownership, group, permission and Code paths preserved.",
    },
    null,
    2,
  ) + "\n",
);
console.log(original);
