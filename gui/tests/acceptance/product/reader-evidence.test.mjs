import assert from 'node:assert/strict';
import { test } from 'vitest';
import { createElement } from 'react';
import { render } from '@testing-library/react';
import { ToastHost } from '../../../src/components/ToastHost.tsx';
import { membershipRefusal } from './paired-membership.mjs';
import { sameSource, applyReaderEvidence, flashCount, readInterval, selectedGroup,
  observedFlashes, unreadPageIds, oldNoticeEvidence, chatCleared, reloadEntry, reloadRead,
  readerReload, readerExposure, reloadDirectory, reopenedState, freshNoticeResult, noticeRead, noticeSurface } from './reader-evidence.mjs';

const animation = { frames: ['0', '0.45', '0.45', '0'], repeats: 2, active: true, duration: 600,
  target: true, finished: true, offsets: [0, .4, .6, 1] };

test('only repeated translucent flashes from and back to transparent count', () => {
  assert.equal(flashCount([animation]), 2);
  assert.equal(flashCount([{ ...animation, repeats: 1 }]), 1);
  assert.equal(flashCount([{ ...animation, offsets: [0, .5, 1], frames: ['rgba(0, 0, 0, 0)', 'rgba(0, 0, 0, 0.4)', 'rgba(0, 0, 0, 0)'] }]), 2);
});

for (const [name, update] of Object.entries({
  static: { frames: ['0.5', '0.5'] }, fade: { frames: ['0.4', '0'] },
  opaque: { frames: ['0', '1', '0'] }, invisible: { frames: ['0', '0', '0'] },
  unrelated: { frames: ['', '0.5', ''] }, stopped: { active: false }, instant: { duration: 0 },
})) {
  test('invalid highlight does not count as two pulses: ' + name, () => {
    assert.equal(flashCount([{ ...animation, offsets: [0, .5, 1], ...update }]), 0);
  });
}

const visibleSample = (level, index) => ({ at: index * 16, level, visible: true });
const trace = levels => ({ samples: levels.map(visibleSample), after: [null, null], gone: true, ended: true, single: true });
const twice = trace([0, .08, .45, .32, .01, .07, .45, .09, 0, 0]);

test('two declared cycles with a skipped first cycle and a normal finish produce just one flash', () => {
  assert.equal(flashCount([animation]), 2);
  assert.equal(observedFlashes(trace([0, .1, .45, .23, 0, 0])), 1);
});

test('visible target shows two real peaks, two returns and clears', () => {
  assert.equal(observedFlashes(twice), 2);
  assert.equal(observedFlashes(trace([0, .4, 0, .4, 0, .4, 0])), 3);
});

for (const [label, record] of Object.entries({
  hidden: { ...twice, samples: twice.samples.map((s, i) => ({ ...s, visible: i !== 2 })) },
  opaque: trace([0, 1, 0, .4, 0]),
  never: trace([0, 0, 0]),
  flicker: trace([0, .45, .32, .35, 0]),
  clipped: trace([0, .45, 0, .4, .33]),
  detached: { ...twice, gone: false },
  interrupted: { ...twice, ended: false },
  parallel: { ...twice, single: false },
  stale: { ...twice, samples: twice.samples.map(s => ({ ...s, at: 0 })) },
})) {
  test('cannot confirm two visible pulses: ' + label, () => {
    assert.notEqual(observedFlashes(record), 2);
  });
}

const ordinary = 'rgb(232, 232, 232)|none|1';
const residual = 'rgba(10, 90, 190, 0.3)|none|1';
test('both post-highlight frames must be clear or back to the original surface', () => {
  assert.equal(observedFlashes({ ...twice, baseline: ordinary, after: [ordinary, ordinary] }), 2);
  for (const after of [undefined, [], [null], [residual, residual], [null, residual], [residual, null]]) {
    assert.equal(observedFlashes({ ...twice, baseline: ordinary, after }), 0);
  }
  assert.equal(observedFlashes({ ...twice, after: [residual, residual] }), 0);
});

