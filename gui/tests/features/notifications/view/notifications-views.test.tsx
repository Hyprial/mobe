/**
 * Decision record (GUI rework P5, 2026-12-09):
 * - Pure view tests for `NotificationsPopoverView` and `NotificationsPageView`, covering popover/page copy,
 *   openable vs non-openable row interactivity, async states, load more and absence of 「通知方式」.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { NotificationsPageView } from '../../../../src/features/notifications/impl/NotificationsPageView';
import { NotificationsPopoverView } from '../../../../src/features/notifications/impl/NotificationsPopoverView';
import {
  NOTIFICATIONS_COPY,
  type NotificationsViewModel,
} from '../../../../src/features/notifications/impl/notifications-view-model';

function makeModel(overrides: Partial<NotificationsViewModel> = {}): NotificationsViewModel {
  return {
    status: 'ready',
    items: [
      { id: 'n.1', text: '节点一平台接入需要重新授权', timeLabel: '18:20', unseen: true, openable: true },
      { id: 'n.2', text: '未知目标类型的通知', timeLabel: '昨天 22:10', unseen: false, openable: false },
    ],
    hasMore: false,
    loadingMore: false,
    hasUnseen: true,
    unseenCount: 1,
    markingAllSeen: false,
    unseenOnly: false,
    ...overrides,
  };
}

describe('NotificationsPopoverView', () => {
  it('renders PopoverFrame, optional 全部 button, openable buttons and non-openable static rows', async () => {
    const user = userEvent.setup();
    const onShowAll = vi.fn();
    const onOpenItem = vi.fn();

    const { rerender, container } = render(
      <NotificationsPopoverView model={makeModel()} actions={{ onShowAll, onOpenItem }} />,
    );

    expect(screen.getByRole('group', { name: NOTIFICATIONS_COPY.title })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: NOTIFICATIONS_COPY.all }));
    expect(onShowAll).toHaveBeenCalledTimes(1);

    const openableRow = screen.getByRole('button', { name: /节点一平台接入需要重新授权/ });
    await user.click(openableRow);
    expect(onOpenItem).toHaveBeenCalledWith('n.1');

    expect(screen.getByText('未知目标类型的通知')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /未知目标类型的通知/ })).toBeNull();

    const dots = container.querySelectorAll('.notifications-row__dot');
    expect(dots).toHaveLength(2);
    expect(dots[0]).toHaveClass('notifications-row__dot--unseen');
    expect(dots[1]).not.toHaveClass('notifications-row__dot--unseen');

    rerender(<NotificationsPopoverView model={makeModel()} actions={{}} />);
    expect(screen.queryByRole('button', { name: NOTIFICATIONS_COPY.all })).toBeNull();
    expect(screen.queryByRole('button', { name: /节点一平台接入需要重新授权/ })).toBeNull();
  });

  it('distinguishes unavailable notifications from empty results without inventing an action', async () => {
    const user = userEvent.setup();
    const model = makeModel({ status: 'unavailable', items: [] });
    const onRetry = vi.fn();
    const { rerender } = render(<NotificationsPopoverView model={model} actions={{ onRetry }} />);
    expect(screen.queryByText(NOTIFICATIONS_COPY.empty)).toBeNull();
    expect(screen.queryByRole('list')).toBeNull();
    await user.click(screen.getByRole('button', { name: '查看通知' }));
    expect(onRetry).toHaveBeenCalledTimes(1);
    rerender(<NotificationsPopoverView model={model} actions={{}} />);
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.queryByText(NOTIFICATIONS_COPY.empty)).toBeNull();
  });

  it('renders loading, empty, error with retry and load more states', async () => {
    const user = userEvent.setup();
    const onRetry = vi.fn();
    const onLoadMore = vi.fn();

    const { rerender } = render(
      <NotificationsPopoverView model={makeModel({ status: 'loading', items: [] })} actions={{}} />,
    );
    expect(screen.getByRole('status')).toHaveAttribute('aria-busy', 'true');

    rerender(
      <NotificationsPopoverView model={makeModel({ status: 'empty', items: [] })} actions={{}} />,
    );
    expect(screen.getByText(NOTIFICATIONS_COPY.empty)).toBeInTheDocument();

    rerender(
      <NotificationsPopoverView model={makeModel({ status: 'error', items: [] })} actions={{ onRetry }} />,
    );
    expect(screen.getByRole('alert')).toHaveTextContent(NOTIFICATIONS_COPY.failed);
    await user.click(screen.getByRole('button', { name: NOTIFICATIONS_COPY.retry }));
    expect(onRetry).toHaveBeenCalledTimes(1);

    rerender(
      <NotificationsPopoverView
        model={makeModel({ hasMore: true, loadingMore: false })}
        actions={{ onLoadMore }}
      />,
    );
    await user.click(screen.getByRole('button', { name: NOTIFICATIONS_COPY.loadMore }));
    expect(onLoadMore).toHaveBeenCalledTimes(1);

    rerender(
      <NotificationsPopoverView
        model={makeModel({ hasMore: true, loadingMore: true })}
        actions={{ onLoadMore }}
      />,
    );
    expect(screen.getByRole('button', { name: NOTIFICATIONS_COPY.loadMore })).toBeDisabled();
  });

  it('offers the all-read action from the popover shared list', async () => {
    const user = userEvent.setup();
    const onMarkAllSeen = vi.fn();
    render(<NotificationsPopoverView model={makeModel()} actions={{ onMarkAllSeen }} />);
    await user.click(screen.getByRole('button', { name: NOTIFICATIONS_COPY.markAll }));
    expect(onMarkAllSeen).toHaveBeenCalledTimes(1);
  });

  it('exposes separate unread label and count and distinguishes unread empty state', async () => {
    const user = userEvent.setup();
    const onToggleUnseen = vi.fn();
    const { rerender } = render(
      <NotificationsPopoverView
        model={makeModel({ unseenOnly: false, unseenCount: 2 })}
        actions={{ onToggleUnseen }}
      />,
    );
    const unread = screen.getByRole('button', { name: '未读 2' });
    expect(unread).toHaveTextContent('未读');
    expect(unread).toHaveTextContent('2');
    await user.click(unread);
    expect(onToggleUnseen).toHaveBeenCalledTimes(1);

    rerender(
      <NotificationsPopoverView
        model={makeModel({ status: 'empty', items: [], unseenOnly: true })}
        actions={{ onToggleUnseen }}
      />,
    );
    expect(screen.getByText(NOTIFICATIONS_COPY.unreadEmpty)).toBeInTheDocument();
    expect(screen.queryByText(NOTIFICATIONS_COPY.empty)).toBeNull();
  });
});

describe('NotificationsPageView', () => {
  it('renders ShellPage with 最近 section, data-page wrapper and no 通知方式 block', () => {
    const { container } = render(
      <NotificationsPageView model={makeModel()} actions={{ onOpenItem: vi.fn() }} />,
    );

    expect(container.querySelector('[data-page="notifications"]')).not.toBeNull();
    expect(screen.getByRole('heading', { level: 1, name: NOTIFICATIONS_COPY.title })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: NOTIFICATIONS_COPY.recent })).toBeInTheDocument();
    expect(screen.queryByText('通知方式')).toBeNull();
    expect(screen.queryByText('桌面通知')).toBeNull();
    expect(screen.queryByText('每日邮件摘要')).toBeNull();
  });

  it('shows and disables the all-read action from shared list state', async () => {
    const user = userEvent.setup();
    const onMarkAllSeen = vi.fn();
    const { rerender } = render(<NotificationsPageView model={makeModel()} actions={{ onMarkAllSeen }} />);
    await user.click(screen.getByRole('button', { name: NOTIFICATIONS_COPY.markAll }));
    expect(onMarkAllSeen).toHaveBeenCalledTimes(1);
    rerender(<NotificationsPageView model={makeModel({ markingAllSeen: true })} actions={{ onMarkAllSeen }} />);
    expect(screen.getByRole('button', { name: NOTIFICATIONS_COPY.markAll })).toBeDisabled();
    rerender(<NotificationsPageView model={makeModel({ hasUnseen: false })} actions={{ onMarkAllSeen }} />);
    expect(screen.queryByRole('button', { name: NOTIFICATIONS_COPY.markAll })).toBeNull();
  });
});
