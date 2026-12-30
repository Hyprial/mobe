import assert from 'node:assert/strict';
import { test, vi } from 'vitest';
import { agentUnread } from './agent-unread.mjs';

const run = vi.hoisted(() => ({}));
vi.mock('./notices.mjs', () => ({
  noticeDesk: (size, visit) => visit(run.session),
  snapshot: () => run.bell(),
  badge: (page, count) => assert.equal(run.bell().length, count),
}));
vi.mock('../support/browser.mjs', () => ({ recentConversation: (page, id) => page.row(id) }));
vi.mock('../support/home.mjs', () => ({ waitFor: async check => assert.ok(await check()), delay: () => run.settled() }));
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

async function scenario(fault) {
  const data = { owner: 'owner', direct: 'chat', sender: 'agent', other: 'group', anchor: 'initial', legacy: 'thread' };
  const replies = [];
  let selected, draft, painted = false;
  run.settled = () => { painted = true; };
  const active = () => selected === data.direct;
  const count = () => active() ? Number(fault === 'not cleared' || (fault === 'counts active' || fault === 'late count' && painted) && replies.length === 2)
    : Number(replies.length > 0 && fault !== 'no badge');
  const mark = { count, innerText: () => '1', isVisible: () => count() > 0 };
  const recent = {
    waitFor() {},
    locator: () => mark,
    click: () => { selected = data.direct; },
    evaluateAll: (fn, id) => active() && id === data.direct && !count(),
    isVisible: () => true,
    count: () => 1,
  };
  const page = {
    row: id => { assert.equal(id, data.direct); return recent; },
    select: id => { selected = id; },
    bringToFront() {},
    evaluate: () => fault !== 'unfocused' && (fault !== 'lost focus' || !active()),
    input: { fill: value => { draft = value; }, inputValue: () => fault === 'lost draft' ? '' : draft },
    item: id => ({
      waitFor: () => assert.equal(id, data.anchor),
      isVisible: () => id === data.anchor ? selected === data.other : active(),
      count: () => fault === 'duplicate active' ? 2 : 1,
      getByText: text => ({ first: () => ({ waitFor: () => {
        assert.ok(active() && replies.some(row => row.message === text && row.messageId === id));
      } }) }),
    }),
    sidebar: ids => {
      assert.deepEqual(ids, [data.direct, data.other]);
      const total = fault === 'missing total' ? 0 : active() && fault === 'stale total' ? 1 : count();
      return { counts: [count(), 0], total, selected: [selected] };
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
        if (!(error instanceof assert.AssertionError)) throw error;
        phases[key] = 'F';
        return false;
      }
    },
  });
  return [['action', 'outcome', 'recovery'].map(key => phases[key]).join(''), replies.length];
}

for (const [description, verdict, sends] of [
  ['correct counts', 'PPP', 2],
  ['unfocused', 'BBB', 0],
  ['lost draft', 'PFB', 2],
  ['missing total', 'PFP', 2],
  ['no badge', 'PFB', 2],
  ['stale total', 'PPF', 2],
  ['not cleared', 'PPF', 1],
  ['counts active', 'PPF', 2],
  ['late count', 'PPF', 2],
  ['lost focus', 'PPB', 1],
  ['mixed bell', 'PPF', 2],
  ['other sender', 'PPF', 2],
  ['duplicate active', 'PPF', 2],
]) test('Agent direct conversation with ' + description, async () => {
  assert.deepEqual(await scenario(description), [verdict, sends]);
});
