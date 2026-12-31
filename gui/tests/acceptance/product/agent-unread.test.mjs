import assert from 'node:assert/strict';
import { afterEach, test, vi } from 'vitest';
import { agentUnread } from './agent-unread.mjs';

const run = vi.hoisted(() => ({}));
vi.mock('./notices.mjs', () => ({
  noticeDesk: (size, visit) => visit(run.session),
  snapshot: () => run.bell(),
  badge: (page, count) => assert.equal(run.bell().length, count),
}));
vi.mock('../support/browser.mjs', () => ({ recentConversation: (page, id) => page.row(id) }));
vi.mock('../support/home.mjs', () => ({
  waitFor: async (check, label) => {
    if (await check()) return;
    if (label === 'visible Agent unread badge' && run.expire) {
      run.expire();
      throw new Error('timed out waiting for ' + label);
    }
    assert.ok(await check());
  },
  delay: () => run.settled(),
}));
vi.mock('./journey.mjs', () => ({ from: 'user:owner' }));
vi.mock('./publication.mjs', () => ({
  select: (page, id) => page.select(id),
  field: page => page.input,
  item: (page, id) => page.item(id),
  conversation: (ipc, id) => ipc('history', id),
}));
vi.mock('./unread-state.mjs', async original => ({
  ...await original(),
  sidebarCounts: (page, ids) => page.sidebar(ids),
}));

afterEach(() => vi.restoreAllMocks());

async function scenario(fault) {
  const blur = () => window.dispatchEvent(new Event('blur'));
  const hide = () => document.dispatchEvent(new Event('visibilitychange'));
  let disposed = 0, detached = 0, disabled = false;
  let watching = false;
  let inFront = true;
  run.expire = fault.includes('badge deadline') ? () => {
    if (fault.includes('blur')) blur();
    if (fault.includes('hidden')) hide();
    if (fault.includes('background')) inFront = false;
  } : null;
  const focus = () => inFront && fault !== 'unfocused' && (fault !== 'lost focus' || !active());
  vi.spyOn(document, 'hasFocus').mockImplementation(focus);
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  const data = { owner: 'owner', direct: 'chat', sender: 'agent', other: 'group', anchor: 'initial', legacy: 'thread' };
  const replies = [];
  let selected, draft, painted = false;
  run.settled = () => {
    painted = true;
    if (fault === 'blur while waiting' || fault === 'failed then blurred') blur();
  };
  const active = () => selected === data.direct;
  const count = () => active() ? Number(fault === 'not cleared' || (fault === 'counts active' || fault === 'late count' && painted) && replies.length === 2)
    : Number(replies.length > 0 && fault !== 'no badge' && !run.expire);
  const mark = { count, innerText: () => '1', isVisible: () => count() > 0 };
  const recent = {
    waitFor() {},
    locator: () => mark,
    click: () => { selected = data.direct; },
    evaluateAll: (fn, id) => active() && id === data.direct && !count(),
    isVisible: () => true,
    count: () => 1,
  };
  const replyVisible = (id, text) => {
    assert.ok(active() && replies.some(row => row.message === text && row.messageId === id));
    if (id === 'm1' && fault === 'blur opening') blur();
    if (id === 'm2') {
      if (fault === 'blur without second' || fault === 'failed then lost second') blur();
      if (fault === 'hidden with second') hide();
      if (fault === 'no second' || fault === 'blur without second' || fault === 'failed then lost second') return false;
    }
    return true;
  };
  const page = {
    context: () => ({
      newCDPSession: target => {
        assert.equal(target, page);
        return {
          send(method, params) {
            assert.equal(method, 'Emulation.setFocusEmulationEnabled');
            assert.deepEqual(params, { enabled: false });
            disabled = true;
          },
          detach() { detached++; },
        };
      },
    }),
    row: id => { assert.equal(id, data.direct); return recent; },
    select: id => { selected = id; },
    bringToFront() {},
    evaluateHandle: fn => {
      const handle = fn();
      watching = true;
      return { evaluate: read => read(handle), dispose: () => { disposed++; } };
    },
    input: { fill: value => { draft = value; }, inputValue: () => (fault === 'lost draft' || fault === 'failed then blurred') ? '' : draft },
    item: id => ({
      waitFor: () => assert.equal(id, data.anchor),
      isVisible: () => id === data.anchor ? selected === data.other : active(),
      count: () => fault === 'duplicate active' ? 2 : 1,
      getByText: text => ({ first: () => ({
        isVisible: () => replyVisible(id, text),
        waitFor: () => assert.ok(replyVisible(id, text)),
      }) }),
    }),
    sidebar: ids => {
      assert.deepEqual(ids, [data.direct, data.other]);
      const stale = fault === 'stale total' || (fault === 'failed then lost second' && replies.length === 1);
      if (fault.startsWith('bad initial') && !replies.length) return null;
      const total = fault === 'missing total' ? 0 : active() && stale ? 1 : count();
      return { counts: [count(), 0], total, selected: [selected], others: [], main: 0 };
    },
  };
  run.bell = () => fault === 'mixed bell' && replies.length === 2 ? ['a'] : ['a', 'b'];
  const ipc = async (method, params) => {
    if (method === 'history') {
      assert.equal(params, data.direct);
      return replies;
    }
    assert.equal(method, 'message.send');
    const { from, to, conversationId, message } = params;
    assert.deepEqual([from, to, conversationId], [data.sender, [data.owner], data.legacy]);
    const messageId = 'm' + (1 + replies.length);
    const actual = fault === 'other sender' && active() ? 'foreign' : from;
    if (!active() && fault === 'blur on first') blur();
    if (active() && fault === 'hidden on second') hide();
    replies.push({ messageId, message, from: actual, to: data.owner, conversationId });
    return { messageId };
  };
  run.session = { page, ipc, fixture: { data } };
  const phases = {};
  await agentUnread({
    block: key => { if (phases[key] !== 'F') phases[key] = 'B'; },
    check: async (key, exercise) => {
      try {
        await exercise();
        phases[key] ??= 'P';
        return true;
      } catch (error) {
        if (!(error instanceof assert.AssertionError || error.message.startsWith('timed out waiting for '))) throw error;
        phases[key] = 'F';
        return false;
      }
    },
  });
  assert.deepEqual([watching, disabled, disposed, detached], [true, true, 1, 1]);
  return [['action', 'outcome', 'recovery'].map(key => phases[key]).join(''), replies.length];
}