const recent = { status: 'ready', errors: 0, rows: 1, buttons: 1, visible: true, enabled: true };
test('a connected shell with a late group must wait for the actual list before reopening', () => {
  const pending = { ...recent, status: 'loading', rows: 0 };
  assert.deepEqual([null, pending, recent].map(reloadEntry), [null, null, 'open']);
  assert.equal(reloadEntry({ ...recent, rows: 0 }), 'removed');
  assert.equal(reloadEntry({ ...recent, status: 'empty', rows: 0 }), 'removed');
  assert.equal(reloadEntry({ ...recent, enabled: false }), 'disabled');
});
for (const [name, change] of Object.entries({
  busy: { status: 'loading' }, stale: { errors: 1 }, unconfirmed: { status: 'unconfirmed' },
  duplicate: { rows: 2 }, mixed: { status: 'empty' }, hidden: { visible: false },
  pending: { buttons: 0 }, ambiguous: { buttons: 2 }, unknown: { enabled: undefined },
})) {
  test('the group entry is not settled: ' + name, () => assert.equal(reloadEntry({ ...recent, ...change }), null));
}

const denied = { ok: false, schemaVersion: 1, requestId: 'original', method: 'conversations.history', dispatch: 'dispatched',
  code: 'CONVERSATION_NOT_MEMBER', data: { conversationId: 'g', reason: 'removed' } };
const history = { ok: true, result: { ok: true, conversationId: 'g', entries: [], nextCursor: null, pageCompleteness: 'complete' } };
test('removed or departed members receive an exact domain refusal over HTTP', () => {
  const method = 'feed.blocks.ref.resolve';
  const response = { ...denied, method };
  assert.equal(membershipRefusal(403, response, method, 'g', 'removed'), true);
  assert.equal(membershipRefusal(404, { ...response, code: 'CONVERSATION_NOT_FOUND', data: { conversationId: 'g' } }, method, 'g', 'left'), true);
  for (const status of [200, 404, 500]) assert.equal(membershipRefusal(status, response, method, 'g', 'removed'), false);
  for (const change of [{ ok: true }, { dispatch: 'unknown' }, { method: 'other' }, { schemaVersion: 2 }, { requestId: '' },
    { result: {} }, { code: 'DAEMON_ERROR' }, { data: {} }, { code: undefined, error: response }]) {
    assert.equal(membershipRefusal(403, { ...response, ...change }, method, 'g', 'removed'), false);
  }
});
test('only the original group history or a precise denial is a terminal observation', () => {
  assert.equal(reloadRead('g', 'g', denied, [], 403), 'denied');
  assert.equal(reloadRead('g', 'g', denied, [], 500), null);
  assert.equal(reloadRead('g', 'g', history), 'read');
  assert.equal(reloadRead('g', 'h', denied), null);
  assert.equal(reloadRead('g', 'h', history), null);
  assert.equal(reloadRead('h', 'h', denied), null);
  assert.equal(reloadRead('h', 'h', history), null);
});
for (const [name, response] of Object.entries({
  noCompleteness: { ok: true, result: { ok: true, conversationId: 'g', entries: [], nextCursor: null } },
  unknownCompleteness: { ok: true, result: { ...history.result, pageCompleteness: 'unknown' } },
  empty: {}, unavailable: { ok: false }, partial: { ok: true, result: { ...history.result, pageCompleteness: 'syncing' } },
  incomplete: { ok: true, result: { ...history.result, recordAvailable: false } },
  unknown: { ...denied, code: 'OTHER' },
  wrongReason: { ...denied, data: { conversationId: 'g', reason: 'left' } },
  wrongRow: { ok: true, result: { ...history.result, entries: [{ conversationId: 'h' }] } },
  missingEntries: { ok: true, result: { ...history.result, entries: null } },
})) {
  test('reopening a group without final evidence: ' + name, () => assert.equal(reloadRead('g', 'g', response, [], response?.ok === false ? 403 : 200), null));
}

test('a partial or unrelated directory cannot establish that the group has gone', () => {
  const groups = { ok: true, conversations: [{ conversationId: 'g' }], nextCursor: null };
  const list = (params, update = {}) => reloadDirectory('g', params, { ok: true, result: { ...groups, ...update } });
  const query = { kinds: ['direct', 'group'] };
  assert.equal(list(query), 'listed');
  assert.equal(list({ kinds: ['group'] }, { conversations: [] }), 'absent');
  assert.equal(list({ kinds: ['direct'] }), null);
  assert.equal(list({ ...query, cursor: 'later' }), null);
  assert.equal(list(query, { nextCursor: 'later' }), null);
  assert.equal(list(query, { recordAvailable: false }), null);
  assert.equal(list(query, { conversations: [{}] }), null);
});

