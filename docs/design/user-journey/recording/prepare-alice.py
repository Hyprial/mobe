"""Prepare an offline Alice recording with staged messages. Requires Python 3.

Usage: uv run --no-project --python 3.12 python prepare-alice.py INPUT.html OUTPUT.html --sha256 REVIEWED_SHA256
Organization comes from the prototype default unless --org is supplied.
The generated scene is a new artifact and needs its own recording review.
Open OUTPUT.html?sceneRun=NAME in a fresh browser context for each take.
"""
import argparse
import ast
import json
import re
import hashlib
from pathlib import Path

BASELINE_EXPORT = "0bfa68c486d61b6b906ee9941f61d3031b68d109e096b11c6529bc1d079d18a9"
SCENE_ADAPTER = r'''/* Recording-only data adapter. The approved Main rendering and business methods remain in use. */
(() => {
  const pre = (window.__dcPre || []).find(p => p.k === 'const ENT = {');
  if (!pre) throw new Error('Approved Main precompiled component not found');
  const originalFactory = pre.f;
  const run = new URLSearchParams(location.search).get('sceneRun') || 'take-1';
  const lines = Object.freeze({
    alice: '@Research 把 memory 架构的对比发到群里，@Code 看看实现成本。',
    research: '三类架构已整理：shared blackboard、per-agent memory、分层 memory。小团队建议 per-agent + 共享 blackboard。',
    code: '实现成本可控，blackboard 用 Postgres 一张表就够，预计 2 天。',
    zhou: '可以，明天上午过一下原型。',
  });
  const empty = new URLSearchParams(location.search).get('sceneHistory') !== 'keep';
  const parts = ['research', 'code', 'zhou'];
  pre.f = function (...args) {
    const Main = originalFactory.apply(this, args);
    return class LiveDiscussionScene extends Main {
      constructor(props) {
        super(props);
        if (this._dec8Viewer !== 'alice') return;
        if (!this.state.liveDiscussion?.version) {
          const history = this.state.threads.design.filter(m => !Object.values(lines).includes(m.text) && !m.recapSourceIds && m.recap?.summary !== '群里对齐了 memory 架构：per-agent + 共享 blackboard，Code 预估 2 天，明早过原型。');
          this.state = Object.assign({}, this.state, {
            threads: Object.assign({}, this.state.threads, { design: empty ? [] : history }),
            posts: this.state.posts.filter(p => empty ? p.conv !== 'design' : p.summary !== '群里对齐了 memory 架构：per-agent + 共享 blackboard，Code 预估 2 天，明早过原型。'),
            org: this.state.org || __SCENE_ORG__, view: 'chat', conv: 'design', m: 'main', draft: '',
            times: Object.assign({}, this.state.times, { design: empty ? '' : '昨天' }),
            unread: Object.assign({}, this.state.unread, { design: empty ? 0 : this.state.unread.design }),
            liveDiscussion: { version: 2, run, aliceSentAt: null }
          });
        }
      }
      feedStoreKey() { return super.feedStoreKey() + ':scene=' + encodeURIComponent(run); }
      componentDidMount() {
        super.componentDidMount();
        if (this._dec8Viewer !== 'alice') return;
        window.MobeDemoScene = Object.freeze({
          ready: true,
          lines,
          deliver: part => this.sceneQueue(part),
          status: () => this.sceneStatus()
        });
        window.dispatchEvent(new Event('mobe-demo:ready'));
      }
      sceneStatus() {
        const messages = (this.state.threads.design || []).filter(m => m.demoScenePart || m.recapSourceIds || (m.from === 'me' && m.text === lines.alice));
        const alice = messages.some(m => m.from === 'me' && m.text === lines.alice);
        return {
          run, ready: true, conversation: 'design', currentConv: this.state.conv, view: this.state.view,
          next: !alice ? 'alice' : parts.find(p => !messages.some(m => m.demoScenePart === p)) || (messages.some(m => m.recapSourceIds) ? null : 'click-recap'),
          recapReady: this.recapContext('design').messages.length >= 2, recapBusy: this.recapContext('design').busy,
          aliceSentAt: this.state.liveDiscussion?.aliceSentAt || null,
          messages: messages.map(m => ({ id: m.id, from: m.from, text: m.recap ? m.recap.summary : m.text, part: m.recapSourceIds ? 'recap' : m.demoScenePart || 'alice', postId: m.postId || null })),
          postIds: this.state.posts.map(p => p.id)
        };
      }
      say(id, text, context) {
        if (this._dec8Viewer !== 'alice' || id !== 'design') return super.say(id, text, context);
        // Invoke the product send path, then suppress only the recording's generic simulated reply.
        const sent = super.say(id, text, context);
        clearTimeout(this._r);
        const changes = { typing: null };
        if (text === lines.alice && !this.state.liveDiscussion?.aliceSentAt) changes.liveDiscussion = Object.assign({}, this.state.liveDiscussion, { aliceSentAt: Date.now() });
        this.setState(changes);
        if (text === lines.alice) window.dispatchEvent(new CustomEvent('mobe-demo:alice-sent', { detail: { id: sent.id, at: performance.now() } }));
        return sent;
      }
      sceneQueue(part) {
        this._sceneInFlight = this._sceneInFlight || Object.create(null);
        if (this._sceneInFlight[part]) return this._sceneInFlight[part];
        const promise = this.sceneDeliver(part); this._sceneInFlight[part] = promise;
        promise.finally(() => { delete this._sceneInFlight[part]; }); return promise;
      }
      async sceneDeliver(part) {
        if (!parts.includes(part)) return { ok: false, reason: 'unknown-part' };
        const messages = this.state.threads.design || [];
        const previous = messages.find(m => m.demoScenePart === part);
        if (previous) { const stored = this.dec8Save(this.state) && this.persistFeedState(); return { ok: !!stored, duplicate: true, id: previous.id, part, conversation: 'design' }; }
        if (this.sceneStatus().next !== part) return { ok: false, reason: 'out-of-order', expected: this.sceneStatus().next };
        const message = { from: part, text: lines[part] };
        const sent = this.push('design', Object.assign(message, { id: 'scene:' + run + ':' + part, demoScenePart: part }));
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        if (this.state.view === 'chat' && this.state.conv === 'design') {
          const element = Array.from(document.querySelectorAll('.chat-msg[data-message-id]')).find(el => el.getAttribute('data-message-id') === sent.id);
          element?.scrollIntoView({ block: 'end', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
        }
        const stored = this.dec8Save(this.state) && this.persistFeedState();
        return { ok: !!stored, reason: stored ? undefined : 'storage-failed', id: sent.id, part, conversation: 'design' };
      }
    };
  };
})();
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sha256", default=BASELINE_EXPORT, help="Reviewed integrated export SHA-256")
    parser.add_argument("--org", help="Recording organization; otherwise read the prototype default")
    args = parser.parse_args()
    source = args.input.read_bytes()
    if hashlib.sha256(source).hexdigest() != args.sha256.lower():
        parser.error("Input does not match the reviewed export.")
    if args.input.resolve() == args.output.resolve():
        parser.error("Choose a separate output path.")
    html = source.decode("utf-8")
    if "DEC8_EXPLICIT_RECAP_V1" not in html:
        parser.error("Integrated explicit recap product patch is required.")
    literals = re.findall(r"org:\s*props\s*&&\s*props\.startWithOrg\s*\?\s*('(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\")\s*:\s*null", html)
    defaults = {ast.literal_eval(value) for value in literals}
    if args.org is None and len(defaults) != 1:
        parser.error("Cannot uniquely read the prototype organization; pass --org explicitly.")
    scene_org = args.org if args.org is not None else next(iter(defaults))
    if not scene_org.strip() or len(scene_org) > 160:
        parser.error("Organization must contain 1 to 160 characters.")
    adapter = SCENE_ADAPTER.replace("__SCENE_ORG__", json.dumps(scene_org.strip(), ensure_ascii=False).replace("<", "\\u003c"))
    # Keep this take's saved records and browser communication isolated from the real prototype.
    take = "encodeURIComponent(new URLSearchParams(location.search).get('sceneRun') || 'take-1')"
    for suffix in ("role-v1:", "inbox-v1:", "publication-requests-v1"):
        prefix = "'mobe-dec8-" + suffix + "'"
        clocked = "'mobe-dec8-explicit-discussion-" + suffix.rstrip(":") + ":' + " + take
        if suffix.endswith(":"):
            clocked += " + ':'"
        if prefix not in html:
            parser.error("Missing recording storage prefix: " + prefix)
        html = html.replace(prefix, clocked)
    marker = "];</script><script>window.__resources="
    if html.count(marker) != 1:
        parser.error("Cannot uniquely locate the compiled main component.")
    replacement = '];</script><script id="mobe-live-discussion-adapter">' + adapter + '</script><script>window.__resources='
    output = html.replace(marker, replacement).encode("utf-8")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(output)
    print(hashlib.sha256(output).hexdigest())


if __name__ == "__main__":
    main()
