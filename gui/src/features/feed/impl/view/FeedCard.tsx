/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.3, §1.5, §1.6, D1, D04, D13):
 * - Renders one feed post card from `FeedCardViewModel` and dispatches all user interactions through `FeedActions`.
 * - Every inner control stops click propagation so action buttons never trigger blank-area card navigation.
 * - In liked/saved lists (`asLink`), an accessible `role="link"` control with keyboard activation opens the original
 *   post; otherwise blank-area clicks open the source conversation when openable.
 * - Follows prototype 06: tags sit at the end of the summary text, the 评论/喜欢/收藏 actions show only their icon
 *   and count (the word stays as the accessible name), 分享 keeps its word and 查看对话 ends with a chevron.
 * - Read dwell observes the card body element (excluding expanded replies) via `useFullVisibility`.
 */
import { useCallback, useRef, type KeyboardEvent, type MouseEvent } from 'react';
import { Avatar } from '../../../../components/avatar';
import { Button, Icon, cx } from '../../../../components/primitives';
import { FEED_COPY } from '../daemon-api/feed-outcomes';
import type { FeedActions, FeedCardViewModel } from '../model/feed-view-model';
import { useFullVisibility } from '../model/read-dwell';
import { FeedReplies } from './FeedReplies';

export interface FeedCardProps {
  readonly card: FeedCardViewModel;
  readonly copied: boolean;
  readonly actions: FeedActions;
}

function stopAnd(callback: () => void) {
  return (event: MouseEvent<HTMLElement>) => {
    event.stopPropagation();
    callback();
  };
}

