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

it('separates group, publication and individual sources and drops them together on a new admission', () => {
  const other = { conversationId: 'B' };
  const plain = ['publication', 'A'] as const;
  const source = ['publication', 'A', 'first'] as const;
  const second = ['publication', 'A', 'second'] as const;
  const a = open('one', false);
  a.allow([], [...groups, other]);
  a.groupAccess('A', 'join-1', true);
  a.save(group, 'chat');
  a.save(plain, 'unquoted', { enabled: true, tags: 'a' });
  a.save(source, 'from first', { enabled: true, tags: 'b' });
  a.save(second, 'from second');
  a.save(['publication', 'B'], 'unrelated');
  a.save(['publication', 'C'], 'inaccessible');
  expect(JSON.stringify(sessionStorage)).not.toContain('inaccessible');
  const b = open();
  expect(b.read(source)).toBeUndefined();
  b.allow([], [...groups, other]);
  b.groupAccess('A', 'join-1', true);
  expect(b.read(group)?.text).toBe('chat');
  expect(b.read(plain)?.recap?.tags).toBe('a');
  expect(b.read(source)).toEqual({ text: 'from first', recap: { enabled: true, tags: 'b' } });
  b.save(plain, '');
  expect(b.read(second)?.text).toBe('from second');
  expect(b.read(plain)).toBeUndefined();
  b.groupAccess('A', 'join-1', false);
  expect(b.read(source)).toBeUndefined();
  expect(JSON.stringify(sessionStorage)).not.toContain('from first');
  b.groupAccess('A', 'join-1', true);
  expect(b.read(source)?.text).toBe('from first');
  b.groupAccess('A', 'join-2', true);
  for (const id of [group, plain, source, second]) expect(b.read(id)).toBeUndefined();
  expect(b.read(['publication', 'B'])?.text).toBe('unrelated');
  b.allow([], groups);
  b.allow([], [...groups, other]);
  expect(b.read(['publication', 'B'])).toBeUndefined();
});

it('does not carry a publication in progress into reload, and late refusal cannot replace new input', () => {
  const a = open();
  a.allow([], groups);
  const source = ['publication', 'A', 'm'] as const;
  a.save(source, 'pending', { enabled: true, tags: 'a' });
  const finish = a.sending(source);
  expect(JSON.stringify(sessionStorage)).not.toContain('pending');
  finish('refused');
  expect(a.read(source)?.recap?.tags).toBe('a');
  const again = a.sending(source);
  a.save(source, 'new draft');
  again('refused');
  expect(a.read(source)?.text).toBe('new draft');
  a.sending(source)('unknown');
  expect(a.read(source)).toBeUndefined();
});

it('does not restore publication bodies for another identity or after removal before the list is loaded', () => {
  const address = ['publication', 'A', 'm'] as const;
  const a = open('one', false);
  a.allow([], groups);
  a.save(address, 'revoked');
  const b = open();
  b.groupAccess('A', undefined, false);
  b.allow([], groups);
  expect(b.read(address)).toBeUndefined();
  b.save(address, 'private');
  expect(b.read(address)?.text).toBe('private');
  const c = open('other');
  c.allow([], groups);
  expect(c.read(address)).toBeUndefined();
  expect(JSON.stringify(sessionStorage)).not.toContain('private');
});
