import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { FeedBlockView } from '../../../../../src/features/feed/impl/blocks/view/FeedBlockView';
import { GROUP_ID, RELEASE_BLOCK, RELEASE_KEY, RELEASE_REF, holdBack, renderFeed } from './feed-blocks-harness';

const selection = { scenario: 'success' as const, cases: { 'feed.blocks.list': 'guest-group' } };

it('keeps group reading, sharing and personal actions while denying publisher actions', async () => {
  const view = await renderFeed({ selection, withReply: true });
  await view.settled();
  const shown = render(<FeedBlockView {...view.current()} />);
  expect(screen.getByText('同群只读')).toBeVisible();
  expect(screen.queryByText('请在原设备上操作')).toBeNull();
  expect(screen.queryByText('喜欢')).toBeNull();
  expect(screen.queryByText('下架')).toBeNull();
  fireEvent.click(screen.getByText('查看对话'));
  expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'chat', conversationId: GROUP_ID, focusMessageId: RELEASE_BLOCK.blockId });
  fireEvent.click(screen.getByText('分享'));
  expect(view.current().model.shareDialog?.link).toBe(RELEASE_REF);
  fireEvent.click(screen.getByText('收藏'));
  fireEvent.click(screen.getByRole('button', { name: /^评论/ }));
  await waitFor(() => expect(view.current().model.cards[0].replies?.status).toBe('ready'));
  shown.rerender(<FeedBlockView {...view.current()} />);
  expect(screen.queryByText('只有来源群成员可以续写。')).toBeNull();
  expect(screen.queryByText('回复')).toBeNull();
  expect(screen.queryByLabelText('续写这段对话')).toBeNull();
  const reply = view.current().model.cards[0].replies!.items[0];
  fireEvent.click(screen.getAllByRole('button', { name: /查看原消息/ })[0]);
  expect(view.effects.navigate).toHaveBeenLastCalledWith({ page: 'chat', conversationId: GROUP_ID, focusMessageId: reply.messageId });
  act(() => {
    view.current().actions.onToggleLike?.(RELEASE_KEY);
    view.current().actions.onUnpublish?.(RELEASE_KEY);
    view.current().actions.onSubmitReply?.(RELEASE_KEY);
  });
  expect(view.calls.filter(c => c.method === 'feed.blocks.save.set')).toHaveLength(1);
  expect(view.calls.some(c => /like.set|blocks.publish|conversations.post/.test(c.method))).toBe(false);
});

it('distinguishes pending group confirmation from a complete filtered list', async () => {
  const view = await renderFeed({ selection: { scenario: 'success' as const, cases: { 'feed.blocks.list': 'pending-group' } } });
  await view.settled();
  render(<FeedBlockView {...view.current()} />);
  expect(screen.getByText('部分动态尚未同步')).toBeVisible();
  expect(screen.getByRole('button', { name: '重试' })).toBeVisible();
  expect(view.current().model.cards).toHaveLength(1);
});

it('withdraws the card, open share and replies on a group change and discards the old request', async () => {
  const gate = holdBack();
  let changed = () => {};
  const stop = vi.fn();
  const watchGroupList = (notify: () => void) => { changed = notify; return stop; };
  const view = await renderFeed({ selection, wrap: base => ({
    ...base,
    replies: async request => { await gate.gate; return base.replies(request); },
  }) }, { watchGroupList });
  await view.settled();
  act(() => {
    view.current().actions.onToggleReplies?.(RELEASE_KEY);
    view.current().actions.onShare?.(RELEASE_KEY);
  });
  expect(view.current().model.shareDialog?.link).toBe(RELEASE_REF);
  act(() => changed());
  expect(view.current().model.shareDialog).toBeNull();
  await view.settled();
  await gate.open();
  expect(view.calls.filter(c => c.method === 'feed.blocks.list')).toHaveLength(2);
  expect(view.current().model.cards[0].replies).toBeNull();
  view.hook.unmount();
  expect(stop).toHaveBeenCalledOnce();
});

