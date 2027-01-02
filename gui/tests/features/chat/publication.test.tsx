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
  intent: 'request' as const, kind: 'recap' as const, message: '草稿', tags: ['进度'], origin: {}, published: false };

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
  const { dialog, open, post, publish, history, write, store } = setup();
  store.save(['publication', group], '独立');
  history.mockResolvedValue({ entries: [{ ...entry, replyTo: { messageId: 'source', from: 'assistant', excerpt: '选中的消息' } }], nextCursor: null });
  open(quote.id);
  write();
  await act(async () => { const submit = dialog().confirm; await Promise.all([submit(), submit()]); });
  expect(post).toHaveBeenCalledTimes(1);
  expect(post.mock.calls[0][0]).toEqual({ kind: 'recap', conversationId: group, message: '草稿', tags: ['进度'], replyTo: quote.id });
  expect(publish).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    conversationId: group, blockId: 'block', published: true,
    expectedMessage: '草稿', expectedTags: ['进度'], expectedEditedAtMs: null, expectedPublishedVersionMs: null, expectedOperationKey: key,
    publicationOperationKey: expect.any(String),
  }));
  expect(dialog()).toBeUndefined();
  expect(store.read(['publication', group])?.text).toBe('独立');
  expect(store.read(['publication', group, quote.id])).toBeUndefined();
});

it('checks a lost publish reply in history, never guesses from a matching body alone', async () => {
  const { dialog, open, post, publish, history, write, confirm } = setup();
  publish.mockResolvedValueOnce({ status: 'unknown' });
  history.mockResolvedValue({ entries: [entry], nextCursor: null });
  open(); write(); await confirm();
  expect(history).toHaveBeenCalled();
  expect(dialog().text).toBe('草稿');
  expect(dialog().notice).toBe('发布结果还不确定，请核对群聊记录。再次确认会先检查原记录。');
  publish.mockResolvedValueOnce({ status: 'unknown' });
  history.mockResolvedValueOnce({ entries: [{ ...entry, messageId: 'different' }], nextCursor: null });
  await confirm();
  expect(dialog()).toBeDefined();
  expect(post).toHaveBeenCalledTimes(1);
  expect(publish).toHaveBeenCalledTimes(2);
});

it('keeps the draft when another operation publishes before this operation publishes', async () => {
  const { dialog, open, post, publish, history, write, confirm } = setup();
  history.mockResolvedValueOnce({ entries: [{ ...entry, published: true }], nextCursor: null });
  open(); write(); await confirm();
  expect(post).toHaveBeenCalledTimes(1);
  expect(publish).not.toHaveBeenCalled();
  expect(dialog()).toBeDefined();
  expect(dialog().notice).toContain('结果还不确定');
});

it('keeps the draft when an unknown publish is followed by another operation publishing the same block', async () => {
  const { dialog, open, publish, history, write, confirm } = setup();
  publish.mockResolvedValueOnce({ status: 'unknown' });
  open(); write(); await confirm();
  expect(dialog().text).toBe('草稿');
  history.mockResolvedValue({ entries: [{ ...entry, published: true }], nextCursor: null });
  await confirm();
  expect(dialog()).toBeDefined();
  expect(publish).toHaveBeenCalledTimes(2);
});

it('uses the durable publication operation receipt before retrying an uncertain publish', async () => {
  const { dialog, open, publish, history, write, confirm } = setup();
  publish.mockResolvedValueOnce({ status: 'unknown' });
  open(); write(); await confirm();
  const operationKey = publish.mock.calls[0]?.[0].publicationOperationKey;
  expect(operationKey).toEqual(expect.any(String));

  history.mockResolvedValue({ entries: [{ ...entry, published: true }], nextCursor: null });
  publish.mockResolvedValueOnce({ status: 'accepted', value: { ...published.value, operationConfirmed: true } });
  await confirm();

  expect(publish).toHaveBeenNthCalledWith(2, expect.objectContaining({
    publicationOperationKey: operationKey,
    confirmOnly: true,
  }));
  expect(dialog()).toBeUndefined();
});

it('allocates a new publication operation after a confirmed publish is later unpublished', async () => {
  const { dialog, open, publish, write, confirm } = setup();
  publish
    .mockResolvedValueOnce({ status: 'unknown' })
    .mockResolvedValueOnce({
      status: 'accepted',
      value: { ...published.value, operationConfirmed: true, published: false, publishedVersionMs: 7 },
    })
    .mockResolvedValueOnce({
      status: 'accepted',
      value: { ...published.value, operationConfirmed: false, published: true, publishedVersionMs: 8 },
    });
  open(); write(); await confirm();
  const originalKey = publish.mock.calls[0]?.[0].publicationOperationKey;
  await confirm();
  expect(publish).toHaveBeenCalledTimes(3);
  expect(publish.mock.calls[1]?.[0]).toMatchObject({
    publicationOperationKey: originalKey, confirmOnly: true,
  });
  expect(publish.mock.calls[2]?.[0]).toMatchObject({
    blockId: 'block', published: true, expectedPublishedVersionMs: 7,
  });
  expect(publish.mock.calls[2]?.[0].publicationOperationKey).not.toBe(originalKey);
  expect(dialog()).toBeUndefined();
});

