import { act, renderHook } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { TabDrafts } from '../../../src/features/chat-channels';
import { usePublication, type PublicationInput } from '../../../src/features/chat/impl/publication/use-publication';

const group = 'group';
const person = 'user:me';
const quote = { id: 'source', targetId: group, author: 'assistant' as const, text: '选中的消息' };
const key = 'K'.repeat(43);
const accepted = { status: 'accepted' as const, operationKey: key, conversationId: group, messageId: 'block',
  duplicate: false, notice: '' };
const published = { status: 'accepted' as const, value: { conversationId: group, blockId: 'block',
  published: true, publishedAtMs: 3, publishedBy: { kind: 'user' as const, id: person, displayName: '本人' } } };
const entry = { conversationId: group, createdAtMs: 2, from: person, to: group, messageId: 'block',
  intent: 'request' as const, kind: 'recap' as const, message: '草稿', tags: ['进度'], origin: {}, published: true };

function setup() {
  const store = new TabDrafts(sessionStorage, person, false);
  store.allow([], [{ conversationId: group }, { conversationId: 'other' }]);
  store.groupAccess(group, 'first', true);
  const post = vi.fn<NonNullable<PublicationInput['post']>['post']>().mockResolvedValue(accepted);
  const publish = vi.fn<NonNullable<PublicationInput['publish']>>().mockResolvedValue(published);
  const history = vi.fn<NonNullable<PublicationInput['read']>['history']>().mockResolvedValue({ entries: [entry], nextCursor: null });
  const refresh = vi.fn();
  const input: PublicationInput = {
    group, title: '协作群', author: person, name: '本人', allowed: true,
    scope: {}, store, messages: [quote], post: { post }, read: { history }, publish, refresh,
  };
  const hook = renderHook((options: PublicationInput) => usePublication(options), { initialProps: input });
  const dialog = () => hook.result.current.publication!;
  const open = (source?: string) => act(() => hook.result.current.onOpenPublication!(source));
  const write = () => act(() => dialog().change('草稿', '进度'));
  const confirm = () => act(async () => { await dialog().confirm(); });
  return { input, hook, dialog, open, write, confirm, post, publish, history, store, refresh };
}

it('keeps each publication entry separate from ordinary chat and never submits on cancel', () => {
  const { input, hook, dialog, open, write, store, post } = setup();
  store.save(['group', group], '聊天');
  open(quote.id);
  expect(dialog().source).toBe(quote.text);
  write();
  act(() => dialog().cancel());
  open();
  expect(dialog().text).toBe('');
  expect(dialog().source).toBeUndefined();
  act(() => dialog().cancel());
  open(quote.id);
  expect(dialog()).toMatchObject({ text: '草稿', tags: '进度' });
  hook.rerender({ ...input, messages: [] });
  expect(dialog()).toBeUndefined();
  open(quote.id);
  expect(dialog()).toBeUndefined();
  expect(store.read(['group', group])?.text).toBe('聊天');
  expect(post).not.toHaveBeenCalled();
});

it('confirms once, clears only that entry, and binds the source in the posted recap', async () => {
  const { dialog, open, post, publish, write, store } = setup();
  store.save(['publication', group], '独立');
  open(quote.id);
  write();
  await act(async () => { const submit = dialog().confirm; await Promise.all([submit(), submit()]); });
  expect(post).toHaveBeenCalledTimes(1);
  expect(post.mock.calls[0][0]).toEqual({ kind: 'recap', conversationId: group, message: '草稿', tags: ['进度'], replyTo: quote.id });
  expect(publish).toHaveBeenCalledExactlyOnceWith({ conversationId: group, blockId: 'block', published: true });
  expect(dialog()).toBeUndefined();
  expect(store.read(['publication', group])?.text).toBe('独立');
  expect(store.read(['publication', group, quote.id])).toBeUndefined();
});

it('checks a lost publish reply in history, never guesses from a matching body alone', async () => {
  const { dialog, open, post, publish, history, write, confirm } = setup();
  publish.mockResolvedValueOnce({ status: 'unknown' });
  history.mockResolvedValueOnce({ entries: [{ ...entry, messageId: 'different' }], nextCursor: null });
  open(); write(); await confirm();
  expect(history).toHaveBeenCalled();
  expect(dialog().text).toBe('草稿');
  await confirm();
  expect(dialog()).toBeUndefined();
  expect(post).toHaveBeenCalledTimes(1);
  expect(publish).toHaveBeenCalledTimes(1);
});