for (const kinds of [undefined, null, [], 'group', ['direct'], ['group', 'direct', 'other']]) {
  test('a direct or malformed directory cannot establish removal: ' + JSON.stringify(kinds), () => {
    const result = { ok: true, conversations: [], nextCursor: null };
    assert.equal(reloadDirectory('g', kinds === undefined ? {} : { kinds }, { ok: true, result }), null);
  });
}

test('a direct-only response arriving first must not settle the group list', () => {
  const result = { ok: true, conversations: [{ conversationId: 'direct' }], nextCursor: null };
  assert.equal(reloadDirectory('g', {}, { ok: true, result }), null);
  result.conversations.push({ conversationId: 'g' });
  assert.equal(reloadDirectory('g', { kinds: ['direct', 'group'] }, { ok: true, result }), 'listed');
});

test('readback needs a selected and loaded chat, precise refusal does not', () => {
  assert.equal(reopenedState(['denied'], false, 'error'), 'denied');
  assert.equal(reopenedState(['read'], true, 'empty'), 'read');
  assert.equal(reopenedState(['read'], true, 'ready'), 'read');
  assert.equal(reopenedState(['read'], false, 'ready'), null);
  assert.equal(reopenedState(['read'], true, 'loading'), null);
  assert.equal(reopenedState([], true, 'ready'), null);
  assert.equal(reopenedState(['exposed', 'denied'], false, 'error'), 'exposed');
});

for (const row of [{ messageId: 'secret' }, { replyTo: { messageId: 'secret' } }, { message: 'hidden quote' }]) {
  test('the original text or reference is a leak even when the page is incomplete: ' + Object.keys(row)[0], () => {
    const result = { ...history.result, entries: [{ ...row, conversationId: 'g' }], pageCompleteness: 'syncing' };
    assert.equal(reloadRead('g', 'g', { ok: true, result }, [{ id: 'secret', text: 'hidden' }]), 'exposed');
  });
}

test('closing a popup over a roster or replacing an unrelated alert is inconclusive', () => {
  const node = {};
  const old = [{ node, text: 'A B', member: true }];
  assert.equal(freshNoticeResult([old, [{ node, text: 'A B', member: true }], 'member']), false);
  assert.equal(freshNoticeResult([old, [], 'member']), false);
  assert.equal(freshNoticeResult([old, [{ node, text: 'A', member: true }], 'member']), true);
  assert.equal(freshNoticeResult([old, [{ node: {}, text: 'A B', member: true }], 'member']), true);
  assert.equal(freshNoticeResult([[], [{ node, text: 'refused', refused: true }], 'refused']), true);
  assert.equal(freshNoticeResult([[], [{ node, text: 'unrelated alert' }], 'member']), false);
  assert.equal(freshNoticeResult([[], [{ node, text: 'another organization', member: false }], 'member']), false);
});

for (const [example, members] of Object.entries({
  missing: [{ user: 'user:remaining' }],
  wrong: [{ user: 'user:remaining', space_id: 'b' }],
  mixed: [{ user: 'user:remaining', space_id: 't' }, { user: 'someone', space_id: 'b' }],
})) {
  test('the original space must match the returned member rows: ' + example, () => {
    const target = { org: 'group-t', space: 't', peer: 'remaining' };
    assert.equal(noticeRead(target, 'orgfs.members', { spaceId: 't' }, { ok: true, result: { members } }), null);
  });
}

