import { act, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { FeedBlockView } from '../../../../../src/features/feed/impl/blocks/view/FeedBlockView';
import { DIRECT_BLOCK, DIRECT_KEY, DIRECT_REF, holdBack, renderFeed } from './feed-blocks-harness';

it('recovers published blocks on the bound account and leaves old daemons on local reads', async () => {
  const owner = await renderFeed({}, { draftOwner: 'first' });
  await owner.settled();
  expect(owner.calls.some((c) => c.method === 'feed.blocks.recover')).toBe(true);
  expect(owner.current().model.cards.map(c => c.blockKey)).toContain(DIRECT_KEY);
  const old = await renderFeed({ without: ['feed.blocks.recover'] }, { draftOwner: 'first' });
  await old.settled();
  expect(old.calls.some(c => c.method === 'feed.blocks.recover')).toBe(false);
  expect(old.calls.some(c => c.method === 'feed.blocks.list')).toBe(true);
});

it('never shows a confirmed empty list mid-read and never writes to a remote-only block', async () => {
  const view = await renderFeed({ wrap: base => ({
    ...base, recover: async (params) => {
      if (!params.ticket) return { status: 'ok', value: { items: [], total: null, nextCursor: null, state: 'syncing', ticket: 'pending' } };
      const page = await base.list({ list: 'all' });
      if (page.status !== 'ok') return page;
      return { status: 'ok', value: { ...page.value, items: page.value.items.map(item => ({ ...item,
        remoteOnly: true, canReply: false, canUnpublish: false })), state: 'complete', ticket: 'pending' } };
    },
  }) }, { draftOwner: 'first' });
  await waitFor(() => expect(view.current().model.recovery).toBe('syncing'));
  const shown = render(<FeedBlockView {...view.current()} />);
  expect(screen.getByText('正在同步动态…')).toBeTruthy();
  expect(screen.queryByText('暂无动态')).toBeNull();
  await waitFor(() => expect(view.current().model.cards).toHaveLength(2), { timeout: 2500 });
  shown.rerender(<FeedBlockView {...view.current()} />);
  expect(screen.getAllByText('请在原设备上操作')).toHaveLength(2);
  expect(screen.queryByText('查看对话')).toBeNull();
  act(() => {
    view.current().actions.onOpenSource?.(DIRECT_KEY);
    view.current().actions.onToggleLike?.(DIRECT_KEY);
    view.current().actions.onToggleSave?.(DIRECT_KEY);
    view.current().actions.onToggleReplies?.(DIRECT_KEY);
  });
  expect(view.effects.navigate).not.toHaveBeenCalled();
  expect(view.calls.some(c => /like.set|save.set|replies.list/.test(c.method))).toBe(false);
});

it('drops a late response after account change and separates incomplete reads from empty', async () => {
  const gate = holdBack();
  const recover = vi.fn()
    .mockImplementationOnce(async () => {
      await gate.gate;
      return { status: 'ok', value: { state: 'complete', ticket: 'first', items: [], total: 0, nextCursor: null } };
    })
    .mockResolvedValue({ status: 'ok', value: { state: 'partial', ticket: 'second', items: [], total: null, nextCursor: null } });
  const view = await renderFeed({ wrap: base => ({ ...base, recover }) }, { draftOwner: 'first' });
  await waitFor(() => expect(recover).toHaveBeenCalledOnce());
  view.rerender({ draftOwner: 'second' });
  await view.settled();
  await gate.open();
  render(<FeedBlockView {...view.current()} />);
  expect(screen.getByText('部分动态尚未同步')).toBeTruthy();
  expect(screen.queryByText('暂无动态')).toBeNull();
  expect(screen.getByRole('button', { name: '重试' })).toBeTruthy();
});

it('resolves a paired-only share by its original reference after the read completes', async () => {
  const view = await renderFeed({
    wrap: base => ({
      ...base,
      resolveRef: async () => ({ status: 'error', code: 'BLOCK_NOT_FOUND' }),
    }),
  }, { draftOwner: 'first', route: { shareLink: DIRECT_REF } });
  await waitFor(() => expect(view.effects.navigate).toHaveBeenCalledWith({
    page: 'feed', block: DIRECT_BLOCK,
  }));
  expect(view.effects.toast).not.toHaveBeenCalled();
});

it('keeps the saved list local and does not wait for remote data', async () => {
  const view = await renderFeed({}, { draftOwner: 'first', route: { filter: { kind: 'saved' } } });
  await view.settled();
  expect(view.calls.some(c => c.method === 'feed.blocks.recover')).toBe(false);
  expect(view.calls.some(c => c.method === 'feed.blocks.list')).toBe(true);
});
