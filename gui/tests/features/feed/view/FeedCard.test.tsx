/**
 * Decision record (GUI rework P5, 2026-12-09):
 * - Pure view tests for `FeedCard` and `FeedReplies`: verifies exact accessible labels, capability-based control
 *   hiding, stopPropagation isolation from card navigation, `asLink` semantics and all composer states.
 */
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { FEED_COPY } from '../../../../src/features/feed/impl/daemon-api/feed-outcomes';
import type {
  FeedActions,
  FeedCardViewModel,
  FeedRelatedItemViewModel,
  FeedRepliesViewModel,
} from '../../../../src/features/feed/impl/model/feed-view-model';
import { createDwellTracker } from '../../../../src/features/feed/impl/model/read-dwell';
import { FeedCard } from '../../../../src/features/feed/impl/view/FeedCard';
import { FeedRelatedList } from '../../../../src/features/feed/impl/view/FeedRelatedList';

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

  report(element: Element) {
    if (!this.targets.has(element)) return;
    const visible = shownElements.has(element);
    const entry = { target: element, isIntersecting: visible, intersectionRatio: visible ? 1 : 0 } as IntersectionObserverEntry;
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

function makeCard(overrides: Partial<FeedCardViewModel> = {}): FeedCardViewModel {
  return {
    postId: 'p.card1',
    publisher: {
      name: '林杉',
      avatar: { kind: 'person', name: '林杉', look: { shape: 'oval', hue: 'blue' }, image: null },
    },
    source: { kind: 'group', title: '研发同步群', openable: true },
    timeLabel: '14:20',
    summary: '同步了本周性能基线数据。',
    tags: ['性能优化', '周报'],
    parent: { postId: 'p.parent1', summary: '上周基线结论' },
    unread: true,
    likeCount: 5,
    liked: false,
    saved: true,
    replyCount: 3,
    pending: { like: false, save: false },
    asLink: false,
    targeted: false,
    replies: null,
    ...overrides,
  };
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

describe('FeedCard', () => {
  it('renders exact aria labels, pressed states, copied note and stops propagation on inner buttons', async () => {
    const user = userEvent.setup();
    const actions: FeedActions = {
      onOpenSource: vi.fn(),
      onOpenPost: vi.fn(),
      onOpenParent: vi.fn(),
      onTag: vi.fn(),
      onToggleReplies: vi.fn(),
      onShare: vi.fn(),
      onToggleLike: vi.fn(),
      onToggleSave: vi.fn(),
    };

    render(<FeedCard card={makeCard()} copied actions={actions} />);

    expect(screen.getByLabelText('未读动态')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '打开与 研发同步群 的对话' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '只看 #性能优化 的动态' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '在对话中查看：同步了本周性能基线数据。' })).toBeInTheDocument();
    expect(screen.getByText(FEED_COPY.copied)).toBeInTheDocument();

    const likeBtn = screen.getByRole('button', { name: /喜欢/ });
    expect(likeBtn).toHaveAttribute('aria-pressed', 'false');
    const saveBtn = screen.getByRole('button', { name: '收藏' });
    expect(saveBtn).toHaveAttribute('aria-pressed', 'true');

    await user.click(screen.getByRole('button', { name: '接续动态：上周基线结论' }));
    expect(actions.onOpenParent).toHaveBeenCalledWith('p.parent1');

    await user.click(screen.getByRole('button', { name: '只看 #性能优化 的动态' }));
    expect(actions.onTag).toHaveBeenCalledWith('性能优化');

    await user.click(screen.getByRole('button', { name: /评论/ }));
    expect(actions.onToggleReplies).toHaveBeenCalledWith('p.card1');

    await user.click(screen.getByRole('button', { name: '分享' }));
    expect(actions.onShare).toHaveBeenCalledWith('p.card1');

    await user.click(likeBtn);
    expect(actions.onToggleLike).toHaveBeenCalledWith('p.card1');

    await user.click(saveBtn);
    expect(actions.onToggleSave).toHaveBeenCalledWith('p.card1');

    expect(actions.onOpenSource).not.toHaveBeenCalled();
    expect(actions.onOpenPost).not.toHaveBeenCalled();

    await user.click(screen.getByText('同步了本周性能基线数据。'));
    expect(actions.onOpenSource).toHaveBeenCalledTimes(1);
    expect(actions.onOpenSource).toHaveBeenCalledWith('p.card1');
  });

  it('hides controls when actions are undefined and hides 查看对话 when source is not openable', () => {
    const { rerender } = render(<FeedCard card={makeCard()} copied={false} actions={{}} />);
    expect(screen.queryAllByRole('button')).toHaveLength(0);
    expect(screen.getByText('研发同步群')).toBeInTheDocument();
    expect(screen.getByText('14:20')).toBeInTheDocument();

    rerender(
      <FeedCard
        card={makeCard({
          source: { kind: 'direct', title: '私聊', openable: false },
          pending: { like: true, save: true },
        })}
        copied={false}
        actions={{
          onOpenSource: vi.fn(),
          onToggleLike: vi.fn(),
          onToggleSave: vi.fn(),
        }}
      />,
    );
    expect(screen.queryByRole('button', { name: /在对话中查看/ })).toBeNull();
    expect(screen.queryByText('在')).toBeNull();
    expect(screen.queryByRole('button', { name: '14:20' })).toBeNull();
    expect(screen.getByText('14:20')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /喜欢/ })).toBeDisabled();
    expect(screen.getByRole('button', { name: '收藏' })).toBeDisabled();
  });

  it('renders an accessible link control when asLink is true and isolates button clicks from onOpenPost', async () => {
    const user = userEvent.setup();
    const onOpenPost = vi.fn();
    const onToggleLike = vi.fn();

    render(
      <FeedCard
        card={makeCard({ asLink: true })}
        copied={false}
        actions={{ onOpenPost, onToggleLike }}
      />,
    );

    const link = screen.getByRole('link', { name: '查看原动态：同步了本周性能基线数据。' });
    await user.click(screen.getByRole('button', { name: /喜欢/ }));
    expect(onToggleLike).toHaveBeenCalledWith('p.card1');
    expect(onOpenPost).not.toHaveBeenCalled();

    await user.click(link);
    expect(onOpenPost).toHaveBeenCalledTimes(1);
    expect(onOpenPost).toHaveBeenCalledWith('p.card1');

    link.focus();
    await user.keyboard('{Enter}');
    expect(onOpenPost).toHaveBeenCalledTimes(2);
  });

  it('renders replies statuses and all composer states without bubbling clicks to card navigation', async () => {
    const user = userEvent.setup();
    const onOpenSource = vi.fn();
    const onReplyTo = vi.fn();
    const onDraftChange = vi.fn();
    const onSubmitReply = vi.fn();

    const { rerender } = render(
      <FeedCard
        card={makeCard({
          replies: makeReplies({ status: 'loading', items: [], composer: null }),
        })}
        copied={false}
        actions={{ onOpenSource }}
      />,
    );
    expect(screen.getByRole('status')).toHaveAttribute('aria-busy', 'true');

    rerender(
      <FeedCard
        card={makeCard({
          replies: makeReplies({ status: 'error', items: [], composer: null, errorText: null }),
        })}
        copied={false}
        actions={{ onOpenSource }}
      />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent(FEED_COPY.repliesFailed);

    rerender(
      <FeedCard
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
    expect(onReplyTo).toHaveBeenCalledWith('p.card1', { messageId: 'm.10', author: '陈默' });
    expect(onOpenSource).not.toHaveBeenCalled();

    rerender(
      <FeedCard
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
    expect(onReplyTo).toHaveBeenCalledWith('p.card1', null);

    const textarea = screen.getByLabelText('续写这段对话');
    expect(textarea).toHaveAttribute('placeholder', '续写这段对话');
    await user.type(textarea, '！');
    expect(onDraftChange).toHaveBeenCalledWith('p.card1', '好的！');

    await user.click(screen.getByRole('button', { name: '续写' }));
    expect(onSubmitReply).toHaveBeenCalledWith('p.card1');
    expect(onOpenSource).not.toHaveBeenCalled();

    rerender(
      <FeedCard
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
      <FeedCard card={makeCard({ replies: failed(true) })} copied={false} actions={{ onOpenSource, onRetryReplies }} />,
    );
    await user.click(screen.getByRole('button', { name: '重试' }));
    expect(onRetryReplies).toHaveBeenCalledWith('p.card1');
    expect(onOpenSource).not.toHaveBeenCalled();

    rerender(<FeedCard card={makeCard({ replies: failed(false) })} copied={false} actions={{ onOpenSource, onRetryReplies }} />);
    expect(screen.getByRole('alert')).toHaveTextContent(FEED_COPY.repliesFailed);
    expect(screen.queryByRole('button', { name: '重试' })).toBeNull();

    rerender(<FeedCard card={makeCard({ replies: failed(true) })} copied={false} actions={{ onOpenSource }} />);
    expect(screen.queryByRole('button', { name: '重试' })).toBeNull();
  });
});

describe('read dwell across re-renders (fresh action functions on every render, as the controller gives them)', () => {
  const relatedItem: FeedRelatedItemViewModel = {
    eventId: 'e.1',
    kind: 'reply',
    actor: { name: '陈默', avatar: { kind: 'person', name: '陈默', look: { shape: 'bean', hue: 'amber' }, image: null } },
    excerpt: '实测结果一致。',
    post: { postId: 'p.card1', summary: '同步了本周性能基线数据。' },
    messageId: 'm.10',
    timeLabel: '14:20',
    unread: true,
  };

  it('keeps a card’s 1200 ms count running when the card list renders again', () => {
    vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
    vi.useFakeTimers();
    const onDwell = vi.fn();
    const tracker = createDwellTracker({ onDwell });
    const actionsNow = (): FeedActions => ({ onCardVisible: (postId, visible) => tracker.visible(postId, visible) });
    const { container, rerender } = render(<FeedCard card={makeCard()} copied={false} actions={actionsNow()} />);
    act(() => showFully(container.querySelector('.feed-card__body')!));
    act(() => { vi.advanceTimersByTime(600); });
    rerender(<FeedCard card={makeCard({ likeCount: 6 })} copied={false} actions={actionsNow()} />);
    act(() => { vi.advanceTimersByTime(600); });
    expect(onDwell).toHaveBeenCalledExactlyOnceWith('p.card1');
  });

  it('keeps a related row’s 1200 ms count running when the list renders again', () => {
    vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
    vi.useFakeTimers();
    const onDwell = vi.fn();
    const tracker = createDwellTracker({ onDwell });
    const actionsNow = (): FeedActions => ({ onRelatedVisible: (eventId, visible) => tracker.visible(eventId, visible) });
    const { container, rerender } = render(<FeedRelatedList items={[relatedItem]} actions={actionsNow()} />);
    act(() => showFully(container.querySelector('.feed-related__item')!));
    act(() => { vi.advanceTimersByTime(600); });
    rerender(<FeedRelatedList items={[{ ...relatedItem, timeLabel: '14:21' }]} actions={actionsNow()} />);
    act(() => { vi.advanceTimersByTime(600); });
    expect(onDwell).toHaveBeenCalledExactlyOnceWith('e.1');
  });

  it('still stops the count when the card leaves the page', () => {
    vi.stubGlobal('IntersectionObserver', MockIntersectionObserver);
    vi.useFakeTimers();
    const onDwell = vi.fn();
    const tracker = createDwellTracker({ onDwell });
    const actions: FeedActions = { onCardVisible: (postId, visible) => tracker.visible(postId, visible) };
    const { container, unmount } = render(<FeedCard card={makeCard()} copied={false} actions={actions} />);
    act(() => showFully(container.querySelector('.feed-card__body')!));
    act(() => { vi.advanceTimersByTime(600); });
    unmount();
    act(() => { vi.advanceTimersByTime(5000); });
    expect(onDwell).not.toHaveBeenCalled();
  });
});