test('only fresh refusal text in the toast host and a matching absence read confirm a deleted target', () => {
  const target = { org: 'group-t', space: 't', peer: null };
  const proof = orgs => noticeRead(target, 'org.list', {}, { ok: true, result: { orgs } });
  const message = '暂时无法打开成员名册，请检查网络和组织访问权限。';
  const notice = { id: 1, tone: 'error', text: message };
  const toast = notices => createElement(ToastHost, { notices, dispatch() {} });
  const view = render(toast([notice]));
  const snapshot = () => {
    for (const node of view.container.querySelectorAll('.toast-text')) {
      node.checkVisibility = options => {
        assert.deepEqual(options, { opacityProperty: true, visibilityProperty: true });
        return !node.hidden;
      };
      Object.defineProperty(node, 'innerText', { configurable: true, get() { return node.textContent; } });
    }
    return noticeSurface(null);
  };
  const old = snapshot();
  assert.equal(freshNoticeResult([old, snapshot(), proof([])]), false);
  view.rerender(toast([notice, { ...notice, id: 2, text: '网络暂不可用' }]));
  assert.equal(freshNoticeResult([old, snapshot(), proof([])]), false);
  view.rerender(toast([notice, { ...notice, id: 3 }]));
  const after = snapshot();
  assert.equal(freshNoticeResult([old, after, proof([{ org: 'group-t', spaceId: 'b' }])]), false);
  assert.equal(freshNoticeResult([old, after, proof([{ org: 'group-b', spaceId: 't' }])]), false);
  assert.equal(freshNoticeResult([old, after, proof([])]), true);
  after.find(row => old.every(previous => previous.node !== row.node)).node.hidden = true;
  assert.equal(freshNoticeResult([old, snapshot(), proof([])]), false);
});

test('only member reads and an unavailable target from the same organization count', () => {
  const target = { org: 'group-t', space: 't', peer: 'remaining' };
  const members = response => noticeRead(target, 'orgfs.members', { spaceId: 't' }, { ok: true, result: response });
  const result = { members: [{ user: 'user:remaining', space_id: 't' }] };
  assert.equal(members(result), 'member');
  assert.equal(members({ members: [{ user: 'somebody else', space_id: 't' }] }), null);
  assert.equal(members({ ...result, identityError: true }), null);
  assert.equal(noticeRead(target, 'orgfs.members', { spaceId: 'other' }, { ok: true, result }), null);
  assert.equal(noticeRead(target, 'orgfs.members', { spaceId: 't' }, { ok: false, result }), null);
  assert.equal(noticeRead(target, 'org.list', {}, { ok: true, result: { orgs: [] } }), null);
  const missing = { ...target, peer: null };
  const absent = orgs => noticeRead(missing, 'org.list', {}, { ok: true, result: { orgs } });
  assert.equal(absent([{ org: 'group-b', spaceId: 'b' }]), 'refused');
  assert.equal(absent([{ org: 'group-t', spaceId: 't' }]), null);
  assert.equal(absent([{ org: 'group-b', spaceId: 't' }]), null);
  assert.equal(absent([{ org: 'group-t', spaceId: 'b' }]), null);
  assert.equal(absent([{}]), null);
  assert.equal(absent(undefined), null);
  assert.equal(noticeRead(missing, 'notifications.status', {}, { ok: true, result: { orgs: [] } }), null);
});

test('the same member list or arbitrary toast does not confirm a notice target', () => {
  const header = { node: {}, text: 'roster', member: true };
  const error = { node: {}, text: '暂时无法打开成员名册，请检查网络和组织访问权限。', refused: true };
  assert.equal(freshNoticeResult([[], [header], null]), false);
  assert.equal(freshNoticeResult([[], [header], 'refused']), false);
  assert.equal(freshNoticeResult([[], [error], 'member']), false);
  assert.equal(freshNoticeResult([[], [{ node: {}, text: 'unrelated alert' }], 'refused']), false);
  assert.equal(freshNoticeResult([[header], [header], 'member']), false);
  assert.equal(freshNoticeResult([[], [header], 'member']), true);
  assert.equal(freshNoticeResult([[], [error], 'refused']), true);
});

const ordered = Array.from({ length: 23 }, (_, index) => ({ id: String(index + 1) }));
const state = ordered.map(({ id }, i) => [id, i !== 0 && i !== 21]);
const selectedIds = state.filter(([, unread]) => unread).map(([id]) => id);

test('the unread continuation has an older read row to exclude and an unread one to keep', () => {
  assert.deepEqual(unreadPageIds(ordered, state, 20), selectedIds);
  assert.deepEqual(selectedIds.slice(20), ['23']);
  assert.deepEqual(ordered.slice(21).map(event => event.id), ['22', '23']);
});