it('discards a late clipboard failure after changing accounts even with the same card id', async () => {
  const gate = holdBack();
  const clipboard = { writeText: async () => { await gate.gate; throw new Error('denied'); } };
  const view = await renderFeed({ selection, without: ['feed.blocks.recover'] }, { clipboard, draftOwner: 'A' });
  await view.settled();
  act(() => view.current().actions.onShare?.(RELEASE_KEY));
  view.rerender({ draftOwner: 'B' });
  await view.settled();
  await gate.open();
  expect(view.current().model.shareDialog).toBeNull();
});

it('forgets an expired publication, its share and pending replies before the same id returns', async () => {
  const first = holdBack();
  const second = holdBack();
  let loads = 0;
  let visible = true;
  vi.useFakeTimers();
  try {
    const view = await renderFeed({ selection, wrap: base => ({
      ...base,
      recover: async () => {
        const page = await base.list({ list: 'all' });
        if (page.status !== 'ok') return page;
        return { status: 'ok', value: { ...page.value, state: 'complete', ticket: 'live',
          items: visible ? page.value.items : [] } };
      },
      replies: async request => {
        await (++loads === 1 ? first : second).gate;
        return base.replies(request);
      },
    }) }, { draftOwner: 'member' });
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    act(() => {
      view.current().actions.onToggleReplies?.(RELEASE_KEY);
      view.current().actions.onShare?.(RELEASE_KEY);
    });
    expect(view.current().model.shareDialog?.link).toBe(RELEASE_REF);
    visible = false;
    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(view.current().model.cards).toHaveLength(0);
    visible = true;
    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(view.current().model.shareDialog).toBeNull();
    expect(view.current().model.cards[0].replies).toBeNull();
    act(() => view.current().actions.onToggleReplies?.(RELEASE_KEY));
    vi.useRealTimers();
    await first.open();
    expect(view.current().model.cards[0].replies?.status).toBe('loading');
    await second.open();
    expect(view.current().model.cards[0].replies?.status).toBe('ready');
    view.hook.unmount();
  } finally {
    vi.useRealTimers();
  }
});

it('preserves paired results while asking for a new ticket and follows that ticket until completion', async () => {
  vi.useFakeTimers();
  try {
    const tickets: (string | undefined)[] = [];
    const view = await renderFeed({ wrap: base => ({
      ...base,
      recover: async params => {
        tickets.push(params.ticket);
        const page = await base.list({ list: 'all' });
        if (page.status !== 'ok') return page;
        const syncing = tickets.length === 2;
        const items = syncing ? [] : page.value.items.map(item => ({ ...item, remoteOnly: true }));
        return { status: 'ok', value: { items, ticket: tickets.length === 1 ? 'first' : 'second',
          state: syncing ? 'syncing' : 'partial', total: null, nextCursor: null } };
      },
    }) }, { draftOwner: 'member' });
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(view.current().model.cards).toHaveLength(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(5000); });
    expect(view.current().model.cards).toHaveLength(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(450); });
    expect(tickets).toEqual([undefined, undefined, 'second']);
    expect(view.current().model.cards).toHaveLength(2);
    view.hook.unmount();
  } finally {
    vi.useRealTimers();
  }
});

it('rechecks a complete empty list when push and device recovery are unavailable', async () => {
  vi.useFakeTimers();
  try {
    let count = 0;
    const view = await renderFeed({ selection, wrap: base => ({
      ...base,
      list: async params => ++count === 1
        ? { status: 'ok', value: { items: [], total: 0, nextCursor: null } } : base.list(params),
    }) });
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(view.current().model.status).toBe('empty');
    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(view.current().model.cards[0]?.blockKey).toBe(RELEASE_KEY);
    act(() => view.current().actions.onShare?.(RELEASE_KEY));
    await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
    expect(view.current().model.shareDialog?.link).toBe(RELEASE_REF);
    view.hook.unmount();
  } finally {
    vi.useRealTimers();
  }
});

