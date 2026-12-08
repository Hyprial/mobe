const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");
const base = path.resolve(__dirname, "../withdraw-post/preview.html");
const expected =
  "37fa0b8a93b46dc1ba18db5ef2582c6434940f38a430c63d0bbe400a5cdf6e48";
let html = fs.readFileSync(base, "utf8");
if (crypto.createHash("sha256").update(html).digest("hex") !== expected)
  throw Error("第5支基线版本不符");
function replace(a, b, count = 2) {
  const actual = html.split(a).length - 1;
  if (actual !== count)
    throw Error(`预期${count}处，实际${actual}: ${a.slice(0, 60)}`);
  html = html.split(a).join(b);
}
replace(
  "mobe-film5-withdraw",
  "mobe-film6-recovery-ui",
  html.split("mobe-film5-withdraw").length - 1,
);
replace(
  "this.recapRestoreSources(); this.withdrawInit();",
  "this.recapRestoreSources(); this.withdrawInit(); this.rrInit();",
);
replace(
  "this.withdrawMount(); this._rs",
  "this.withdrawMount(); this.rrMount(); this._rs",
);
replace(
  "  sendReply(p) {",
  "  sendReply(p) {return this.rrSend(p);}\n  unusedOriginalSendReply(p) {",
);
replace(
  "  unusedOriginalSendReply(p) {",
  fs
    .readFileSync(path.join(__dirname, "recovery.js"), "utf8")
    .replace(/^class RecoveryMethods\s*\{/, "")
    .replace(/\}\s*$/, "") + "\n  unusedOriginalSendReply(p) {",
);
replace("});return vals;", "});return this.rrVals(vals);");
replace(
  "onReplyDraft: (ev) => this.setState({ replyDraft: ev.target.value })",
  "onReplyDraft: (ev) => this.rrDraft(ev.target.value)",
);
replace(
  '<input type="text" aria-label="续写这段对话"',
  '<input readonly="{{ p.recoveryLocked }}" type="text" aria-label="续写这段对话"',
  1,
);
replace(
  'onClick="{{ p.sendReply }}"',
  'data-recovery-send disabled="{{ p.recoveryLocked }}" onClick="{{ p.sendReply }}"',
  1,
);
replace(
  "this.withdrawReconcile(); }",
  "this.withdrawReconcile(); this.rrAfterUpdate(); }",
);
const status =
  '<sc-if value="{{ p.recoveryVisible }}"><section data-recovery-status="{{ p.recoveryState }}" onClick="{{ p.stop }}" style="padding:12px 14px;margin:8px 0;border-radius:12px;background:var(--side);font-size:14px;line-height:1.6"><strong>{{ p.recoveryStatus }}</strong><sc-if value="{{ p.recoveryHasText }}"><p style="margin:6px 0;white-space:pre-wrap">{{ p.recoveryText }}</p></sc-if><span data-submission-id="{{ p.recoveryId }}" style="display:none"></span><sc-if value="{{ p.recoveryCanQuery }}"><button data-recovery-query type="button" class="hv" onClick="{{ p.recoveryQuery }}" style="min-height:44px;color:var(--accent);padding:0 10px">查询发送结果</button></sc-if><sc-if value="{{ p.recoveryCanRetry }}"><button data-recovery-retry type="button" class="hv" onClick="{{ p.recoveryRetry }}" style="min-height:44px;color:var(--accent);padding:0 10px">重试发送</button></sc-if></section></sc-if>';
replace(
  '<sc-if value="{{ p.replyOpen }}" hint-placeholder-val="{{ false }}">',
  status +
    '<sc-if value="{{ p.replyOpen }}" hint-placeholder-val="{{ false }}">',
  1,
);
const start = html.indexOf('<nav aria-label="第5支试玩"'),
  end = html.indexOf("</nav>", start) + 6;
if (start < 0) throw Error("缺少试玩栏");
html =
  html.slice(0, start) +
  `<nav aria-label="模拟连接" style="height:44px;display:flex;align-items:center;justify-content:center;gap:12px;background:var(--side);font:12px system-ui;border-bottom:1px solid var(--line);position:relative;z-index:50"><span>本机演示 · {{ previewActor }}</span><span data-recovery-connection>{{ recoveryConnection }}</span><details data-recovery-controls style="position:relative"><summary style="min-height:44px;display:flex;align-items:center;cursor:pointer">连接与发送状态</summary><div style="position:absolute;right:0;top:100%;width:min(340px,90vw);max-height:70vh;overflow:auto;background:var(--pop);box-shadow:0 8px 30px #0003;border-radius:14px;padding:16px;display:grid;gap:10px"><strong>演示用模拟连接</strong><label>选择提交情形<select data-recovery-mode value="{{ recoveryMode }}" onChange="{{ recoverySetMode }}" style="display:block;width:100%;height:40px"><option value="lost-ack">已写入，回执丢失</option><option value="not-written">确定未写入</option><option value="unverifiable">暂时不能核实</option><option value="normal">正常发送</option></select></label><button data-recovery-disconnect onClick="{{ recoveryDisconnect }}" style="min-height:44px">模拟断线</button><button data-recovery-reconnect onClick="{{ recoveryReconnect }}" style="min-height:44px">恢复连接</button><sc-if value="{{ recoveryHasAttempt }}"><p>{{ recoveryGlobalStatus }}</p><p style="white-space:pre-wrap">{{ recoveryGlobalText }}</p><sc-if value="{{ recoveryGlobalCanQuery }}"><button data-recovery-query onClick="{{ recoveryGlobalQuery }}" style="min-height:44px">查询发送结果</button></sc-if></sc-if><button data-recovery-revoke onClick="{{ recoveryRevoke }}" style="min-height:44px">模拟失去回复权限</button><button data-recovery-reset onClick="{{ recoveryReset }}" style="min-height:44px">重置模拟</button></div></details></nav>` +
  html.slice(end);
const boot = `<script>(()=>{const u=new URL(location.href);if(!u.searchParams.has('viewer')){u.searchParams.set('viewer','zhou');u.searchParams.set('org','Acme');history.replaceState(null,'',u.href);}})();</script>`;
html = html.replace("<head>", "<head>" + boot);
fs.writeFileSync(path.join(__dirname, "preview.html"), html);
console.log(crypto.createHash("sha256").update(html).digest("hex"));