it('keeps the confirmation edit version fixed across a later history reread', async () => {
  const { dialog, open, publish, history, write, confirm } = setup();
  history
    .mockResolvedValueOnce({ entries: [{ ...entry, editedAtMs: 10 }], nextCursor: null })
    .mockResolvedValueOnce({ entries: [{ ...entry, editedAtMs: 20 }], nextCursor: null });
  publish
    .mockResolvedValueOnce({ status: 'unknown' })
    .mockResolvedValueOnce({ status: 'accepted', value: { ...published.value, operationConfirmed: true } });
  open(); write(); await confirm();
  await confirm();
  expect(publish).toHaveBeenNthCalledWith(2, expect.objectContaining({
    publicationOperationKey: expect.any(String), confirmOnly: true,
  }));
  expect(dialog()).toBeUndefined();
});

it('restores the original block after a temporary edit instead of reposting the recap', async () => {
  const { dialog, open, post, publish, history, write, confirm } = setup();
  publish.mockResolvedValueOnce({ status: 'unknown' });
  open(); write(); await confirm();
  expect(post).toHaveBeenCalledTimes(1);

  act(() => dialog().change('新的正文', '进度'));
  act(() => dialog().change('草稿', '进度'));
  publish.mockResolvedValueOnce({ ...published, value: { ...published.value, operationConfirmed: true } });
  await confirm();

  expect(post).toHaveBeenCalledTimes(1);
  expect(publish).toHaveBeenCalledTimes(2);
  expect(publish.mock.calls[1]?.[0]).toMatchObject({
    blockId: 'block', published: true, confirmOnly: true,
    publicationOperationKey: expect.any(String),
  });
  expect(history).toHaveBeenCalled();
});

it('reuses the original publication receipt after canceling and reopening an edited draft', async () => {
  const { dialog, open, post, publish, history, write, confirm } = setup();
  publish.mockResolvedValueOnce({ status: 'unknown' });
  open(); write(); await confirm();
  const operationKey = publish.mock.calls[0]?.[0].publicationOperationKey;
  expect(operationKey).toEqual(expect.any(String));

  act(() => dialog().change('临时正文', '进度'));
  act(() => dialog().cancel());
  open();
  act(() => dialog().change('草稿', '进度'));
  history.mockResolvedValue({ entries: [{ ...entry, published: true }], nextCursor: null });
  publish.mockResolvedValueOnce({ status: 'accepted', value: { ...published.value, operationConfirmed: true } });
  await confirm();

  expect(post).toHaveBeenCalledTimes(1);
  expect(publish).toHaveBeenNthCalledWith(2, expect.objectContaining({
    publicationOperationKey: operationKey,
    confirmOnly: true,
  }));
  expect(dialog()).toBeUndefined();
});

it('blocks an unknown post without a key until the user changes its content', async () => {
  const { dialog, open, post, history, write, confirm } = setup();
  post.mockResolvedValueOnce({
    status: 'unknown',
    operationKey: '',
    reason: 'dispatch-unknown',
    notice: 'unknown',
  });
  history.mockResolvedValue({ entries: [], nextCursor: null });
  open(); write(); await confirm();
  await confirm();
  expect(post).toHaveBeenCalledTimes(1);
  act(() => dialog().change('草稿 ', '进度'));
  await confirm();
  expect(post).toHaveBeenCalledTimes(1);
  act(() => dialog().change('新草稿', '进度'));
  post.mockResolvedValueOnce(accepted);
  history.mockResolvedValue({ entries: [entry], nextCursor: null });
  await confirm();
  expect(post).toHaveBeenCalledTimes(2);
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
  history.mockResolvedValue({ entries: [entry], nextCursor: null });
  await confirm();
  expect(post).toHaveBeenCalledTimes(2);
  expect(post.mock.calls[1][1]?.retryKey).toBe(key);
  expect(publish).toHaveBeenCalledTimes(1);
});

it('keeps the original key when a manual retry is not dispatched', async () => {
  const { dialog, open, post, publish, history, write, confirm } = setup();
  post.mockResolvedValueOnce({ status: 'unknown', operationKey: key, reason: 'dispatch-unknown', notice: '' });
  history.mockResolvedValue({ entries: [], nextCursor: null });
  open(); write(); await confirm();

  post.mockResolvedValueOnce({ status: 'not-started', reason: 'capability-unavailable', notice: '发送未开始：HTTP_415。' });
  history.mockResolvedValue({ entries: [entry], nextCursor: null });
  await confirm();

  expect(post).toHaveBeenCalledTimes(2);
  expect(post.mock.calls[1][1]?.retryKey).toBe(key);
  expect(dialog().text).toBe('草稿');

  post.mockResolvedValueOnce(accepted);
  await confirm();
  expect(post).toHaveBeenCalledTimes(3);
  expect(post.mock.calls[2][1]?.retryKey).toBe(key);
  expect(publish).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
    conversationId: group, blockId: 'block', published: true,
    expectedMessage: '草稿', expectedTags: ['进度'], expectedEditedAtMs: null, expectedPublishedVersionMs: null, expectedOperationKey: key,
    publicationOperationKey: expect.any(String),
  }));
  expect(dialog()).toBeUndefined();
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
