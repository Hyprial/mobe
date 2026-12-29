/**
 * Decision record (GUI rework P5, 2026-12-09):
 * - Pure view tests for `FeedBlockCard` and `FeedReplies`: verifies exact accessible labels, capability-based control
 *   hiding, stopPropagation isolation from card navigation, `asLink` semantics and all composer states.
 */
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FEED_COPY } from '../../../../../src/features/feed/impl/blocks/feed-blocks-outcomes';
import type {
  FeedActions,
  FeedCardViewModel,
  FeedRelatedItemViewModel,
  FeedRepliesViewModel,
} from '../../../../../src/features/feed/impl/blocks/feed-blocks-view-model';
import { createDwellTracker } from '../../../../../src/features/feed/impl/model/read-dwell';
import { FeedBlockCard } from '../../../../../src/features/feed/impl/blocks/view/FeedBlockCard';
import { FeedBlockRelatedList } from '../../../../../src/features/feed/impl/blocks/view/FeedBlockRelatedList';

const shownElements = new Set<Element>();
const observers = new Set<MockIntersectionObserver>();

class MockIntersectionObserver {
  private readonly targets = new Set<Element>();

  constructor(private readonly callback: IntersectionObserverCallback) {
    observers.add(this);
  }

  observe(element: Element) {
    this.targets.add(element);
    this.report(element);
  }

  disconnect() {
    this.targets.clear();
    observers.delete(this);
  }

  report(element: Element, ratio = 1) {
    if (!this.targets.has(element)) return;
    const visible = shownElements.has(element);
    const entry = { target: element, isIntersecting: visible, intersectionRatio: visible ? ratio : 0 } as IntersectionObserverEntry;
    this.callback([entry], this as unknown as IntersectionObserver);
  }
}

function showFully(element: Element) {
  shownElements.add(element);
  for (const observer of [...observers]) observer.report(element);
}