function windowOf<T>(rows: readonly T[], params: { cursor?: string; limit?: number }) {
  const start = Number(params.cursor ?? 0);
  const end = start + (params.limit ?? 20);
  return { items: rows.slice(start, end), nextCursor: end < rows.length ? String(end) : null, total: rows.length };
}

for (const via of ['list', 'recover']) {
  it(`rechecks a routed post outside the first page without losing its share via ${via}`, async () => {
    vi.useFakeTimers();
    try {
      let visible = true;
      let ticket = 0;
      const tickets: (string | undefined)[] = [];
      const view = await renderFeed({ selection, wrap: base => {
        const rows = async () => {
          const page = await base.list({ list: 'all' });
          if (page.status !== 'ok') throw new Error('group fixture');
          const target = page.value.items[0];
          const earlier = Array.from({ length: 21 }, (_, i) => ({ ...target, blockId: `other-${i}` }));
          return visible ? [...earlier, target] : earlier;
        };
        return {
          ...base,
          list: async params => ({ status: 'ok', value: windowOf(await rows(), params) }),
          get: async () => {
            const item = (await rows()).find(row => row.blockId === RELEASE_BLOCK.blockId);
            return item ? { status: 'ok', value: { item } } : { status: 'error', code: 'CONVERSATION_NOT_MEMBER' };
          },
          recover: async params => {
            const all = await rows();
            if (params.blockId) tickets.push(params.ticket);
            else ticket += 1;
            const result = windowOf(params.blockId ? all.filter(row => row.blockId === params.blockId) : all, params);
            return { status: 'ok', value: { ...result, ticket: String(ticket), state: 'complete' } };
          },
        };
      } }, { route: { block: RELEASE_BLOCK }, draftOwner: via === 'recover' ? 'reader' : undefined });
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      act(() => view.current().actions.onShare?.(RELEASE_KEY));
      expect(view.current().model.shareDialog?.link).toBe(RELEASE_REF);
      await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
      const ids = () => view.current().model.cards.map(card => card.blockKey);
      expect(ids().filter(key => key === RELEASE_KEY)).toHaveLength(1);
      expect(view.current().model.shareDialog?.link).toBe(RELEASE_REF);
      expect(view.current().model.cards.find(card => card.blockKey === RELEASE_KEY)?.targeted).toBe(false);
      visible = false;
      await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
      expect(ids()).not.toContain(RELEASE_KEY);
      expect(view.current().model.shareDialog).toBeNull();
      if (via === 'recover') expect(tickets).toEqual(['1', '2', '3']);
      view.hook.unmount();
    } finally {
      vi.useRealTimers();
    }
  });
}

for (const via of ['list', 'recover', 'related']) {
  it(`revalidates all six loaded pages including the last 20 rows via ${via}`, async () => {
    vi.useFakeTimers();
    try {
      let count = 123;
      let ticket = 0;
      const view = await renderFeed({ selection, wrap: base => {
        const rows = async () => {
          const page = await base.list({ list: 'all' });
          if (page.status !== 'ok') throw new Error('group fixture');
          return Array.from({ length: count }, (_, i) => ({ ...page.value.items[0], blockId: `item-${i}` }));
        };
        return {
          ...base,
          list: async params => ({ status: 'ok', value: windowOf(await rows(), params) }),
          related: async params => {
            const page = await base.related({});
            if (page.status !== 'ok') return page;
            const events = Array.from({ length: count }, (_, i) => ({ ...page.value.items[0], eventId: `event-${i}` }));
            return { status: 'ok', value: windowOf(events, params) };
          },
          recover: async params => {
            if (!params.cursor) ticket++;
            else if (params.ticket !== String(ticket)) return { status: 'error', code: 'INVALID_ARGUMENT' };
            const result = windowOf(await rows(), params);
            return { status: 'ok', value: { ...result, ticket: String(ticket), state: 'complete' } };
          },
        };
      } }, { route: via === 'related' ? { filter: { kind: 'related' } } : {}, draftOwner: via === 'recover' ? 'reader' : undefined });
      const ids = () => via === 'related' ? view.current().model.related.map(row => row.eventId)
        : view.current().model.cards.map(card => card.blockKey);
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      for (let i = 0; i < 5; i++) {
        await act(async () => { view.current().actions.onLoadMore?.(); await vi.advanceTimersByTimeAsync(1); });
      }
      const loaded = ids();
      expect(loaded).toHaveLength(120);
      await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
      expect(ids()).toEqual(loaded);
      expect(view.current().model.hasMore).toBe(true);
      count = 106;
      await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
      expect(ids()).toEqual(loaded.slice(0, 106));
      expect(view.current().model.hasMore).toBe(false);
      view.hook.unmount();
    } finally {
      vi.useRealTimers();
    }
  });
}

