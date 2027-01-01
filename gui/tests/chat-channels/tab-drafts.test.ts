import { beforeEach, expect, it, vi } from 'vitest';
import { TabDrafts } from '../../src/features/chat-channels';

const sessions = [
  { peer: 'agent:a', conversationId: 'A' },
  { peer: 'agent:a', conversationId: 'B' },
  { peer: 'agent:b', conversationId: 'A' },
];
const groups = [{ conversationId: 'A' }];
const first = ['direct', 'agent:a', 'A'] as const;
const group = ['group', 'A'] as const;
const open = (identity = 'one', reload = true) => new TabDrafts(sessionStorage, identity, reload);

beforeEach(() => {
  sessionStorage.clear();
  sessionStorage.setItem('other', 'keep');
});

it('recovers only listed drafts after a reload and separates peers, conversations and groups', () => {
  const a = open('one', false);
  a.allow(sessions, groups);
  a.save(first, 'first\nline', { enabled: true, tags: 'one, two' });
  a.save(['direct', 'agent:a', 'B'], 'second');
  a.save(['direct', 'agent:b', 'A'], 'other peer');
  a.save(group, 'group');
  a.save(['group', 'unlisted'], 'private');
  const b = open();
  expect(b.read(first)).toBeUndefined();
  b.allow(sessions, groups);
  expect(b.read(first)).toEqual({ text: 'first\nline', recap: { enabled: true, tags: 'one, two' } });
  expect(b.read(['direct', 'agent:a', 'B'])?.text).toBe('second');
  expect(b.read(['direct', 'agent:b', 'A'])?.text).toBe('other peer');
  expect(b.read(group)?.text).toBe('group');
  expect(JSON.stringify(sessionStorage)).not.toContain('private');
  b.save(first, '');
  b.allow(sessions, []);
  const c = open();
  c.allow(sessions, groups);
  expect(c.read(group)).toBeUndefined();
  expect(c.read(first)).toBeUndefined();
  expect(c.read(['direct', 'agent:a', 'B'])?.text).toBe('second');
});

it.each(['new tab', 'owner change', 'logout'])('drops all old drafts on %s', reason => {
  const a = open();
  a.allow(sessions, groups);
  a.save(first, 'private');
  a.save(group, 'private group');
  if (reason === 'logout') a.retire(true);
  else open(reason === 'owner change' ? 'two' : 'one', reason !== 'new tab');
  const b = open();
  b.allow(sessions, groups);
  expect(b.read(first)).toBeUndefined();
  expect(b.read(group)).toBeUndefined();
  expect(sessionStorage.length).toBe(1);
  expect(sessionStorage.getItem('other')).toBe('keep');
});

it('never recovers a pending or unknown send and restores a refusal only until further input', () => {
  const a = open();
  a.allow(sessions, groups);
  a.save(first, 'pending');
  const finish = a.sending(first);
  expect(JSON.stringify(sessionStorage)).not.toContain('pending');
  finish('refused');
  expect(a.read(first)?.text).toBe('pending');
  const done = a.sending(first);
  a.save(first, 'new input');
  done('refused');
  expect(a.read(first)?.text).toBe('new input');
  a.sending(first)('unknown');
  expect(a.read(first)).toBeUndefined();
  a.save(group, 'do not revive');
  const late = a.sending(group);
  a.retire(true);
  late('refused');
  a.save(group, 'stale');
  expect(sessionStorage.length).toBe(1);
});

it('discards corrupt data, caps storage and tolerates unavailable browser storage', () => {
  const a = open();
  a.allow(sessions, groups);
  a.save(group, 'old');
  const key = Object.keys(sessionStorage).find(k => k !== 'other')!;
  sessionStorage.setItem(key, '{bad');
  const b = open();
  b.allow(sessions, groups);
  expect(b.read(group)).toBeUndefined();
  b.save(first, 'x'.repeat(300_000));
  expect(b.notice).toBeTruthy();
  expect(sessionStorage.getItem(key)).toBeNull();
  const fail = vi.fn(() => { throw new Error('denied'); });
  const blocked = new TabDrafts({ getItem: fail, setItem: fail, removeItem: fail }, 'one', true);
  blocked.allow(sessions, groups);
  blocked.save(group, 'text');
  expect(blocked.notice).toBeTruthy();
  expect(blocked.read(group)).toBeUndefined();
});

it('requires both fresh directory and membership evidence without restoring any pending send', () => {
  const store = open();
  store.allow(sessions, groups);
  store.groupAccess('A', 'original', true);
  store.save(group, 'unfinished');
  store.save(first, 'another conversation');
  store.groupAccess('A', 'original', false);
  expect(store.read(group)).toBeUndefined();
  expect(store.read(first)?.text).toBe('another conversation');
  store.allow(sessions, []);
  store.groupAccess('A', 'original', true);
  expect(store.read(group)).toBeUndefined();
  expect(JSON.stringify(sessionStorage)).not.toContain('unfinished');
  store.allow(sessions, groups);
  expect(store.read(group)?.text).toBe('unfinished');
  const settle = store.sending(group);
  store.allow(sessions, []);
  store.allow(sessions, groups);
  store.groupAccess('A', 'original', true);
  settle('refused');
  expect(store.read(group)).toBeUndefined();
});

it.each(['root', 'topic', 'offline'])('discards all related phone drafts on removal reported by %s', from => {
  const directory = ['root', 'topic', 'sibling', 'unrelated'].map(conversationId => ({ conversationId }));
  const create = () => new TabDrafts(sessionStorage, 'phone', true, true);
  let store = create();
  const prepare = () => {
    store.allow([], directory);
    store.groupAccess('root', 'first', true);
    store.groupAccess('unrelated', 'second', true);
    for (const { conversationId: id } of directory) {
      if (id === 'topic' || id === 'sibling') store.linkGroup(id, 'root');
      store.confirmConversation(['group', id], 'org', id);
    }
  };
  prepare();
  for (const { conversationId: id } of directory) {
    store.save(['group', id], id, { enabled: true, tags: id + '-tags' });
    expect(store.read(['group', id])?.text).toBe(id);
  }
  if (from === 'offline') {
    store.retire(false);
    store = create();
    store.allow([], directory);
  }
  const settle = store.sending(['group', 'topic']);
  store.discardGroup(from === 'topic' ? 'topic' : 'root');
  expect(JSON.stringify(sessionStorage)).not.toContain('sibling-tags');
  expect(store.verified(['group', 'root'], 'org', 'root')).toBe(false);
  prepare();
  settle('not-started');
  for (const id of ['root', 'topic', 'sibling']) expect(store.read(['group', id])).toBeUndefined();
  expect(store.read(['group', 'unrelated'])?.text).toBe('unrelated');
});
