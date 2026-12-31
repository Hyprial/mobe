/** Exercise both roles through the paired step recorder with controlled read positions and UI observations. */
import assert from 'node:assert/strict';
import { test, vi } from 'vitest';
import { runChecks } from './paired-session.mjs';
import './paired-unread.mjs';

const run = vi.hoisted(() => ({}));
vi.mock('./paired-session.mjs', async original => ({
  ...await original(),
  pairedProduct: (id, exercise) => { run.exercise = exercise; },
  until: async (read, complete) => {
    const first = await read();
    return complete(first) ? first : read();
  },
  personal: () => 'personal',
  admission: () => ({ joinId: 'original' }),
  history: () => [{ from: 'member', message: run.ready }],
}));
vi.mock('./notices.mjs', () => ({
  snapshot: () => ['untouched'],
  badge: (_, n) => assert.equal(n, 1),
}));
vi.mock('../support/browser.mjs', () => ({
  recentConversation: (page, id) => ({ click: () => page.open(id) }),
}));
vi.mock('../support/home.mjs', async original => ({ ...await original(), delay: async () => {} }));
vi.mock('./unread-state.mjs', async original => ({
  ...await original(), sidebarCounts: page => page.sidebar(),
}));

async function scenario(role, faults) {
  const session = 'a'.repeat(64);
  const marker = 'mobe-pair-' + '3'.repeat(32);
  const pair = role === 'A' ? { role, session, marker } : { role, session };
  run.ready = marker + ' window open';
  let writes = 0, stage = 'before', samples = 0, views = 0;
  const received = { synced: 0, reloaded: 0 };
  const groups = ['first', 'second'];
  const counts = () => stage === 'before' ? [1, 1] : [1, 0];
  const faulty = kind => faults.includes(stage + ' ' + kind);
  const page = {
    sidebar() {
      views++;
      const main = faulty('main increased') ? 1 : 0;
      const others = faults.includes('extra') ? [[faulty('renamed') ? 'replacement' : 'other', 1]] : [];
      const total = counts()[1] + 1 + main + others.length + (faulty('surplus') ? 2 : 0);
      if (faulty('sidebar unavailable') || (views === 2 && faulty('sidebar lost'))) return null;
      const view = { counts: counts(), selected: writes ? ['second'] : [], total, others, main };
      if (faulty('sidebar transient') && views === 1) view.total++;
      if (faulty('sidebar unreadable')) view.total = null;
      if (faulty('sidebar zero total')) view.total = 0;
      if (faulty('sidebar missing first')) view.counts[0] = null;
      if (faulty('sidebar missing second')) view.counts[1] = null;
      if (faulty('sidebar wrong first')) view.counts[0] = 0;
      if (faulty('sidebar wrong second')) view.counts[1] = 2;
      return view;
    },
    open(id) {
      assert.equal(id, 'second');
      stage = 'synced';
      writes++;
    },
    context: () => ({ setOffline() {} }),
    reload: () => { stage = 'reloaded'; },
    waitForResponse: () => ({ status: () => 200 }),
  };
  const member = {
    account: 'synthetic', device: 'device-' + role, from: 'member',
    async call(method, params) {
      if (method === 'conversations.post') {
        assert.equal(params.message, run.ready);
        stage = 'synced';
        return { conversationId: 'first', messageId: 'own-control' };
      }
      assert.equal(method, 'conversations.unread.list');
      assert.deepEqual(params.conversationIds, groups);
      const original = faults.includes('existing') ? 'own-previous' : null;
      const first = faulty('moved') ? 'own-control' : original;
      const second = stage === 'before' || faulty('miss') ? null : 'incoming-two';
      const items = [
        { conversationId: 'second', unreadCount: counts()[1], lastReadMessageId: second },
        { conversationId: 'first', unreadCount: 1, lastReadMessageId: first },
      ];
      if (stage === 'before') {
        samples++;
        if (samples === 2 && faulty('interrupted')) throw new Error('transport unavailable');
      } else {
        const pending = faulty('delayed');
        const index = ++received[stage];
        if (pending && index === 1) {
          items[0].lastReadMessageId = 'in-transit';
          items[0].unreadCount = 1;
        } else if (index === (pending ? 2 : 1)) {
          if (faulty('stale count')) items[0].unreadCount = 1;
          if (faulty('wrong first')) items[1].unreadCount = 2;
          if (faulty('offset')) items[1].unreadCount = 0;
        } else if (faulty('late count')) items[0].unreadCount = 1;
      }
      if (samples === 1 && faulty('initial overcount')) items[1].unreadCount = 2;
      if (samples === 1 && faulty('initial second overcount')) items[0].unreadCount = 2;
      if (samples === 1 && faulty('initial offset')) items[0].unreadCount = 0;
      if (faulty('missing') || faulty('first gap') && samples === 1) delete items[1].lastReadMessageId;
      if (faulty('first malformed') && samples === 1) items[1].lastReadMessageId = ' ';
      if (faulty('second conflict') && samples === 2) items[1].lastReadMessageId = 'own-control';
      if (faulty('later bad row') && samples === 2) items[0].unreadCount = -1;
      if (faulty('later wrong count') && samples === 2) items[0].unreadCount = 0;
      if (faulty('later missing row') && samples === 2) items.shift();
      if (faulty('second missing')) delete items[0].lastReadMessageId;
      if (faulty('second malformed')) items[0].lastReadMessageId = '';
      if (faulty('second absent')) items.shift();
      if (faulty('second duplicate')) items.push({ ...items[0] });
      if (faulty('second bad count')) items[0].unreadCount = -1;
      return { items };
    },
    async ipc(method, { path }) {
      if (method === 'orgfs.stat') return { space_id: 'personal', version: 2 };
      assert.equal(method, 'orgfs.ls');
      return { nodes: [{ name: path ? 'block-state.blocks' : 'personal' }] };
    },
  };
  const result = await runChecks(pair, tools => run.exercise({
    ...tools, member, groups, pair, homeId: 'personal',
    admissions: groups.map(() => ({ joinId: 'original' })),
    session: { page, count: () => writes },
    setup: { ids: ['incoming-one', 'incoming-two'], originalVersion: 1, before: ['untouched'], bellCount: 1, marker },
  }));
  if (faults.includes('before interrupted')) {
    assert.equal(samples, 2);
    const retried = faults.some(fault => fault === 'before surplus' || fault.startsWith('before sidebar '));
    assert.equal(views, retried ? 2 : 1);
    assert.equal(writes, 0);
    assert.equal(stage, 'before');
  } else {
    assert.equal(writes, role === 'A' ? 0 : 1);
    assert.equal(stage, 'reloaded');
  }
  if (faults.some(fault => fault.startsWith('before initial '))) assert.equal(samples, 2);
  return Object.values(result.checks).map(s => s[0]).join('');
}