for (const [label, entries] of Object.entries({
  'missing older read item': state.map(([id, flag]) => [id, id === '22' || flag]),
  'no next unread': state.slice(0, -1),
  'unread before the cursor lost': state.filter(([id]) => id !== '7'),
  'duplicate row': [...state.slice(0, -1), state[21]],
  'wrong order': [...state].reverse(),
})) {
  test('insufficient filter evidence: ' + label, () => {
    assert.throws(() => unreadPageIds(ordered, entries, 20), assert.AssertionError);
  });
}

test('disabled and clicked old notices require different positive observations', () => {
  assert.equal(oldNoticeEvidence({ unique: true, visible: true, disabled: true, clicked: false }), 'disabled');
  assert.equal(oldNoticeEvidence({ unique: true, visible: true, disabled: false, clicked: true, observed: true }), 'opened');
  for (const missing of [{}, { unique: false }, { visible: false }, { disabled: false, clicked: false },
    { clicked: true, observed: false }, { disabled: true, clicked: true }]) {
    assert.equal(oldNoticeEvidence({ unique: true, visible: true, ...missing }), null);
  }
});

const privateRows = [{ id: 'p', text: 'body' }, { id: 'q', text: 'comment' }, { id: 'r', text: 'answer' }];
const clean = { rows: ['elsewhere'], highlights: [], quotes: [], text: 'other' };
test('old chat can show unrelated messages after membership ends', () => {
  assert.equal(chatCleared(privateRows, clean), true);
});

for (const [label, delta] of Object.entries({
  original: { rows: ['p'] }, located: { highlights: ['p'] }, quote: { quotes: ['p'] },
  nested: { quotes: ['q'] }, reply: { rows: ['r'] }, leaked: { text: 'prior answer' },
})) {
  test('cannot confirm removal if old chat retains ' + label, () => {
    assert.equal(chatCleared(privateRows, { ...clean, ...delta }), false);
  });
}

const first = { conversationId: 'g1', blockId: 'post1' };
const annotation = { ...animation, offsets: [0, .25, .5, .75, 1], frames: ['0', '.35', '0', '.35', '0'] };

test('two full pulses per iteration must not repeat twice', () => {
  assert.equal(flashCount([annotation]), 4);
});

test('one cycle may contain both pauses and both pulses', () => {
  assert.equal(flashCount([{ ...annotation, repeats: 1 }]), 2);
});

test('parallel single pulses cannot be counted as two', () => {
  const once = { ...animation, repeats: 1 };
  assert.equal(flashCount([once, once]), 0);
});

for (const [label, values] of Object.entries({
  child: { target: false },
  interrupted: { finished: false },
  fractional: { repeats: 2.5 },
  'no elapsed time': { offsets: [0, 0, 0, 1] },
  'clipped endpoints': { offsets: [.1, .4, .6, .9] },
})) {
  test('ignore ineffective or unrelated highlight: ' + label, () => {
    assert.equal(flashCount([{ ...animation, ...values }]), 0);
  });
}

test('only one selected row with the intended conversation qualifies', () => {
  assert.equal(selectedGroup(['g2'], 'g2'), true);
  for (const selected of [[], ['g1'], ['g1', 'g2'], ['g2', 'g2'], [null]]) {
    assert.equal(selectedGroup(selected, 'g2'), false);
  }
});

const active = { at: 0, focused: true, visible: true, online: true, clear: true, full: true };

test('exactly 1.2 seconds with the same visible post is sufficient', () => {
  assert.equal(readInterval([active, { ...active, at: 700 }], 1200, [first], first), 1200);
  assert.equal(readInterval([active, { ...active, at: 1201, full: false }], 1200, [first], first), 1200);
});

test('do not start on Escape if the overlay is still present', () => {
  const trace = [{ ...active, clear: false }, { ...active, at: 250 }];
  assert.equal(readInterval(trace, 1250, [first], first), 1000);
  assert.equal(readInterval(trace, 1450, [first], first), 1200);
});

for (const key of ['focused', 'visible', 'online', 'clear', 'full']) {
  test('restart the entire interval after losing ' + key, () => {
    const trace = [active, { ...active, [key]: false, at: 1000 }, { ...active, at: 1001 }];
    assert.equal(readInterval(trace, 1000, [first], first), null);
    assert.equal(readInterval(trace, 2200, [first], first), 1199);
    assert.equal(readInterval(trace, 2201, [first], first), 1200);
  });
}

