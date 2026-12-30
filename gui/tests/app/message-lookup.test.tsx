import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { MessageLookup, type LookupMemory } from '../../src/features/chat-search';
import type { HistoryPage, MessageReadApi } from '../../src/features/chat-channels';

function page(text: string, messageId = 'm.1'): HistoryPage {
  return { entries: [{ messageId, message: text, from: 'user:alex', to: 'user:sam', conversationId: 'dc.1',
    kind: 'message', intent: 'request', origin: {}, createdAtMs: 1234 }], nextCursor: null };
}

function setup() {
  const direct = vi.fn(async () => page('私聊命中'));
  const group = vi.fn(async () => page('群聊命中'));
  const read: MessageReadApi = {
    query: async () => [], lookup: async () => ({ status: 'unknown', reason: 'not-found' }),
    history: direct, conversations: async () => ({
      entries: [{ documentId: 'c.1', conversationId: 'dc.1', peer: 'user:sam', lastMessageAtMs: 1 }],
      groups: [{ conversationId: 'g.1', title: '测试群', memberCount: 2, lastMessageAtMs: 1 }],
      nextCursor: null,
    }),
  };
  const open = vi.fn();
  const memory: LookupMemory = {};
  const mount = (groupId?: string, returning = false) => render(<MessageLookup returning={returning} read={read} groups={{ history: group }}
    memory={memory} groupId={groupId} onOpen={open} />);
  return { mount, open, group, direct };
}

function start() {
  fireEvent.click(screen.getByRole('button', { name: '搜索消息' }));
  fireEvent.change(screen.getByRole('searchbox'), { target: { value: '命中' } });
}
function search() {
  fireEvent.click(screen.getByRole('button', { name: '搜索' }));
}

describe('F13.02 消息定位', () => {
  it('#3443 从设置按私聊筛选，重查后用文档编号定位，返回保留条件', async () => {
    const { mount, open, direct, group } = setup();
    const first = mount();
    start();
    fireEvent.click(screen.getByRole('button', { name: '私聊' }));
    search();
    fireEvent.click(await screen.findByRole('button', { name: /私聊命中/ }));
    await waitFor(() => expect(open).toHaveBeenCalledWith('c.1', 'm.1'));
    expect(direct).toHaveBeenCalledTimes(2);
    expect(group).not.toHaveBeenCalled();
    first.unmount();
    mount();
    fireEvent.click(screen.getByRole('button', { name: '搜索消息' }));
    expect(screen.getByRole('searchbox')).toHaveValue('命中');
    expect(screen.getByRole('button', { name: '私聊' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByText(/私聊命中/)).toBeNull();
  });

  it('F13.03 #3442 群详情仅查询本群，失权后清空原文且不跳转', async () => {
    const { mount, open, direct, group } = setup();
    mount('g.1');
    start();
    search();
    const result = await screen.findByRole('button', { name: /群聊命中/ });
    group.mockRejectedValueOnce(new Error('removed'));
    fireEvent.click(result);
    expect(await screen.findByRole('alert')).toHaveTextContent('无法确认');
    expect(screen.queryByText(/群聊命中/)).toBeNull();
    expect(direct).not.toHaveBeenCalled();
    expect(open).not.toHaveBeenCalled();
  });

  it.each([undefined, 'g.1'])('F13.02 #3443 返回搜索恢复条件但不恢复旧正文，来源 %s', async groupId => {
    const { mount, open } = setup();
    const view = mount(groupId);
    start();
    if (!groupId) fireEvent.click(screen.getByRole('button', { name: '群聊' }));
    search();
    fireEvent.click(await screen.findByRole('button', { name: /群聊命中/ }));
    await waitFor(() => expect(open).toHaveBeenCalledWith('g.1', 'm.1'));
    view.unmount();
    const back = mount(groupId, true);
    fireEvent.click(screen.getByRole('button', { name: '返回搜索' }));
    expect(screen.getByRole('searchbox')).toHaveValue('命中');
    if (!groupId) expect(screen.getByRole('button', { name: '群聊' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByText(/群聊命中/)).toBeNull();
    back.unmount();
    setup().mount(groupId);
    expect(screen.queryByRole('button', { name: '返回搜索' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: '搜索消息' }));
    expect(screen.getByRole('searchbox')).toHaveValue('');
  });

  it('翻到较早一页，省略的正文不显示', async () => {
    const { mount, group, open } = setup();
    const tail = page('省略命中');
    tail.entries[0].bodyOmitted = 'hidden';
    group.mockResolvedValueOnce({ ...tail, nextOlderCursor: 'older' });
    mount('g.1');
    start();
    search();
    fireEvent.click(await screen.findByRole('button', { name: /群聊命中/ }));
    await waitFor(() => expect(open).toHaveBeenCalledWith('g.1', 'm.1'));
    expect(group).toHaveBeenLastCalledWith('g.1', 'older', 'older');
  });
});