for (const role of ['A', 'B']) {
  for (const [verdict, ...faults] of [
    ['PPP'],
    ['PPP', 'existing'],
    ['PPP', 'extra'],
    ['FBB', 'before surplus'],
    ['FBB', 'before surplus', 'synced main increased', 'reloaded main increased'],
    ['FBB', 'before initial overcount'],
    ['FBB', 'before initial second overcount'],
    ['FBB', 'before initial overcount', 'before initial offset'],
    ['FFB', 'before initial overcount', 'synced main increased'],
    ['FBF', 'before initial overcount', 'reloaded main increased'],
    ['FFF', 'before initial overcount', 'synced moved', 'reloaded moved'],
    ['FFB', 'existing', 'before initial second overcount', 'synced moved'],
    ['FBF', 'extra', 'before initial second overcount', 'reloaded renamed'],
    ['FBB', 'before later missing row'],
    ['FFB', 'before later missing row', 'synced main increased'],
    ['FBF', 'before later missing row', 'reloaded main increased'],
    ['FFF', 'before later missing row', 'synced main increased', 'reloaded main increased'],
    ['FFB', 'before later bad row', 'synced main increased'],
    ['FBF', 'before later wrong count', 'reloaded main increased'],
    ['FFF', 'extra', 'before later missing row', 'synced renamed', 'reloaded renamed'],
    ['FFB', 'before surplus', 'synced surplus'],
    ['FBF', 'before surplus', 'reloaded moved'],
    ['FBB', 'before missing'],
    ['FBB', 'before first gap'],
    ['FFB', 'before first gap', 'synced moved'],
    ['FBF', 'before first gap', 'reloaded moved'],
    ['FFF', 'before first gap', 'synced moved', 'reloaded moved'],
    ['FFB', 'existing', 'before first gap', 'synced moved'],
    ['FBF', 'existing', 'before first gap', 'reloaded moved'],
    ['FFB', 'before first malformed', 'synced moved'],
    ['FBF', 'before first gap', 'before surplus', 'reloaded moved'],
    ['FFB', 'before first gap', 'before later bad row', 'synced moved'],
    ['FBF', 'before second conflict', 'reloaded moved'],
    ['FBB', 'before second missing'],
    ['FFB', 'before second absent', 'synced moved'],
    ['FBF', 'existing', 'before second absent', 'reloaded moved'],
    ['FFB', 'existing', 'before second duplicate', 'synced moved'],
    ['FBF', 'before second bad count', 'reloaded moved'],
    ['FFB', 'before second missing', 'synced moved'],
    ['FBF', 'before second missing', 'reloaded moved'],
    ['FFF', 'before second missing', 'synced moved', 'reloaded moved'],
    ['FFB', 'existing', 'before second missing', 'synced moved'],
    ['FBF', 'existing', 'before second missing', 'reloaded moved'],
    ['FFB', 'before second malformed', 'synced moved'],
    ['FBF', 'before second malformed', 'reloaded moved'],
    ['FFB', 'before second missing', 'synced missing'],
    ['FBF', 'before second missing', 'reloaded missing'],
    ['FFB', 'before second missing', 'synced miss'],
    ['FBF', 'before second missing', 'reloaded miss'],
    ['FFB', 'before missing', 'synced miss'],
    ['BBB', 'before interrupted'],
    ['BBB', 'before sidebar unavailable', 'before interrupted'],
    ['BBB', 'before sidebar missing first', 'before interrupted'],
    ['BBB', 'before sidebar missing second', 'before interrupted'],
    ['BBB', 'before sidebar unreadable', 'before interrupted'],
    ['BBB', 'before sidebar transient', 'before interrupted'],
    ['BBB', 'before sidebar transient', 'before sidebar lost', 'before interrupted'],
    ['FBB', 'before sidebar missing second', 'before surplus', 'before interrupted'],
    ['FBB', 'before sidebar zero total', 'before interrupted'],
    ['FBB', 'before sidebar wrong first', 'before sidebar unreadable', 'before interrupted'],
    ['FBB', 'before sidebar wrong second', 'before sidebar missing first', 'before interrupted'],
    ['FBB', 'before initial overcount', 'before sidebar unavailable', 'before interrupted'],
    ['FBB', 'before first malformed', 'before sidebar unreadable', 'before interrupted'],
    ['FBB', 'before sidebar unavailable'],
    ['FBB', 'before sidebar unreadable'],
    ['FBB', 'before surplus', 'before interrupted'],
    ['FBB', 'before surplus', 'before initial overcount', 'before interrupted'],
    ['BBB', 'existing', 'extra', 'before interrupted'],
    ['FBB', 'before initial overcount', 'before interrupted'],
    ['FBB', 'before initial second overcount', 'before interrupted'],
    ['FBB', 'before first malformed', 'before interrupted'],
    ['PFP', 'synced stale count'],
    ['PPF', 'reloaded stale count'],
    ['PFF', 'synced stale count', 'reloaded stale count'],
    ['PFP', 'synced wrong first'],
    ['PPF', 'reloaded wrong first'],
    ['PFP', 'synced offset', 'synced stale count'],
    ['PPF', 'reloaded offset', 'reloaded stale count'],
    ['PFP', 'synced late count'],
    ['PPF', 'reloaded late count'],
    ['FFB', 'before first gap', 'synced stale count'],
    ['FBF', 'before later missing row', 'reloaded stale count'],
    ['PPP', 'reloaded delayed'],
    ['PPF', 'reloaded delayed', 'reloaded stale count'],
    ...role === 'A' ? [
      ['PPP', 'synced delayed'],
      ['PFP', 'synced delayed', 'synced stale count'],
    ] : [],
    ['PFP', 'synced moved'],
    ['PPF', 'reloaded moved'],
    ['PFP', 'existing', 'synced moved'],
    ['PPF', 'existing', 'reloaded moved'],
    ['PFP', 'synced miss'],
    ['PPF', 'reloaded miss'],
    ['FFF', 'before surplus', 'synced surplus', 'reloaded surplus'],
  ]) test('F27.02 ' + role + ' checks each phase independently ' + faults.join(', '), async () => {
    assert.equal(await scenario(role, faults), verdict);
  });
}