it('uses a live group subscription once when Strict Mode remounts the feed', async () => {
  let notify = () => {};
  const watchGroupList = (listener: () => void) => {
    notify = listener;
    listener();
    return () => {};
  };
  const view = await renderFeed({ reactStrictMode: true }, { draftOwner: 'reader', watchGroupList });
  await view.settled();
  const starts = () => view.calls.filter(c => c.method === 'feed.blocks.recover' && !(c.params as { ticket?: string }).ticket);
  expect(starts()).toHaveLength(1);
  act(() => notify());
  await view.settled();
  expect(starts()).toHaveLength(2);
  view.hook.unmount();
});

for (const scenario of ['syncing', 'invalidated']) {
  it(`refreshes six pages after a ${scenario} recovery cursor without mixing two snapshots`, async () => {
    vi.useFakeTimers();
    try {
      let refresh = false;
      let changed = false;
      const requests: (string | undefined)[][] = [];
      const view = await renderFeed({ selection, wrap: base => ({
        ...base,
        recover: async params => {
          const page = await base.list({ list: 'all' });
          if (page.status !== 'ok') return page;
          if (refresh) requests.push([params.ticket, params.cursor]);
          if (refresh && !changed && params.cursor) {
            changed = true;
            return { status: 'error', code: 'INVALID_ARGUMENT' };
          }
          if (refresh && scenario === 'syncing' && params.ticket === 'next') changed = true;
          const rows = Array.from({ length: 124 }, (_, i) => ({ ...page.value.items[0], blockId: `${changed ? 'new' : 'old'}-${i}` }));
          return { status: 'ok', value: { ...windowOf(rows, params), ticket: refresh ? 'next' : 'initial',
            state: refresh && !changed && scenario === 'syncing' ? 'syncing' : 'complete' } };
        },
      }) }, { draftOwner: 'reader' });
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      for (let i = 0; i < 5; i++) {
        await act(async () => { view.current().actions.onLoadMore?.(); await vi.advanceTimersByTimeAsync(1); });
      }
      expect(view.current().model.cards).toHaveLength(120);
      refresh = true;
      await act(async () => { await vi.advanceTimersByTimeAsync(16000); });
      if (scenario === 'syncing') expect(requests.slice(0, 2)).toEqual([[undefined, undefined], ['next', undefined]]);
      expect(view.current().model.status).toBe('ready');
      expect(view.current().model.cards).toHaveLength(120);
      expect(view.current().model.cards.every(card => card.blockKey.includes('new-'))).toBe(true);
      expect(requests.at(-1)).toEqual(['next', '100']);
      view.hook.unmount();
    } finally {
      vi.useRealTimers();
    }
  });
}