test('same-group reads must not pass before the first target has had its full interval', () => {
  assert.equal(readInterval([active], 200, [first], first), 200);
  for (const items of [[], [first, first], [{ ...first, blockId: 'post2' }], [{ ...first, conversationId: 'g2' }]]) {
    assert.equal(readInterval([active], 1200, items, first), null);
  }
});

test('no interval inferred from missing or invalid browser timings', () => {
  assert.equal(readInterval([], 1250, [first], first), null);
  assert.equal(readInterval([active], NaN, [first], first), null);
  assert.equal(readInterval([{ ...active, at: 1600 }], 1500, [first], first), null);
});

const original = {
  org: 'workspace-1', conversationId: 'group-1', blockId: 'post-1', message: 'content',
  ref: 'mobe://feed/group-1/post-1',
};

for (const field of Object.keys(original)) {
  test('no removal based on a second post with mismatched ' + field, () => {
    assert.equal(sameSource(original, { ...original, [field]: 'other' }), false);
    assert.equal(sameSource(original, { ...original, [field]: '' }), false);
  });
}

test('both replicas provide the exact same readable source before removal', () => {
  assert.equal(sameSource(original, { ...original, tag: 'extra' }), true);
  assert.equal(sameSource(original, null), false);
  assert.equal(sameSource({ ...original, org: null }, { ...original, org: null }), false);
});

const complete = { stage: 'reader-access', mode: 'link', before: true, removed: true, hidden: true };
async function status(result, mode = 'link') {
  const checks = {};
  const check = async (step, run) => {
    try {
      await run();
      checks[step] = 'pass';
    } catch (error) {
      assert.ok(error instanceof assert.AssertionError);
      checks[step] = 'fail';
    }
  };
  await applyReaderEvidence(result, mode, check, step => { checks[step] = 'blocked'; });
  return checks;
}

for (const partial of [{}, { stage: 'shared-post-unavailable' }, { ...complete, mode: 'reply' },
  { ...complete, before: null }, { ...complete, before: 1 }]) {
  test('missing prerequisites keep the cross-account check blocked · ' + JSON.stringify(partial), async () => {
    assert.deepEqual(await status(partial), { outcome: 'blocked', recovery: 'blocked' });
  });
}

test('the writer reading the reply is distinct from the reader sending it', async () => {
  const reply = { ...complete, mode: 'reply' };
  for (const sent of [null, false]) {
    assert.deepEqual(await status({ ...reply, sent, before: null }, 'reply'), {
      action: sent === false ? 'fail' : 'blocked', outcome: 'blocked', recovery: 'blocked',
    });
  }
  assert.deepEqual(await status({ ...reply, sent: true, before: false }, 'reply'), {
    action: 'pass', outcome: 'fail', recovery: 'blocked',
  });
  assert.deepEqual(await status({ ...reply, sent: true }, 'reply'), {
    action: 'pass', outcome: 'pass', recovery: 'pass',
  });
  assert.deepEqual(await status({ ...reply, sent: null }, 'reply'), {
    action: 'blocked', outcome: 'blocked', recovery: 'blocked',
  });
});

test('a reader who could not open the expected link cannot pass revocation', async () => {
  assert.deepEqual(await status({ ...complete, before: false }), { outcome: 'fail', recovery: 'blocked' });
});

test('a wrong removal or content leak fails even if other evidence is unavailable', async () => {
  for (const bad of [{ removed: false, hidden: null }, { removed: null, hidden: false }]) {
    assert.deepEqual(await status({ ...complete, ...bad }), { outcome: 'pass', recovery: 'fail' });
  }
});

test('post removal requires a receipt and a negative observation', async () => {
  for (const bad of [{ removed: null }, { hidden: null }, { hidden: 1 }]) {
    assert.deepEqual(await status({ ...complete, ...bad }), { outcome: 'pass', recovery: 'blocked' });
  }
  assert.deepEqual(await status(complete), { outcome: 'pass', recovery: 'pass' });
});

