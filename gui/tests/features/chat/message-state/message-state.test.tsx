/**
 * Decision record (message states and reactions, #2663, 2026-12-24):
 * - The states and reactions are hand-written in the daemon's shape. jsdom evidence only: it proves neither a daemon
 *   that reports them nor the look of the row; the long press is driven by synthetic pointer events.
 */
import { act, fireEvent, render, screen } from '@testing-library/react';
import { chatItems } from '../../../../src/features/chat/impl/message/message-view-model';
import { MessageList, type MessageListProps } from '../../../../src/features/chat/impl/message/MessageList';
import type { ConversationMessage, MessageState } from '../../../../src/state/gui-view-model';

const NOW = new Date(2026, 11, 24, 18, 0).getTime();
const ME = 'user:u.ou_aaaaaaaaaaaaaaaa';
const PEER = 'user:u.ou_bbbbbbbbbbbbbbbb';

function mine(id: string, states?: readonly MessageState[], extra: Partial<ConversationMessage> = {}): ConversationMessage {
  return { id, targetId: PEER, author: 'user', text: `text ${id}`, ...(states ? { states } : {}), ...extra };
}

function theirs(id: string, extra: Partial<ConversationMessage> = {}): ConversationMessage {
  return { id, targetId: PEER, author: 'assistant', text: `text ${id}`, ...extra };
}

function lines(messages: readonly ConversationMessage[], kind: 'direct' | 'group' = 'direct') {
  const names: Record<string, string> = { 'a.one': '小析', 'a.two': '小译' };
  return chatItems(messages, { kind, now: NOW, peerName: 'P', selfId: ME, resolveName: id => names[id] ?? id })
    .map(item => item.kind === 'message' ? (item.states ?? []).map(line => line.text) : []);
}

function show(messages: readonly ConversationMessage[], props: Partial<MessageListProps> = {}) {
  return render(<MessageList items={chatItems(messages, { kind: 'direct', now: NOW, peerName: 'P', selfId: ME })}
    canLoadOlder={false} loadingOlder={false} historyNotice={null} onOpenReference={() => {}} recapActions={{}} {...props} />);
}

describe('message states', () => {
  it('words each state and its reason', () => {
    const rows: readonly (readonly [MessageState, string[]])[] = [
      [{ state: 'saved' }, ['已发送']],
      [{ state: 'waiting', reason: 'offline' }, ['等待送达：对方不在线']],
      [{ state: 'delivered' }, ['已送达']],
      [{ state: 'working' }, ['正在处理']],
      [{ state: 'replied' }, []],
      [{ state: 'handled' }, ['已处理']],
      [{ state: 'read' }, ['已读']],
      [{ state: 'interrupted', reason: 'agent-stopped' }, ['处理中断：Agent 中途停止']],
      [{ state: 'undeliverable', reason: 'no-agent' }, ['送不到：对方没有这个 Agent']],
    ];
    for (const [state, text] of rows) expect(lines([mine('m', [state])]), state.state).toEqual([text]);
  });

  it('does not guess at a state or reason it does not know', () => {
    expect(lines([mine('a', [{ state: 'constructor' }]), theirs('b'), mine('c', [{ state: 'interrupted', reason: 'new-code' }])]))
      .toEqual([[], [], ['处理中断']]);
  });

  it('draws a quiet state only on the last of a run, and working or a problem on each', () => {
    const delivered = [{ state: 'delivered' }];
    const working = [{ state: 'working' }];
    expect(lines([mine('a', delivered), mine('b', delivered), theirs('c'), mine('d', delivered), mine('e', working), mine('f', working)]))
      .toEqual([[], ['已送达'], [], ['已送达'], ['正在处理'], ['正在处理']]);
    expect(lines([mine('a', [{ state: 'read' }]), mine('b', delivered)])).toEqual([['已读'], ['已送达']]);
  });

  it('keeps the state above a message that is still being sent', () => {
    expect(lines([mine('a', [{ state: 'delivered' }]), mine('b', [{ state: 'delivered' }], { delivery: 'pending' })]))
      .toEqual([['已送达'], []]);
  });

  it('names each Agent of a group and leaves out the one that replied', () => {
    expect(lines([mine('a', [{ state: 'replied', agent: 'a.one' }, { state: 'working', agent: 'a.two' }])], 'group'))
      .toEqual([['小译 正在处理']]);
  });

  it('shows no state for the messages of others and keeps the old receipt while the daemon reports none', () => {
    expect(lines([theirs('a', { states: [{ state: 'delivered' }] })])).toEqual([[]]);
    const items = chatItems([mine('old', undefined, { deliveryReceipt: 'delivered' }), mine('new', [{ state: 'read' }], { deliveryReceipt: 'delivered' })],
      { kind: 'direct', now: NOW, peerName: 'P' });
    expect(items[0]).toMatchObject({ receipt: 'delivered' });
    expect(items[1]).not.toHaveProperty('receipt');
  });

  it('offers to send again only for an interrupted message and only when it can', () => {
    const onResend = vi.fn();
    const rows = [mine('a', [{ state: 'interrupted' }]), mine('b', [{ state: 'undeliverable' }])];
    const { unmount } = show(rows);
    expect(screen.queryByRole('button', { name: '重新发送' })).toBeNull();
    unmount();
    show(rows, { onResend });
    fireEvent.click(screen.getByRole('button', { name: '重新发送' }));
    expect(onResend.mock.calls).toEqual([['a']]);
  });
});