afterEach(() => {
  shownElements.clear();
  observers.clear();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function makeCard(overrides: Record<string, unknown> = {}): FeedCardViewModel {
  return {
    blockKey: 'g.room1/b.card1',
    conversationId: 'g.room1',
    blockId: 'b.card1',
    author: {
      name: 'Worker',
      avatar: { kind: 'agent', name: 'Worker', look: { shape: 'oval', hue: 'blue' }, image: null },
    },
    publishedBy: '林杉',
    source: { kind: 'group', title: '研发同步群' },
    timeLabel: '14:20',
    editedLabel: '编辑于 14:25',
    message: '同步了本周性能基线数据。',
    tags: ['性能优化', '周报'],
    unread: true,
    canUnpublish: true,
    likeCount: 5,
    liked: false,
    saved: true,
    replyCount: 3,
    pending: { like: false, save: false, unpublish: false },
    asLink: false,
    targeted: false,
    replies: null,
    ...overrides,
  } as unknown as FeedCardViewModel;
}

function makeReplies(overrides: Partial<FeedRepliesViewModel> = {}): FeedRepliesViewModel {
  return {
    status: 'ready',
    items: [
      {
        messageId: 'm.10',
        author: '陈默',
        avatar: { kind: 'person', name: '陈默', look: { shape: 'bean', hue: 'amber' }, image: null },
        quote: '林杉：首屏延迟下降 20%',
        text: '实测结果一致。',
      },
    ],
    composer: {
      mode: 'open',
      replyTo: null,
      draft: '',
      busy: false,
      notice: null,
    },
    errorText: null,
    retryable: false,
    ...overrides,
  };
}

describe('FeedBlockCard', () => {
  it('opens only the current bookmark action, restores focus and does not follow the card', async () => {
    const user = userEvent.setup();
    const onToggleSave = vi.fn();
    const onOpenSource = vi.fn();
    const actions = { onToggleSave, onOpenSource };
    const { rerender } = render(<FeedBlockCard card={makeCard({ saved: false })} copied={false} actions={actions} />);
    const more = screen.getByRole('button', { name: '动态菜单' });
    more.focus();
    await user.keyboard('{Enter}');
    expect(screen.getByRole('menuitem', { name: '收藏' })).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(more).toHaveFocus();
    expect(onToggleSave).not.toHaveBeenCalled();
    await user.click(more);
    await user.click(screen.getByRole('menuitem', { name: '收藏' }));
    expect(onToggleSave).toHaveBeenCalledExactlyOnceWith('g.room1/b.card1');
    expect(more).toHaveFocus();
    await user.click(more);
    rerender(<FeedBlockCard card={makeCard({ saved: true })} copied={false} actions={{ onOpenSource }} />);
    expect(screen.queryByRole('menuitem')).toBeNull();
    expect(screen.queryByRole('button', { name: '动态菜单' })).toBeNull();
    expect(onOpenSource).not.toHaveBeenCalled();
  });

  it('renders exact aria labels, edited time, unpublish button, pressed states, copied note and stops propagation on inner buttons', async () => {
    const user = userEvent.setup();
    const actions: Record<string, unknown> = {
      onOpenSource: vi.fn(),
      onOpenBlock: vi.fn(),
      onTag: vi.fn(),
      onToggleReplies: vi.fn(),
      onShare: vi.fn(),
      onToggleLike: vi.fn(),
      onToggleSave: vi.fn(),
      onUnpublish: vi.fn(),
    };

    render(<FeedBlockCard card={makeCard()} copied actions={actions as FeedActions} />);

    expect(screen.getByLabelText('未读动态')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '打开与 研发同步群 的对话' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '只看 #性能优化 的动态' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '在对话中查看：同步了本周性能基线数据。' })).toBeInTheDocument();
    expect(screen.getByText('编辑于 14:25')).toBeInTheDocument();
    expect(screen.getByText(FEED_COPY.copied)).toBeInTheDocument();

    const likeBtn = screen.getByRole('button', { name: /喜欢/ });
    expect(likeBtn).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByRole('button', { name: '下架' })).toBeNull();
    const saveBtn = screen.getByRole('button', { name: '动态菜单' });
    expect(saveBtn).toHaveAccessibleDescription('已收藏');

    await user.click(screen.getByRole('button', { name: '只看 #性能优化 的动态' }));
    expect(actions.onTag).toHaveBeenCalledWith('性能优化');

    await user.click(screen.getByRole('button', { name: /评论/ }));
    expect(actions.onToggleReplies).toHaveBeenCalledWith('g.room1/b.card1');

    await user.click(screen.getByRole('button', { name: '分享' }));
    expect(actions.onShare).toHaveBeenCalledWith('g.room1/b.card1');

    await user.click(likeBtn);
    expect(actions.onToggleLike).toHaveBeenCalledWith('g.room1/b.card1');

    await user.click(saveBtn);
    expect(actions.onToggleSave).not.toHaveBeenCalled();
    await user.click(screen.getByRole('menuitem', { name: '取消收藏' }));
    expect(actions.onToggleSave).toHaveBeenCalledWith('g.room1/b.card1');

    await user.click(screen.getByRole('button', { name: '动态菜单' }));
    await user.click(screen.getByRole('menuitem', { name: '下架' }));
    expect(actions.onUnpublish).not.toHaveBeenCalled();
    expect(screen.getByRole('dialog')).toHaveTextContent('下架后，动态列表将不再显示这条内容。聊天里的原文和引用仍可见。');
    await user.click(screen.getByRole('button', { name: '取消' }));
    expect(actions.onUnpublish).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog')).toBeNull();
    await user.click(screen.getByRole('button', { name: '动态菜单' }));
    await user.click(screen.getByRole('menuitem', { name: '下架' }));
    await user.click(screen.getByRole('button', { name: '确认下架' }));
    expect(actions.onUnpublish).toHaveBeenCalledTimes(1);
    expect(actions.onUnpublish).toHaveBeenCalledWith('g.room1/b.card1');

    expect(actions.onOpenSource).not.toHaveBeenCalled();
    expect(actions.onOpenBlock).not.toHaveBeenCalled();

    await user.click(screen.getByText('同步了本周性能基线数据。'));
    expect(actions.onOpenSource).toHaveBeenCalledTimes(1);
    expect(actions.onOpenSource).toHaveBeenCalledWith('g.room1/b.card1');
  });

  it('does not call a card fully visible when one percent is outside the viewport', () => {
    vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
    const visible = vi.fn();
    const { container } = render(<FeedBlockCard card={makeCard({ unread: true })} copied={false}
      actions={{ onCardVisible: visible }} />);
    const body = container.querySelector('.feed-card__body')!;
    shownElements.add(body);
    for (const observer of observers) observer.report(body, 0.99);
    expect(visible).not.toHaveBeenCalled();
    showFully(body);
    expect(visible).toHaveBeenCalledExactlyOnceWith('g.room1/b.card1', true);
    for (const observer of observers) observer.report(body, 0.999);
    expect(visible).toHaveBeenLastCalledWith('g.room1/b.card1', false);
  });

  it('pauses dwell throughout menu and confirmation and releases on permission loss', async () => {
    const user = userEvent.setup();
    const closeMenu = vi.fn();
    const closeDialog = vi.fn();
    const onOverlayOpen = vi.fn().mockReturnValueOnce(closeMenu).mockReturnValueOnce(closeDialog);
    const actions = { onUnpublish: vi.fn(), onOverlayOpen };
    const card = makeCard();
    const view = (item: FeedCardViewModel) => <FeedBlockCard card={item} copied={false} actions={actions} />;
    const { rerender } = render(view(card));
    await user.click(screen.getByRole('button', { name: '动态菜单' }));
    expect(onOverlayOpen).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole('menuitem', { name: '下架' }));
    expect(closeMenu).toHaveBeenCalledTimes(1);
    expect(onOverlayOpen).toHaveBeenCalledTimes(2);
    expect(closeDialog).not.toHaveBeenCalled();
    rerender(view({ ...card, canUnpublish: false }));
    expect(closeDialog).toHaveBeenCalledTimes(1);
    expect(actions.onUnpublish).not.toHaveBeenCalled();
  });

  it('drops a withdrawal confirmation when the post changes or permission is lost', async () => {
    const user = userEvent.setup();
    const actions = { onUnpublish: vi.fn(), onOpenSource: vi.fn() };
    const view = (card: FeedCardViewModel) => <FeedBlockCard card={card} copied={false} actions={actions} />;
    const card = makeCard();
    const { rerender } = render(view(card));
    await user.click(screen.getByRole('button', { name: '动态菜单' }));
    await user.click(screen.getByRole('menuitem', { name: '下架' }));
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    rerender(view({ ...card, blockKey: 'g.room2/b.card2' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    rerender(view(card));
    expect(screen.queryByRole('dialog')).toBeNull();
    await user.click(screen.getByRole('button', { name: '动态菜单' }));
    await user.click(screen.getByRole('menuitem', { name: '下架' }));
    rerender(view({ ...card, canUnpublish: false }));
    expect(screen.queryByRole('dialog')).toBeNull();
    rerender(view(card));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(actions.onUnpublish).not.toHaveBeenCalled();
    expect(actions.onOpenSource).not.toHaveBeenCalled();
  });

  it('never offers withdrawal without the current permission, even when the menu was open', async () => {
    const user = userEvent.setup();
    const actions = { onUnpublish: vi.fn(), onToggleSave: vi.fn() };
    const view = (canUnpublish: boolean) =>
      <FeedBlockCard card={makeCard({ canUnpublish })} copied={false} actions={actions} />;
    const { rerender } = render(view(true));
    await user.click(screen.getByRole('button', { name: '动态菜单' }));
    expect(screen.getByRole('menuitem', { name: '下架' })).toBeVisible();
    rerender(view(false));
    expect(screen.queryByRole('menu')).toBeNull();
    await user.click(screen.getByRole('button', { name: '动态菜单' }));
    expect(screen.queryByRole('menuitem', { name: '下架' })).toBeNull();
    expect(screen.getByRole('menuitem', { name: '取消收藏' })).toBeVisible();
    expect(actions.onUnpublish).not.toHaveBeenCalled();
  });

  it('hides controls when actions are undefined and hides 下架 when canUnpublish is false', () => {
    const { rerender } = render(<FeedBlockCard card={makeCard()} copied={false} actions={{}} />);
    expect(screen.queryAllByRole('button')).toHaveLength(0);
    expect(screen.getByText('研发同步群')).toBeInTheDocument();
    expect(screen.getByText('14:20')).toBeInTheDocument();

    rerender(
      <FeedBlockCard
        card={makeCard({
          source: { kind: 'direct', title: '私聊' },
          canUnpublish: false,
          editedLabel: null,
          pending: { like: true, save: true, unpublish: false },
        })}
        copied={false}
        actions={{
          onToggleLike: vi.fn(),
          onToggleSave: vi.fn(),
          onUnpublish: vi.fn(),
        } as unknown as FeedActions}
      />,
    );
    expect(screen.queryByRole('button', { name: '下架' })).toBeNull();
    expect(screen.queryByText('在')).toBeNull();
    expect(screen.getByText('14:20')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /喜欢/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: '动态菜单' })).toBeDisabled();
  });

  it('renders an accessible link control when asLink is true and isolates button clicks from onOpenBlock', async () => {
    const user = userEvent.setup();
    const onOpenBlock = vi.fn();
    const onToggleLike = vi.fn();

    render(
      <FeedBlockCard
        card={makeCard({ asLink: true })}
        copied={false}
        actions={{ onOpenBlock, onToggleLike } as unknown as FeedActions}
      />,
    );

    const link = screen.getByRole('link', { name: '查看原动态：同步了本周性能基线数据。' });
    await user.click(screen.getByRole('button', { name: /喜欢/ }));
    expect(onToggleLike).toHaveBeenCalledWith('g.room1/b.card1');
    expect(onOpenBlock).not.toHaveBeenCalled();

    await user.click(link);
    expect(onOpenBlock).toHaveBeenCalledTimes(1);
    expect(onOpenBlock).toHaveBeenCalledWith('g.room1/b.card1');

    link.focus();
    await user.keyboard('{Enter}');
    expect(onOpenBlock).toHaveBeenCalledTimes(2);
  });

  it('renders replies statuses and all composer states without bubbling clicks to card navigation', async () => {
    const user = userEvent.setup();
    const onOpenSource = vi.fn();
    const onReplyTo = vi.fn();
    const onDraftChange = vi.fn();
    const onSubmitReply = vi.fn();

    const { rerender } = render(
      <FeedBlockCard
        card={makeCard({
          replies: makeReplies({ status: 'loading', items: [], composer: null }),
        })}
        copied={false}
        actions={{ onOpenSource }}
      />,
    );
    expect(screen.getByRole('status')).toHaveAttribute('aria-busy', 'true');

    rerender(
      <FeedBlockCard
        card={makeCard({
          replies: makeReplies({ status: 'error', items: [], composer: null, errorText: null }),
        })}
        copied={false}
        actions={{ onOpenSource }}
      />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent(FEED_COPY.repliesFailed);

    rerender(
      <FeedBlockCard
        card={makeCard({
          replies: makeReplies({ composer: { mode: 'not-member' } }),
        })}
        copied={false}
        actions={{ onOpenSource, onReplyTo }}
      />,
    );
    expect(screen.getByText(FEED_COPY.replyNotMember)).toBeInTheDocument();
    expect(screen.queryByLabelText('续写这段对话')).toBeNull();
    expect(screen.getByText('林杉：首屏延迟下降 20%')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '回复' }));
    expect(onReplyTo).toHaveBeenCalledWith('g.room1/b.card1', { messageId: 'm.10', author: '陈默' });
    expect(onOpenSource).not.toHaveBeenCalled();

    rerender(
      <FeedBlockCard
        card={makeCard({
          replies: makeReplies({
            composer: {
              mode: 'open',
              replyTo: { messageId: 'm.10', author: '陈默' },
              draft: '好的',
              busy: false,
              notice: FEED_COPY.replyUnknown,
            },
          }),
        })}
        copied={false}
        actions={{ onOpenSource, onReplyTo, onDraftChange, onSubmitReply }}
      />,
    );
    expect(screen.getByText('回复 陈默')).toBeInTheDocument();
    expect(screen.getByText(FEED_COPY.replyUnknown)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: '取消回复' }));
    expect(onReplyTo).toHaveBeenCalledWith('g.room1/b.card1', null);

    const textarea = screen.getByLabelText('续写这段对话');
    expect(textarea).toHaveAttribute('placeholder', '续写这段对话');
    await user.type(textarea, '！');
    expect(onDraftChange).toHaveBeenCalledWith('g.room1/b.card1', '好的！');

    await user.click(screen.getByRole('button', { name: '续写' }));
    expect(onSubmitReply).toHaveBeenCalledWith('g.room1/b.card1');
    expect(onOpenSource).not.toHaveBeenCalled();

    rerender(
      <FeedBlockCard
        card={makeCard({
          replies: makeReplies({
            composer: {
              mode: 'open',
              replyTo: null,
              draft: '提交中',
              busy: true,
              notice: null,
            },
          }),
        })}
        copied={false}
        actions={{ onSubmitReply }}
      />,
    );
    expect(screen.getByRole('button', { name: '续写' })).toBeDisabled();
  });

  it('offers a retry on a failed replies read only when the read may be retried', async () => {
    const user = userEvent.setup();
    const onOpenSource = vi.fn();
    const onRetryReplies = vi.fn();
    const failed = (retryable: boolean) => makeReplies({
      status: 'error', items: [], composer: null, errorText: FEED_COPY.repliesFailed, retryable,
    });

    const { rerender } = render(
      <FeedBlockCard card={makeCard({ replies: failed(true) })} copied={false} actions={{ onOpenSource, onRetryReplies }} />,
    );
    await user.click(screen.getByRole('button', { name: '重试' }));
    expect(onRetryReplies).toHaveBeenCalledWith('g.room1/b.card1');
    expect(onOpenSource).not.toHaveBeenCalled();

    rerender(<FeedBlockCard card={makeCard({ replies: failed(false) })} copied={false} actions={{ onOpenSource, onRetryReplies }} />);
    expect(screen.getByRole('alert')).toHaveTextContent(FEED_COPY.repliesFailed);
    expect(screen.queryByRole('button', { name: '重试' })).toBeNull();

    rerender(<FeedBlockCard card={makeCard({ replies: failed(true) })} copied={false} actions={{ onOpenSource }} />);
    expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
  });
});