for (const route of ['sixth-page', 'outside-window']) {
  it(`revalidates an open ${route} group post while the paired device is syncing`, async () => {
    vi.useFakeTimers();
    try {
      let syncing = false;
      let removed = false;
      const view = await renderFeed({ selection, wrap: base => {
        const rows = async () => {
          const page = await base.list({ list: 'all' });
          if (page.status !== 'ok') throw new Error('group fixture');
          const post = page.value.items[0];
          const other = Array.from({ length: 110 }, (_, i) => ({ ...post, conversationId: `other-${i}` }));
          return removed ? other : [...other, post];
        };
        return {
          ...base,
          list: async params => ({ status: 'ok', value: windowOf(await rows(), params) }),
          get: async () => removed ? { status: 'error', code: 'CONVERSATION_NOT_MEMBER' }
            : { status: 'ok', value: { item: (await rows())[110] } },
          recover: async params => {
            const all = await rows();
            const items = params.blockId ? all.filter(row => row.conversationId === GROUP_ID) : all;
            return { status: 'ok', value: { ...windowOf(items, params), ticket: syncing ? 'second' : 'first',
              state: syncing ? 'syncing' : 'complete' } };
          },
        };
      } }, { draftOwner: 'reader', route: route === 'outside-window' ? { block: RELEASE_BLOCK } : {} });
      await act(async () => { await vi.advanceTimersByTimeAsync(1); });
      if (route === 'sixth-page') {
        for (let i = 0; i < 5; i++) {
          await act(async () => { view.current().actions.onLoadMore?.(); await vi.advanceTimersByTimeAsync(1); });
        }
      }
      act(() => {
        view.current().actions.onShare?.(RELEASE_KEY);
        view.current().actions.onToggleReplies?.(RELEASE_KEY);
      });
      expect(view.current().model.shareDialog?.link).toBe(RELEASE_REF);
      syncing = true;
      await act(async () => { await vi.advanceTimersByTimeAsync(15000); });
      expect(view.current().model.recovery).toBe('syncing');
      expect(view.current().model.shareDialog?.link).toBe(RELEASE_REF);
      expect(view.current().model.cards.find(row => row.blockKey === RELEASE_KEY)?.replies?.status).toBe('ready');
      removed = true;
      await act(async () => { await vi.advanceTimersByTimeAsync(450); });
      expect(view.current().model.cards.some(row => row.blockKey === RELEASE_KEY)).toBe(false);
      expect(view.current().model.shareDialog).toBeNull();
      view.hook.unmount();
    } finally {
      vi.useRealTimers();
    }
  });
}

it.each([
  ['complete', 'CONVERSATION_NOT_MEMBER'], ['unpaired', 'CONVERSATION_NOT_MEMBER'],
  ['complete', 'CONVERSATION_NOT_FOUND'], ['unpaired', 'CONVERSATION_NOT_FOUND'],
  ['complete', 'BLOCK_NOT_FOUND'], ['unpaired', 'BLOCK_NOT_FOUND'],
  ['partial', 'BLOCK_NOT_FOUND'], ['offline', 'CONVERSATION_NOT_FOUND'],
] as const)('clears an open post, pending replies and share on %s link refusal %s', async (state, code) => {
  const resolveRef = vi.fn().mockResolvedValue({ status: 'error', code });
  const replies = holdBack();
  const refresh = holdBack();
  const reads: (string | undefined)[] = [];
  const view = await renderFeed({ selection, wrap: base => ({
    ...base,
    resolveRef,
    replies: async request => { await replies.gate; return base.replies(request); },
    recover: async params => {
      reads.push(params.blockId);
      const page = await base.list({ list: 'all' });
      if (page.status !== 'ok') return page;
      if (params.blockId && state === 'offline') return { status: 'error', code: null };
      if (!params.blockId && reads.length > 1) await refresh.gate;
      const items = reads.length === 1 ? page.value.items : [];
      const recovery = state === 'offline' ? 'complete' : state;
      return { status: 'ok', value: { items, ticket: String(reads.length), state: recovery, total: items.length, nextCursor: null } };
    },
  }) }, { draftOwner: 'reader' });
  await view.settled();
  act(() => {
    view.current().actions.onToggleReplies?.(RELEASE_KEY);
    view.current().actions.onShare?.(RELEASE_KEY);
  });
  expect(view.current().model.shareDialog?.link).toBe(RELEASE_REF);
  expect(view.current().model.cards[0].replies?.status).toBe('loading');
  view.rerender({ route: { shareLink: RELEASE_REF } });
  await waitFor(() => expect(view.effects.navigate).toHaveBeenCalled());
  expect(view.current().model.shareDialog).toBeNull();
  expect(view.current().model.cards).toHaveLength(0);
  await replies.open();
  await refresh.open();
  expect(view.current().model.cards).toHaveLength(0);
  expect(resolveRef).toHaveBeenCalledExactlyOnceWith(RELEASE_REF);
  expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed' });
  if (state !== 'partial' && state !== 'offline') expect(view.effects.toast).toHaveBeenCalledWith('原动态已不存在或你无权查看。');
  const paired = state !== 'unpaired' && code !== 'CONVERSATION_NOT_MEMBER';
  expect(reads).toEqual(paired ? [undefined, RELEASE_BLOCK.blockId, undefined] : [undefined, undefined]);
  view.hook.unmount();
});

