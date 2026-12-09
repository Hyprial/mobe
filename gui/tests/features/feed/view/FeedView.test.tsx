/**
 * Decision record (GUI rework P5, 2026-12-09):
 * - Pure view tests for `FeedView`, `FeedShareDialog` and `FeedRelatedList`, constructing view models inline as plain
 *   typed objects with no mock engine or global `IntersectionObserver` polyfill.
 */
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { FEED_COPY } from '../../../../src/features/feed/impl/daemon-api/feed-outcomes';
import type {
  FeedActions,
  FeedCardViewModel,
  FeedRelatedItemViewModel,
  FeedViewModel,
} from '../../../../src/features/feed/impl/model/feed-view-model';
import { FeedView } from '../../../../src/features/feed/impl/view/FeedView';

function makeCard(overrides: Partial<FeedCardViewModel> = {}): FeedCardViewModel {
  return {
    postId: 'p.00000000000000000000000001',
    publisher: {
      name: '林杉',
      avatar: { kind: 'person', name: '林杉', look: { shape: 'oval', hue: 'blue' }, image: null },
    },
    source: { kind: 'group', title: '研发同步群', openable: true },
    timeLabel: '10:30',
    summary: '完成了第一阶段接口梳理。',
    tags: ['架构'],
    parent: null,
    unread: false,
    likeCount: 2,
    liked: false,
    saved: false,
    replyCount: 1,
    pending: { like: false, save: false },
    asLink: false,
    targeted: false,
    replies: null,
    ...overrides,
  };
}

function makeModel(overrides: Partial<FeedViewModel> = {}): FeedViewModel {
  return {
    status: 'ready',
    header: { title: '动态', subtitle: null, list: 'all', filtered: false },
    cards: [makeCard()],
    related: [],
    focusPostId: null,
    hasMore: false,
    loadingMore: false,
    shareDialog: null,
    copiedPostId: null,
    errorText: null,
    ...overrides,
  };
}

function makeRelated(overrides: Partial<FeedRelatedItemViewModel> = {}): FeedRelatedItemViewModel {
  return {
    eventId: 'ev.1',
    kind: 'reply',
    actor: {
      name: '陈默',
      avatar: { kind: 'person', name: '陈默', look: { shape: 'bean', hue: 'amber' }, image: null },
    },
    excerpt: '这个方案很清晰',
    post: { postId: 'p.00000000000000000000000001', summary: '完成了第一阶段接口梳理。' },
    messageId: 'm.1',
    timeLabel: '11:05',
    unread: true,
    ...overrides,
  };
}