describe('message reactions', () => {
  const reacted = theirs('m', { reactions: [{ label: 'like', by: [ME, PEER] }, { label: 'heart', by: [PEER] }, { label: 'rocket', by: [PEER] }] });

  it('counts the known reactions and toggles the reader\'s own', () => {
    const onReact = vi.fn();
    show([reacted], { onReact });
    const like = screen.getByRole('button', { name: '赞，2 个' });
    const heart = screen.getByRole('button', { name: '喜欢，1 个' });
    expect([like, heart].map(chip => chip.getAttribute('aria-pressed'))).toEqual(['true', 'false']);
    expect(screen.getByRole('group', { name: '表情' }).children).toHaveLength(2);
    fireEvent.click(like);
    fireEvent.click(heart);
    expect(onReact.mock.calls).toEqual([['m', 'like', false], ['m', 'heart', true]]);
  });

  it('is read only without the daemon method', () => {
    show([reacted]);
    expect(screen.getByRole('img', { name: '赞，2 个' })).toBeInTheDocument();
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('picks one of four from the button and closes on Escape and outside', () => {
    const onReact = vi.fn();
    show([theirs('m')], { onReact });
    const add = screen.getByRole('button', { name: '加表情' });
    fireEvent.click(add);
    expect(['赞', '喜欢', '开心', '完成'].map(name => screen.getByRole('button', { name }).tagName)).toHaveLength(4);
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('group', { name: '选择表情' })).toBeNull();
    expect(add).toHaveFocus();
    fireEvent.click(add);
    fireEvent.pointerDown(document.body);
    expect(screen.queryByRole('group', { name: '选择表情' })).toBeNull();
    fireEvent.click(add);
    fireEvent.click(screen.getByRole('button', { name: '完成' }));
    expect(onReact.mock.calls).toEqual([['m', 'check', true]]);
    expect(screen.queryByRole('group', { name: '选择表情' })).toBeNull();
  });

  it('offers no reaction on a message that was not sent', () => {
    show([mine('m', undefined, { delivery: 'failed' })], { onReact: vi.fn() });
    expect(screen.queryByRole('button', { name: '加表情' })).toBeNull();
  });

  it('opens on a resting finger, not on a scroll, a tap or a mouse', () => {
    vi.useFakeTimers();
    try {
      show([theirs('m')], { onReact: vi.fn() });
      const bubble = screen.getByText('text m').closest('.chat-message__bubble') as HTMLElement;
      const press = (pointerType: string) => fireEvent(bubble, Object.assign(
        new MouseEvent('pointerdown', { bubbles: true, clientX: 5, clientY: 5 }), { pointerType }));
      const wait = () => act(() => { vi.advanceTimersByTime(600); });
      const opened = () => screen.queryByRole('group', { name: '选择表情' }) !== null;
      press('mouse'); wait(); expect(opened()).toBe(false);
      press('touch'); fireEvent.pointerUp(bubble); wait(); expect(opened()).toBe(false);
      press('touch'); fireEvent(bubble, new MouseEvent('pointermove', { bubbles: true, clientX: 5, clientY: 60 }));
      wait(); expect(opened()).toBe(false);
      press('touch'); wait(); expect(opened()).toBe(true);
    } finally {
      vi.useRealTimers();
    }
  });
});