for (const initial of ['no-item', 'old-item', 'direct-block']) {
  it(`lands on the post from the replacement ticket after a refresh with ${initial}`, async () => {
    const route = initial === 'direct-block' ? { block: RELEASE_BLOCK } : { shareLink: RELEASE_REF };
    const requests: (string | undefined)[] = [];
    const view = await renderFeed({ wrap: base => ({
      ...base,
      resolveRef: async () => ({ status: 'error', code: 'CONVERSATION_NOT_FOUND' }),
      recover: async params => {
        const result = await base.list({ list: 'all' });
        if (result.status !== 'ok') return result;
        requests.push(params.ticket);
        const fresh = params.ticket === 'replacement';
        const show = fresh || (initial === 'old-item' && !params.blockId);
        const items = show ? result.value.items.filter(row => row.ref === RELEASE_REF)
          .map(row => ({ ...row, remoteOnly: true, message: fresh ? '新正文' : '旧正文' })) : [];
        return { status: 'ok', value: { items, total: items.length, nextCursor: null,
          ticket: params.blockId ? 'replacement' : 'first', state: params.ticket === 'first' ? 'syncing' : 'complete' } };
      },
    }) }, { draftOwner: 'reader', route });
    await waitFor(() => expect(requests).toEqual([undefined, 'first', 'replacement']));
    if (route.shareLink) {
      expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed', block: RELEASE_BLOCK });
      view.rerender({ route: { block: RELEASE_BLOCK } });
    }
    await waitFor(() => expect(view.current().model.cards).toMatchObject([
      { blockKey: RELEASE_KEY, message: '新正文', targeted: true },
    ]));
    expect(requests).toEqual([undefined, 'first', 'replacement']);
    expect(view.effects.toast).not.toHaveBeenCalled();
    view.hook.unmount();
  });
}