it('retries a lost post only by hand, with the same key after checking the original history', async () => {
  const { dialog, open, post, publish, history, write, confirm } = setup();
  post.mockResolvedValueOnce({ status: 'unknown', operationKey: key, reason: 'dispatch-unknown', notice: '' });
  history.mockResolvedValue({ entries: [], nextCursor: null });
  open(); write(); await confirm();
  expect(post).toHaveBeenCalledTimes(1);
  expect(publish).not.toHaveBeenCalled();
  expect(history).toHaveBeenCalled();
  expect(dialog().text).toBe('草稿');
  expect(JSON.stringify(sessionStorage)).not.toContain(key);
  expect(JSON.stringify(sessionStorage)).not.toContain('草稿');
  await confirm();
  expect(post).toHaveBeenCalledTimes(2);
  expect(post.mock.calls[1][1]?.retryKey).toBe(key);
  expect(publish).toHaveBeenCalledTimes(1);
});

it('does not publish a late chat reply after a switch or clear another draft', async () => {
  const { input, hook, dialog, open, post, publish, write } = setup();
  let finish!: (result: typeof accepted) => void;
  post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
  open(); write();
  let completion!: Promise<void>;
  act(() => { completion = dialog().confirm(); });
  hook.rerender({ ...input, group: 'other' });
  expect(dialog()).toBeUndefined();
  open(); write();
  await act(async () => { finish(accepted); await completion; });
  expect(dialog().text).toBe('草稿');
  expect(publish).not.toHaveBeenCalled();
});

it.each(['refused', 'not-started'] as const)('reconciles a %s host disconnect with the published recap', async status => {
  const { dialog, open, post, publish, history, write, confirm } = setup();
  publish.mockResolvedValueOnce({ status, code: 'DAEMON_DISCONNECTED' });
  open(); write(); await confirm();
  expect(history).toHaveBeenCalledExactlyOnceWith(group, undefined, 'tail');
  expect(dialog()).toBeUndefined();
  expect(post).toHaveBeenCalledTimes(1);
  expect(publish).toHaveBeenCalledTimes(1);
});

it.each([
  { conversationId: 'other' }, { from: 'another' }, { blockId: 'different' }, { message: '不同正文' },
  { tags: ['其他'] }, { published: false },
])('does not acknowledge mismatched or unpublished history %o on disconnect', async change => {
  const { dialog, open, post, publish, history, write, confirm } = setup();
  publish.mockResolvedValueOnce({ status: 'refused', code: 'DAEMON_DISCONNECTED' });
  history.mockResolvedValueOnce({ entries: [{ ...entry, ...change }], nextCursor: null });
  open(); write(); await confirm();
  expect(dialog()).toMatchObject({ text: '草稿', tags: '进度', locked: true });
  expect(dialog().notice).toContain('不确定');
  await confirm();
  expect(dialog()).toBeUndefined();
  expect(post).toHaveBeenCalledTimes(1);
  expect(publish).toHaveBeenCalledTimes(1);
});

it('does not clear a pending operation key after an unsuccessful retry', async () => {
  const { dialog, open, post, publish, history, write, confirm } = setup();
  post.mockResolvedValueOnce({ status: 'unknown', operationKey: key, reason: 'dispatch-unknown', notice: '' })
    .mockResolvedValueOnce({ status: 'not-started', reason: 'capability-unavailable', notice: '' });
  history.mockResolvedValue({ entries: [], nextCursor: null });
  open(); write(); await confirm(); await confirm();
  expect(dialog().locked).toBe(true);
  expect(JSON.stringify(sessionStorage)).not.toContain(key);
  await confirm();
  expect(post.mock.calls.map(call => call[1]?.retryKey)).toEqual([undefined, key, key]);
  expect(publish).toHaveBeenCalledTimes(1);
});

it('keeps a pending confirmation paired to its reply target', async () => {
  const { dialog, open, post, publish, history, write, confirm } = setup();
  publish.mockResolvedValueOnce({ status: 'unknown' });
  open(quote.id); write(); await confirm();
  expect(dialog().source).toBe(quote.text);
  expect(dialog().notice).toContain('不确定');
  expect(history).toHaveBeenCalledTimes(1);
  expect(post).toHaveBeenCalledTimes(1);
  expect(publish).toHaveBeenCalledTimes(1);
});