for (const [description, verdict, sends] of [
  ['correct counts', 'PPP', 2],
  ['unfocused', 'BBB', 0],
  ['lost draft', 'PFB', 2],
  ['missing total', 'PFP', 2],
  ['no badge', 'PFB', 2],
  ['badge deadline in foreground', 'PFB', 2],
  ['blur at badge deadline', 'PBB', 1],
  ['hidden at badge deadline', 'PBB', 1],
  ['background at badge deadline', 'PBB', 1],
  ['bad initial then blur at badge deadline', 'FBB', 1],
  ['bad initial with foreground badge deadline', 'FFB', 2],
  ['stale total', 'PPF', 2],
  ['not cleared', 'PPF', 1],
  ['counts active', 'PPF', 2],
  ['late count', 'PPF', 2],
  ['lost focus', 'PPB', 1],
  ['blur on first', 'PBB', 1],
  ['hidden on second', 'PPB', 2],
  ['blur while waiting', 'PPB', 2],
  ['failed then blurred', 'PFB', 2],
  ['blur opening', 'PPB', 1],
  ['no second', 'PPF', 2],
  ['blur without second', 'PPB', 2],
  ['hidden with second', 'PPB', 2],
  ['failed then lost second', 'PPF', 2],
  ['mixed bell', 'PPF', 2],
  ['other sender', 'PPF', 2],
  ['duplicate active', 'PPF', 2],
]) test('Agent direct conversation with ' + description, async () => {
  assert.deepEqual(await scenario(description), [verdict, sends]);
});