describe('FeedView', () => {
  it('renders loading, error, unavailable, empty and ready states', async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    const onClearFilter = vi.fn();

    const { rerender, container } = render(
      <FeedView model={makeModel({ status: 'loading', cards: [] })} actions={{}} />,
    );
    expect(container.querySelector('[data-page="feed"]')).not.toBeNull();
    expect(screen.getByRole('status')).toHaveAttribute('aria-busy', 'true');

    rerender(
      <FeedView model={makeModel({ status: 'error', errorText: null, cards: [] })} actions={{ onRetry }} />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent(FEED_COPY.loadFailed);
    await user.click(screen.getByRole('button', { name: FEED_COPY.retry }));
    expect(onRetry).toHaveBeenCalledTimes(1);

    rerender(
      <FeedView model={makeModel({ status: 'error', errorText: '读取超时', cards: [] })} actions={{}} />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent('读取超时');
    expect(screen.queryByRole('button', { name: FEED_COPY.retry })).toBeNull();

    rerender(
      <FeedView
        model={makeModel({ status: 'unavailable', errorText: FEED_COPY.notJoined, cards: [] })}
        actions={{ onRetry }}
      />,
    );
    expect(screen.getByText(FEED_COPY.notJoined)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: FEED_COPY.retry })).toBeNull();
    expect(container.querySelectorAll('article.feed-card')).toHaveLength(0);

    rerender(
      <FeedView
        model={makeModel({ status: 'empty', cards: [] })}
        actions={{ onClearFilter }}
      />,
    );
    expect(screen.getByText(FEED_COPY.empty)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: FEED_COPY.showAll })).toBeNull();

    rerender(
      <FeedView
        model={makeModel({
          status: 'empty',
          header: { title: '我赞过的', subtitle: '筛选 · 0 条动态', list: 'liked', filtered: true },
          cards: [],
        })}
        actions={{ onClearFilter }}
      />,
    );
    expect(screen.getByText(FEED_COPY.emptyFiltered)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: FEED_COPY.showAll }));
    expect(onClearFilter).toHaveBeenCalledTimes(1);

    rerender(
      <FeedView
        model={makeModel({
          status: 'empty',
          header: { title: '与我有关', subtitle: null, list: 'related', filtered: true },
          cards: [],
        })}
        actions={{}}
      />,
    );
    expect(screen.getByText(FEED_COPY.emptyFiltered)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: FEED_COPY.showAll })).toBeNull();
  });

  it('shows title, subtitle, filter menu items and 退出筛选 only when wired', async () => {
    const user = userEvent.setup();
    const onSelectList = vi.fn();
    const onClearFilter = vi.fn();

    const { rerender } = render(
      <FeedView
        model={makeModel({
          header: { title: '#架构', subtitle: '筛选 · 3 条动态', list: 'all', filtered: true },
        })}
        actions={{ onSelectList, onClearFilter }}
      />,
    );

    expect(screen.getByRole('heading', { level: 1, name: '#架构' })).toBeInTheDocument();
    expect(screen.getByText('筛选 · 3 条动态')).toBeInTheDocument();

    const filterBtn = screen.getByRole('button', { name: '筛选' });
    expect(filterBtn).toHaveAttribute('aria-expanded', 'false');

    await user.click(filterBtn);
    expect(filterBtn).toHaveAttribute('aria-expanded', 'true');
    const menu = screen.getByRole('menu', { name: '筛选' });
    expect(within(menu).getAllByRole('menuitem').map((item) => item.textContent)).toEqual([
      '全部',
      '我赞过的',
      '我的收藏',
      '与我有关',
    ]);

    await user.click(within(menu).getByRole('menuitem', { name: '我的收藏' }));
    expect(onSelectList).toHaveBeenCalledWith('saved');
    expect(filterBtn).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('menu')).toBeNull();

    await user.click(screen.getByRole('button', { name: '退出筛选' }));
    expect(onClearFilter).toHaveBeenCalledTimes(1);

    rerender(
      <FeedView
        model={makeModel({
          header: { title: '#架构', subtitle: '筛选 · 3 条动态', list: 'all', filtered: true },
        })}
        actions={{}}
      />,
    );
    expect(screen.queryByRole('button', { name: '筛选' })).toBeNull();
    expect(screen.queryByRole('button', { name: '退出筛选' })).toBeNull();
  });

  it('scrolls the focused card into view once per focusPostId and marks targeted cards', () => {
    const scrollSpy = vi.fn();
    const originalScroll = HTMLElement.prototype.scrollIntoView;
    HTMLElement.prototype.scrollIntoView = scrollSpy;
    try {
      const card = makeCard({ postId: 'p.focus1', targeted: true });
      const { rerender, container } = render(
        <FeedView model={makeModel({ cards: [card], focusPostId: 'p.focus1' })} actions={{}} />,
      );
      expect(scrollSpy).toHaveBeenCalledTimes(1);
      expect(container.querySelector('[data-post-id="p.focus1"]')).toHaveClass('feed-card--target');

      rerender(
        <FeedView
          model={makeModel({ cards: [makeCard({ postId: 'p.focus1', targeted: false, likeCount: 3 })], focusPostId: 'p.focus1' })}
          actions={{}}
        />,
      );
      expect(scrollSpy).toHaveBeenCalledTimes(1);
      expect(container.querySelector('[data-post-id="p.focus1"]')).not.toHaveClass('feed-card--target');
    } finally {
      HTMLElement.prototype.scrollIntoView = originalScroll;
    }
  });

  it('renders related list rows with reply and mention phrases and handles clicks', async () => {
    const user = userEvent.setup();
    const onOpenRelated = vi.fn();
    const items = [
      makeRelated({ eventId: 'ev.reply', kind: 'reply', unread: true }),
      makeRelated({
        eventId: 'ev.mention',
        kind: 'mention',
        actor: {
          name: '周扬',
          avatar: { kind: 'person', name: '周扬', look: { shape: 'droplet', hue: 'pink' }, image: null },
        },
        excerpt: '@林杉 请看一下这份记录',
        unread: false,
      }),
    ];

    render(
      <FeedView
        model={makeModel({
          header: { title: '与我有关', subtitle: null, list: 'related', filtered: true },
          cards: [],
          related: items,
        })}
        actions={{ onOpenRelated }}
      />,
    );

    expect(screen.getByText('回复了你')).toBeInTheDocument();
    expect(screen.getByText('提到了你')).toBeInTheDocument();
    expect(screen.getAllByLabelText('未读动态')).toHaveLength(1);

    await user.click(screen.getByRole('button', { name: /陈默/ }));
    expect(onOpenRelated).toHaveBeenCalledWith('ev.reply');
  });

  it('renders the share dialog with selected read-only link and copy/close controls', async () => {
    const user = userEvent.setup();
    const onCopyShareLink = vi.fn();
    const onCloseShare = vi.fn();
    const link = 'mobe://sp.alpha/feed/p.00000000000000000000000001';

    render(
      <FeedView
        model={makeModel({ shareDialog: { postId: 'p.00000000000000000000000001', link } })}
        actions={{ onCopyShareLink, onCloseShare }}
      />,
    );

    const dialog = screen.getByRole('dialog', { name: '分享动态 · 完整链接' });
    const input = within(dialog).getByLabelText('分享链接') as HTMLInputElement;
    expect(input).toHaveValue(link);
    expect(input).toHaveAttribute('readonly');
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe(link.length);

    await user.click(within(dialog).getByRole('button', { name: '复制链接' }));
    expect(onCopyShareLink).toHaveBeenCalledTimes(1);

    await user.click(within(dialog).getByRole('button', { name: '关闭分享' }));
    expect(onCloseShare).toHaveBeenCalledTimes(1);
  });

  it('shows 加载更多 only when hasMore and onLoadMore exist and disables while loadingMore', async () => {
    const user = userEvent.setup();
    const onLoadMore = vi.fn();
    const actions: FeedActions = { onLoadMore };

    const { rerender } = render(
      <FeedView model={makeModel({ hasMore: true, loadingMore: false })} actions={actions} />,
    );
    const btn = screen.getByRole('button', { name: FEED_COPY.loadMore });
    expect(btn).toBeEnabled();
    await user.click(btn);
    expect(onLoadMore).toHaveBeenCalledTimes(1);

    rerender(
      <FeedView model={makeModel({ hasMore: true, loadingMore: true })} actions={actions} />,
    );
    expect(screen.getByRole('button', { name: FEED_COPY.loadMore })).toBeDisabled();

    rerender(
      <FeedView model={makeModel({ hasMore: true, loadingMore: false })} actions={{}} />,
    );
    expect(screen.queryByRole('button', { name: FEED_COPY.loadMore })).toBeNull();
  });
});
