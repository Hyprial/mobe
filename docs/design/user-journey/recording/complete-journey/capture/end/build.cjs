// The front capture's persisted model is the explicit offline initial state. No DOM message injection.
const fs = require("node:fs"),
  path = require("node:path"),
  crypto = require("node:crypto"),
  assert = require("node:assert/strict");
const root = __dirname,
  args = process.argv.slice(2),
  get = (k) => (args.includes(k) ? args[args.indexOf(k) + 1] : null);
const src = get("--source") || path.resolve(root, "../patch/preview.html"),
  state = get("--state") || path.resolve(root, "../patch/after-handoff.json");
let s = fs.readFileSync(src, "utf8");
const handoff = JSON.parse(fs.readFileSync(state));
const d = handoff.model || handoff.snapshot || handoff.state || handoff;
assert(d.group && d.org && Array.isArray(d.messages));
assert(d.members.includes("code") && d.members.includes("zhou"));
assert(
  d.messages.some((m) => m.author === "zhou" && /明早.*原型/.test(m.text)),
);
function replace(a, b) {
  assert.equal(s.split(a).length - 1, 2, a);
  s = s.split(a).join(b);
}
replace(
  "say(id, text, context) {return this.jSay(id,text,context);}",
  `say(id, text, context) {
    if(context?.replyPostId){const sent=this.push(id,Object.assign(M('me',text),context));if(/重新整理|重整|修订/.test(text)){this.setState({typing:id});this.reviseFromQuote(id,sent,context);}return sent;}
    return this.jSay(id,text,context);
  }`,
);
replace(
  "    return {ents:E,threads:th,org:orgMember?d.org.name:null,posts:[],order,unread:{},times:{},conv,view:preserve?this.state.view:'chat',m:preserve?this.state.m:'main',typing:null,dec8Unread:{},dec8Read:{},dec8Received:{},dec8Published:{}};",
  `    const carried=(this.state.threads?.handoff||[]).filter(m=>m.recap||m.replyPostId),known=new Set((th.handoff||[]).map(m=>m.id));if(member)th.handoff=(th.handoff||[]).concat(carried.filter(m=>!known.has(m.id)));
    return {ents:E,threads:th,org:orgMember?d.org.name:null,posts:(this.state.posts||[]).filter(p=>p.conv==='handoff'),order,unread:{},times:{},conv,view:preserve?this.state.view:'chat',m:preserve?this.state.m:'main',typing:null,dec8Unread:this.state.dec8Unread||{},dec8Read:this.state.dec8Read||{},dec8Received:this.state.dec8Received||{},dec8Published:this.state.dec8Published||{}};`,
);
const boot = `<script>(()=>{const key='mobe-film7-native:v1:'+location.pathname;if(!localStorage.getItem(key))localStorage.setItem(key,${JSON.stringify(JSON.stringify(d)).replaceAll("<", "\\u003c")});})();</script>`;
s = s.replace("<head>", "<head>" + boot);
fs.writeFileSync(path.join(root, "preview.html"), s);
const sha = (x) => crypto.createHash("sha256").update(x).digest("hex");
fs.writeFileSync(
  path.join(root, "source.json"),
  JSON.stringify(
    {
      source: src,
      sourceSha256: sha(fs.readFileSync(src)),
      state,
      stateSha256: sha(fs.readFileSync(state)),
      prototypeSha256: sha(s),
      groupId: d.group.id,
      initialMessageIds: d.messages.map((m) => m.id),
      adaptation:
        "Explicit offline continuation of actual front capture model. Uses original Main templates, recap generation, manual publication, unread, quoted comments and successor methods. Native post comments route to original push/revise, and group projection retains generated recaps; no fake bubbles.",
    },
    null,
    2,
  ) + "\n",
);