test('lost read access cannot prove the separate restriction on replying', async () => {
  for (const mode of ['comment', 'retry']) {
    assert.deepEqual(await status({ ...complete, mode }, mode), { recovery: 'blocked' });
    assert.deepEqual(await status({ ...complete, mode, removed: false }, mode), { recovery: 'fail' });
  }
});

test('reloaded reader needs a final response with no removed group content and matching notice', () => {
  const envelope = { ok: true, schemaVersion: 1, method: 'feed.blocks.recover', requestId: 'read', dispatch: 'dispatched' };
  const page = { method: 'feed.blocks.recover', status: 200, main: true, params: { org: 'support', limit: 20 },
    body: { ...envelope, result: { state: 'unpaired', ticket: 'read', items: [], nextCursor: null, total: null } } };
  const result = page.body.result;
  const changed = update => ({ ...page, body: { ...envelope, result: { ...result, ...update } } });
  assert.equal(readerReload('g', 'support', page), 'local');
  assert.equal(readerReload('g', 'support', changed({ state: 'complete', total: 0 })), 'empty');
  assert.equal(readerReload('g', 'support', changed({ items: [{ conversationId: 'other', blockId: 'ok' }] })), 'list');
  for (const override of [{ ok: false }, { method: 'feed.blocks.get' }, { schemaVersion: 2 }, { dispatch: 'unknown' },
    { requestId: '' }, { requestId: undefined }, { code: 'DAEMON_UNAVAILABLE' }]) {
    assert.equal(readerReload('g', 'support', { ...page, body: { ...page.body, ...override } }), null);
  }
  for (const invalid of [null, { ...page, status: 503 }, { ...page, main: false }, { ...page, body: { ok: false, result } },
    { ...page, params: { org: 'other' } }, { ...page, params: { tag: 'narrow' } }, { ...page, params: { cursor: 'later' } },
    { ...page, params: { conversationId: 'other' } }, { ...page, params: { list: 'saved' } },
    changed({ state: 'partial' }), changed({ state: 'syncing' }), changed({ ticket: '' }), changed({ total: 0 }),
    changed({ state: 'complete', total: 1 }), changed({ state: 'complete' }),
    { ...page, params: { ticket: 'old' } },
    changed({ items: [{ conversationId: 'g', blockId: 'old' }] }), changed({ items: [null] }),
    changed({ nextCursor: 'more' }), changed({ items: null })]) {
    assert.equal(readerReload('g', 'support', invalid), null);
  }
  const list = (total, partial) => ({ ...page, method: 'feed.blocks.list',
    body: { ...envelope, method: 'feed.blocks.list', result: { total, partial, items: [], nextCursor: null } } });
  assert.equal(readerReload('g', 'support', list(0, false)), 'empty');
  assert.equal(readerReload('g', 'support', list(1, false)), null);
  assert.equal(readerReload('g', 'support', list(0, true)), null);
});

test('a transient read of a removed post survives a later empty list and a precise denial', () => {
  const target = { conversationId: 'g', blockId: 'old', message: 'private post' };
  for (const [method, result] of [
    ['feed.blocks.recover', { items: [target], state: 'syncing' }],
    ['feed.blocks.list', { items: [{ ...target, blockId: 'another' }], nextCursor: 'more' }],
    ['feed.blocks.get', { item: target }], ['feed.blocks.ref.resolve', target],
    ['feed.blocks.replies.list', { replies: [{ message: 'private reply' }] }],
    ['feed.blocks.related.list', { items: [target] }],
    ['conversations.history', { entries: [{ messageId: 'old' }] }],
  ]) {
    const tracker = readerExposure(target, ['private reply']);
    tracker.observe(method, { conversationId: 'g' }, { ok: true, result });
    tracker.observe('feed.blocks.recover', {}, { ok: true, result: { state: 'unpaired', items: [] } });
    tracker.observe('feed.blocks.get', target, denied);
    assert.equal(tracker.exposed(), true, method);
  }
  const clean = readerExposure(target, []);
  clean.observe('feed.blocks.get', target, denied);
  clean.observe('feed.blocks.recover', {}, { ok: true, result: { items: [{ conversationId: 'other', blockId: 'new' }] } });
  assert.equal(clean.exposed(), false);
});