describe('read dwell across re-renders (fresh action functions on every render, as the controller gives them)', () => {
  const relatedItem = {
    eventId: 'e.1',
    kind: 'reply' as const,
    actor: { name: '陈默', avatar: { kind: 'person' as const, name: '陈默', look: { shape: 'bean' as const, hue: 'amber' as const }, image: null } },
    excerpt: '实测结果一致。',
    conversationId: 'g.room1',
    blockId: 'b.card1',
    blockExcerpt: '同步了本周性能基线数据。',
    messageId: 'm.10',
    timeLabel: '14:20',
    unread: true,
  } as unknown as FeedRelatedItemViewModel;

  it('keeps a card’s 1200 ms count running when the card list renders again', () => {
    vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
    vi.useFakeTimers();
    const onDwell = vi.fn();
    const tracker = createDwellTracker({ onDwell });
    const actionsNow = (): FeedActions => ({ onCardVisible: (blockKey, visible) => tracker.visible(blockKey, visible) });
    const { container, rerender } = render(<FeedBlockCard card={makeCard()} copied={false} actions={actionsNow()} />);
    act(() => showFully(container.querySelector('.feed-card__body')!));
    act(() => { vi.advanceTimersByTime(600); });
    rerender(<FeedBlockCard card={makeCard({ likeCount: 6 })} copied={false} actions={actionsNow()} />);
    act(() => { vi.advanceTimersByTime(600); });
    expect(onDwell).toHaveBeenCalledExactlyOnceWith('g.room1/b.card1');
  });

  it('keeps a related row’s 1200 ms count running when the list renders again', () => {
    vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
    vi.useFakeTimers();
    const onDwell = vi.fn();
    const tracker = createDwellTracker({ onDwell });
    const actionsNow = (): FeedActions => ({ onRelatedVisible: (eventId, visible) => tracker.visible(eventId, visible) });
    const { container, rerender } = render(<FeedBlockRelatedList items={[relatedItem]} actions={actionsNow()} />);
    act(() => showFully(container.querySelector('.feed-related__item')!));
    act(() => { vi.advanceTimersByTime(600); });
    rerender(<FeedBlockRelatedList items={[{ ...relatedItem, timeLabel: '14:21' }]} actions={actionsNow()} />);
    act(() => { vi.advanceTimersByTime(600); });
    expect(onDwell).toHaveBeenCalledExactlyOnceWith('e.1');
  });

  it('still stops the count when the card leaves the page', () => {
    vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
    vi.useFakeTimers();
    const onDwell = vi.fn();
    const tracker = createDwellTracker({ onDwell });
    const actions: FeedActions = { onCardVisible: (blockKey, visible) => tracker.visible(blockKey, visible) };
    const { container, unmount } = render(<FeedBlockCard card={makeCard()} copied={false} actions={actions} />);
    act(() => showFully(container.querySelector('.feed-card__body')!));
    act(() => { vi.advanceTimersByTime(600); });
    unmount();
    act(() => { vi.advanceTimersByTime(5000); });
    expect(onDwell).not.toHaveBeenCalled();
  });
});
