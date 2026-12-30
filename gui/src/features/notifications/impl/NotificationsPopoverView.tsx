/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.1, §1.2, §2):
 * - Pure views taking `{ model, actions }` only; never import ports, stores, client or `features/feed`.
 * - `NotificationsList` is shared by both the popover and the full page so row semantics, status dots and states
 *   stay identical. Openable items render as buttons when `onOpenItem` exists; non-openable items are static text.
 * - Unseen rows use `--ui-danger` on the status dot and seen rows use `--ui-border-strong`; all copy comes from
 *   `NOTIFICATIONS_COPY`.
 */
import { Button, EmptyState, ErrorState, LoadingState, cx } from '../../../components/primitives';
import { PopoverFrame } from '../../../components/shell';
import {
  NOTIFICATIONS_COPY,
  type NotificationsActions,
  type NotificationsViewModel,
} from './notifications-view-model';
import './notifications.css';

export interface NotificationsViewProps {
  readonly model: NotificationsViewModel;
  readonly actions: NotificationsActions;
}

/** Shared list of daemon notifications used by both the popover and the full notifications page. */
export function NotificationsList({ model, actions }: NotificationsViewProps) {
  const filterControls = actions.onToggleUnseen ? (
    <div className="notifications-filter" role="group" aria-label="通知筛选">
      <Button variant="ghost" size="compact" aria-label="全部筛选" aria-pressed={!model.unseenOnly} onClick={model.unseenOnly ? actions.onToggleUnseen : undefined}>全部</Button>
      <Button variant="ghost" size="compact" aria-label={`未读 ${model.unseenCount}`} aria-pressed={model.unseenOnly} onClick={model.unseenOnly ? undefined : actions.onToggleUnseen}>
        <span>未读</span> <span>{model.unseenCount}</span>
      </Button>
    </div>
  ) : null;
  if (model.status === 'loading') {
    return <div className="notifications-list-wrap">{filterControls}<LoadingState /></div>;
  }
  if (model.status === 'empty') {
    return <div className="notifications-list-wrap">{filterControls}<EmptyState title={model.unseenOnly ? NOTIFICATIONS_COPY.unreadEmpty : NOTIFICATIONS_COPY.empty} /></div>;
  }
  if (model.status === 'error') {
    return (
      <div className="notifications-list-wrap">
        {filterControls}
        <ErrorState
          message={NOTIFICATIONS_COPY.failed}
          retryable={Boolean(actions.onRetry)}
          retryLabel={NOTIFICATIONS_COPY.retry}
          onRetry={actions.onRetry}
        />
      </div>
    );
  }
  if (model.status === 'unavailable') {
    return actions.onRetry ? (
      <div className="notifications-more">
        <Button size="sm" onClick={actions.onRetry}>查看通知</Button>
      </div>
    ) : null;
  }

  return (
    <div className="notifications-list-wrap">
      {filterControls}
      {model.hasUnseen && actions.onMarkAllSeen ? (
        <div className="notifications-more">
          <Button
            variant="secondary"
            size="sm"
            disabled={model.markingAllSeen}
            loading={model.markingAllSeen}
            onClick={actions.onMarkAllSeen}
          >
            {NOTIFICATIONS_COPY.markAll}
          </Button>
        </div>
      ) : null}
      <ul className="notifications-list">
        {model.items.map((item) => {
          const interactive = item.openable && Boolean(actions.onOpenItem);
          const content = (
            <>
              <span
                className={cx('notifications-row__dot', item.unseen && 'notifications-row__dot--unseen')}
                aria-hidden="true"
              />
              <span className="notifications-row__body">
                <span className="notifications-row__text">{item.text}</span>
                <span className="notifications-row__time">{item.timeLabel}</span>
              </span>
            </>
          );
          return (
            <li key={item.id} className="notifications-list__item" data-notification-id={item.id}>
              {interactive ? (
                <button
                  type="button"
                  className="ui-list-row notifications-row notifications-row--interactive"
                  onClick={() => actions.onOpenItem?.(item.id)}
                >
                  {content}
                </button>
              ) : (
                <div className="notifications-row">{content}</div>
              )}
            </li>
          );
        })}
      </ul>
      {model.hasMore && actions.onLoadMore ? (
        <div className="notifications-more">
          <Button
            variant="secondary"
            size="sm"
            disabled={model.loadingMore}
            loading={model.loadingMore}
            onClick={actions.onLoadMore}
          >
            {NOTIFICATIONS_COPY.loadMore}
          </Button>
        </div>
      ) : null}
    </div>
  );
}

/** Bell popover view showing the 「通知」 header, optional 「全部」 trigger and shared notifications list. */
export function NotificationsPopoverView({ model, actions }: NotificationsViewProps) {
  return (
    <PopoverFrame label={NOTIFICATIONS_COPY.title}>
      <div className="notifications-popover">
        <div className="notifications-popover__header">
          <h2 className="notifications-popover__title">{NOTIFICATIONS_COPY.title}</h2>
          {actions.onShowAll ? (
            <Button variant="ghost" size="compact" onClick={actions.onShowAll}>
              {NOTIFICATIONS_COPY.all}
            </Button>
          ) : null}
        </div>
        <NotificationsList model={model} actions={actions} />
      </div>
    </PopoverFrame>
  );
}