it('can still open a verified paired-only group when this device has no local conversation', async () => {
  const resolveRef = vi.fn().mockResolvedValue({ status: 'error', code: 'CONVERSATION_NOT_FOUND' });
  const view = await renderFeed({ wrap: base => ({ ...base, resolveRef, recover: async params => {
    const result = await base.list({ list: 'all' });
    if (result.status !== 'ok') return result;
    const items = result.value.items.filter(row => row.ref === RELEASE_REF).map(row => ({ ...row, remoteOnly: true }));
    return { status: 'ok', value: { ...result.value, items, ticket: params.ticket ?? 'paired', state: 'complete' } };
  } }) }, { draftOwner: 'reader', route: { shareLink: RELEASE_REF } });
  await waitFor(() => expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed', block: RELEASE_BLOCK }));
  expect(resolveRef).toHaveBeenCalledWith(RELEASE_REF);
  expect(view.effects.toast).not.toHaveBeenCalled();
  view.hook.unmount();
});

it('keeps other confirmed posts from the paired device while resolving a missing local group', async () => {
  const gate = holdBack();
  let pending = false;
  const view = await renderFeed({ wrap: base => ({
    ...base,
    resolveRef: async () => ({ status: 'error', code: 'CONVERSATION_NOT_FOUND' }),
    recover: async params => {
      const result = await base.list({ list: 'all' });
      if (result.status !== 'ok') return result;
      const row = result.value.items.find(item => item.ref === RELEASE_REF)!;
      const target = { ...row, remoteOnly: true, message: params.blockId ? '原帖更新' : '原帖' };
      const other = { ...target, ref: `mobe://feed/${GROUP_ID}/other`, blockId: 'other', message: '同群另一帖' };
      if (params.blockId) {
        pending = true;
        await gate.gate;
      }
      const items = params.blockId ? [target] : [other, target];
      return { status: 'ok', value: { items, total: items.length, nextCursor: null, ticket: 'paired', state: 'complete' } };
    },
  }) }, { draftOwner: 'reader' });
  await view.settled();
  view.rerender({ route: { shareLink: RELEASE_REF } });
  await waitFor(() => expect(pending).toBe(true));
  const during = view.current().model.cards.map(row => row.message);
  await gate.open();
  expect(during).toContain('同群另一帖');
  expect(view.effects.navigate).toHaveBeenCalledWith({ page: 'feed', block: RELEASE_BLOCK });
  view.rerender({ route: { block: RELEASE_BLOCK } });
  expect(view.current().model.cards).toMatchObject([
    { message: '同群另一帖', targeted: false }, { message: '原帖更新', targeted: true },
  ]);
  view.hook.unmount();
});

it('coalesces a first group reset queued during subscription and revalidates after a later reset', async () => {
  let notify = () => {};
  const watchGroupList = (listener: () => void) => {
    notify = listener;
    queueMicrotask(listener);
    return () => {};
  };
  const view = await renderFeed({}, { draftOwner: 'reader', watchGroupList });
  await view.settled();
  const starts = () => view.calls.filter(c => c.method === 'feed.blocks.recover' && !(c.params as { ticket?: string }).ticket);
  expect(starts()).toHaveLength(1);
  act(() => notify());
  await view.settled();
  expect(starts()).toHaveLength(2);
  view.hook.unmount();
});

it('opens one recovery ticket when the subscription reset arrives after the route changed', async () => {
  let notify = () => {};
  const watchGroupList = (listener: () => void) => {
    notify = listener;
    return () => {};
  };
  const view = await renderFeed({}, { draftOwner: 'reader', watchGroupList });
  const starts = () => view.calls.filter(call => call.method === 'feed.blocks.recover' && !(call.params as { ticket?: string }).ticket);
  view.rerender({ viewedOrg: 'second' });
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
  act(() => notify());
  await view.settled();
  expect(starts()).toHaveLength(1);
  expect(starts()[0].params).toMatchObject({ org: 'second' });
  act(() => notify());
  await view.settled();
  expect(starts()).toHaveLength(2);
  view.hook.unmount();
});

it('loads without an initial groups frame and cancels a pending first read on unmount', async () => {
  const watchGroupList = () => () => {};
  vi.useFakeTimers();
  try {
    const closed = await renderFeed({}, { draftOwner: 'reader', watchGroupList });
    closed.hook.unmount();
    const active = await renderFeed({}, { draftOwner: 'reader', watchGroupList });
    await act(async () => { await vi.advanceTimersByTimeAsync(800); });
    expect(closed.calls.some(call => call.method === 'feed.blocks.recover')).toBe(false);
    expect(active.calls.filter(call => call.method === 'feed.blocks.recover')).toHaveLength(1);
    expect(active.current().model.status).not.toBe('loading');
    active.hook.unmount();
  } finally {
    vi.useRealTimers();
  }
});

it('ignores a queued frame from an old connection while the new group subscription opens', async () => {
  let previous = () => {};
  const first = (listener: () => void) => {
    previous = listener;
    return () => {};
  };
  let next = () => {};
  const second = (listener: () => void) => {
    next = listener;
    return () => {};
  };
  const view = await renderFeed({}, { draftOwner: 'reader', watchGroupList: first });
  view.rerender({ watchGroupList: second });
  await act(async () => previous());
  expect(view.calls.some(call => call.method === 'feed.blocks.recover')).toBe(false);
  act(() => next());
  await view.settled();
  expect(view.calls.filter(call => call.method === 'feed.blocks.recover')).toHaveLength(1);
  view.hook.unmount();
});