/** Single feed post card with header byline, tags, action bar, dwell visibility hook and optional replies. */
export function FeedCard({ card, copied, actions }: FeedCardProps) {
  const bodyRef = useRef<HTMLDivElement>(null);
  const handleVisible = useCallback(
    (visible: boolean) => {
      actions.onCardVisible?.(card.postId, visible);
    },
    [actions.onCardVisible, card.postId],
  );
  useFullVisibility(bodyRef, actions.onCardVisible ? handleVisible : undefined);

  const sourceTitle = card.source.title ?? '对话';
  const canOpenSource = card.source.openable && Boolean(actions.onOpenSource);
  const canOpenPost = card.asLink && Boolean(actions.onOpenPost);
  const canClickCard = canOpenPost || (!card.asLink && canOpenSource);

  const handleCardClick = (event: MouseEvent<HTMLElement>) => {
    if (!canClickCard || event.defaultPrevented) return;
    const target = event.target as HTMLElement | null;
    if (target?.closest('.feed-replies')) return;
    if (target?.closest('button, a, input, textarea, [role="button"], [role="link"]')) return;
    if (canOpenPost) {
      actions.onOpenPost?.(card.postId);
    } else if (!card.asLink && canOpenSource) {
      actions.onOpenSource?.(card.postId);
    }
  };

  const handleLinkKeyDown = (event: KeyboardEvent<HTMLSpanElement>) => {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    event.stopPropagation();
    actions.onOpenPost?.(card.postId);
  };

  const hasActions = Boolean(
    actions.onToggleReplies
    || actions.onShare
    || actions.onToggleLike
    || actions.onToggleSave
    || canOpenSource,
  );

  return (
    <article
      className={cx(
        'feed-card',
        card.targeted && 'feed-card--target',
        card.asLink && 'feed-card--link',
        canClickCard && 'feed-card--interactive',
      )}
      data-post-id={card.postId}
      onClick={handleCardClick}
    >
      <div ref={bodyRef} className="feed-card__body">
        {canOpenPost ? (
          <span
            role="link"
            tabIndex={0}
            className="feed-card__link-overlay"
            aria-label={`查看原动态：${card.summary}`}
            onClick={stopAnd(() => actions.onOpenPost?.(card.postId))}
            onKeyDown={handleLinkKeyDown}
          />
        ) : null}

        <div className="feed-card__head">
          <Avatar subject={card.publisher.avatar} size={38} decorative />
          <div className="feed-card__meta">
            <div className="feed-card__byline">
              <span className="feed-card__publisher">{card.publisher.name}</span>
              {card.source.kind === 'group' ? (
                <>
                  <span className="feed-card__byline-sep">在</span>
                  {canOpenSource ? (
                    <Button
                      variant="text"
                      size="compact"
                      className="feed-card__source-btn"
                      aria-label={`打开与 ${sourceTitle} 的对话`}
                      onClick={stopAnd(() => actions.onOpenSource?.(card.postId))}
                    >
                      {sourceTitle}
                    </Button>
                  ) : (
                    <span className="feed-card__source-text">{sourceTitle}</span>
                  )}
                </>
              ) : null}
              <span className="feed-card__dot" aria-hidden="true">·</span>
              {canOpenSource ? (
                <Button
                  variant="text"
                  size="compact"
                  className="feed-card__time-btn"
                  onClick={stopAnd(() => actions.onOpenSource?.(card.postId))}
                >
                  {card.timeLabel}
                </Button>
              ) : (
                <span className="feed-card__time-text">{card.timeLabel}</span>
              )}
            </div>
          </div>
          {card.unread ? <span className="feed-unread-dot" aria-label="未读动态" /> : null}
        </div>

        {card.parent && actions.onOpenParent ? (
          <Button
            variant="text"
            size="compact"
            className="feed-card__parent"
            onClick={stopAnd(() => actions.onOpenParent?.(card.parent!.postId))}
          >
            接续动态：{card.parent.summary}
          </Button>
        ) : null}

        <p className="feed-card__summary">
          {card.summary}
          {card.tags.map((tag) => (
            <span key={tag} className="feed-card__tag-slot">
              {' '}
              {actions.onTag ? (
                <Button
                  variant="text"
                  size="compact"
                  className="feed-card__tag"
                  aria-label={`只看 #${tag} 的动态`}
                  onClick={stopAnd(() => actions.onTag?.(tag))}
                >
                  #{tag}
                </Button>
              ) : (
                <span className="feed-card__tag feed-card__tag--static">
                  #{tag}
                </span>
              )}
            </span>
          ))}
        </p>

        {hasActions ? (
          <div className="feed-card__actions">
            {actions.onToggleReplies ? (
              <Button
                variant="ghost"
                size="compact"
                className={cx('feed-card__action', card.replies !== null && 'is-active')}
                aria-expanded={card.replies !== null}
                onClick={stopAnd(() => actions.onToggleReplies?.(card.postId))}
              >
                <Icon name="comment" size="sm" active={card.replies !== null} />
                <span className="ui-visually-hidden">评论</span>
                <span className="feed-card__count">{card.replyCount}</span>
              </Button>
            ) : null}

            {actions.onShare ? (
              <span className="feed-card__share-wrap">
                <Button
                  variant="ghost"
                  size="compact"
                  className="feed-card__action"
                  onClick={stopAnd(() => actions.onShare?.(card.postId))}
                >
                  <Icon name="share" size="sm" />
                  <span>分享</span>
                </Button>
                {copied ? (
                  <span
                    className="feed-card__copied"
                    role="status"
                    aria-live="polite"
                    data-inline-feedback="state"
                  >
                    {FEED_COPY.copied}
                  </span>
                ) : null}
              </span>
            ) : null}

            {actions.onToggleLike ? (
              <Button
                variant="ghost"
                size="compact"
                className={cx('feed-card__action', card.liked && 'is-active')}
                aria-pressed={card.liked}
                disabled={card.pending.like}
                onClick={stopAnd(() => actions.onToggleLike?.(card.postId))}
              >
                <Icon name="heart" size="sm" active={card.liked} />
                <span className="ui-visually-hidden">喜欢</span>
                <span className="feed-card__count">{card.likeCount}</span>
              </Button>
            ) : null}

            {actions.onToggleSave ? (
              <Button
                variant="ghost"
                size="compact"
                className={cx('feed-card__action', card.saved && 'is-active')}
                aria-pressed={card.saved}
                disabled={card.pending.save}
                onClick={stopAnd(() => actions.onToggleSave?.(card.postId))}
              >
                <Icon name="bookmark" size="sm" active={card.saved} />
                <span className="ui-visually-hidden">收藏</span>
              </Button>
            ) : null}

            {canOpenSource ? (
              <Button
                variant="ghost"
                size="compact"
                className="feed-card__action feed-card__action--source"
                aria-label={`在对话中查看：${card.summary}`}
                onClick={stopAnd(() => actions.onOpenSource?.(card.postId))}
              >
                <span>查看对话</span>
                <Icon name="caret-right" size="sm" />
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>

      {card.replies !== null ? (
        <FeedReplies postId={card.postId} replies={card.replies} actions={actions} />
      ) : null}
    </article>
  );
}
