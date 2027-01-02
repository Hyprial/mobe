/**
 * Decision record (GUI rework P5, 2026-12-09; conversation recap blocks #746, 2026-12-13):
 * - Renders one live-block feed card from `FeedCardViewModel` and dispatches interactions through `FeedActions`.
 * - Every inner control stops click propagation so action buttons never trigger blank-area card navigation.
 * - Shows last-edited timestamp when the live recap block was edited, and 「下架」 when `canUnpublish` is true.
 * - In liked/saved lists (`asLink`), an accessible `role="link"` control opens the block in the full feed;
 *   otherwise blank-area clicks open the source conversation at the live block.
 */
import { useCallback, useRef, type KeyboardEvent, type MouseEvent } from 'react';
import { Avatar } from '../../../../../components/avatar';
import { Button, Icon, cx } from '../../../../../components/primitives';
import { FEED_COPY } from '../feed-blocks-outcomes';
import type { FeedActions, FeedCardViewModel } from '../feed-blocks-view-model';
import { useFullVisibility } from '../../model/read-dwell';
import { FeedBlockReplies } from './FeedBlockReplies';

export interface FeedBlockCardProps {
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

export function FeedBlockCard({ card, copied, actions: available }: FeedBlockCardProps) {
  const group = card.remoteOnly && card.remoteSource === 'group' && card.source.kind === 'group';
  const actions: FeedActions = group ? {
    onTag: available.onTag,
    onOpenSource: available.onOpenSource,
    onOpenBlock: available.onOpenBlock,
    onOpenComment: available.onOpenComment,
    onShare: available.onShare,
    onToggleSave: available.onToggleSave,
    onToggleReplies: available.onToggleReplies,
    onRetryReplies: available.onRetryReplies,
    onCardVisible: available.onCardVisible,
  } : card.remoteOnly ? { onTag: available.onTag } : available;
  const bodyRef = useRef<HTMLDivElement>(null);
  const handleVisible = useCallback(
    (visible: boolean) => {
      actions.onCardVisible?.(card.blockKey, visible);
    },
    [actions.onCardVisible, card.blockKey],
  );
  useFullVisibility(bodyRef, actions.onCardVisible ? handleVisible : undefined);

  const sourceTitle = card.source.title ?? '对话';
  const canOpenSource = Boolean(actions.onOpenSource);
  const canOpenBlock = card.asLink && Boolean(actions.onOpenBlock);
  const canClickCard = canOpenBlock || (!card.asLink && canOpenSource);
  const canUnpublish = card.canUnpublish && Boolean(actions.onUnpublish);

  const handleCardClick = (event: MouseEvent<HTMLElement>) => {
    if (!canClickCard || event.defaultPrevented) return;
    const target = event.target as HTMLElement | null;
    if (target?.closest('.feed-replies')) return;
    if (target?.closest('button, a, input, textarea, [role="button"], [role="link"]')) return;
    if (canOpenBlock) {
      actions.onOpenBlock?.(card.blockKey);
    } else if (!card.asLink && canOpenSource) {
      actions.onOpenSource?.(card.blockKey);
    }
  };

  const handleLinkKeyDown = (event: KeyboardEvent<HTMLSpanElement>) => {
    if (event.key !== 'Enter') return;
    event.preventDefault();
    event.stopPropagation();
    actions.onOpenBlock?.(card.blockKey);
  };

  const hasActions = Boolean(
    actions.onToggleReplies
    || actions.onShare
    || actions.onToggleLike
    || actions.onToggleSave
    || canUnpublish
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
      data-block-key={card.blockKey}
      data-conversation-id={card.conversationId}
      data-block-id={card.blockId}
      onClick={handleCardClick}
    >
      <div ref={bodyRef} className="feed-card__body">
        {canOpenBlock ? (
          <span
            role="link"
            tabIndex={0}
            className="feed-card__link-overlay"
            aria-label={`查看原动态：${card.message}`}
            onClick={stopAnd(() => actions.onOpenBlock?.(card.blockKey))}
            onKeyDown={handleLinkKeyDown}
          />
        ) : null}

        <div className="feed-card__head">
          <Avatar subject={card.author.avatar} size={38} decorative />
          <div className="feed-card__meta">
            <div className="feed-card__byline">
              <span className="feed-card__publisher">{card.author.name}</span>
              {card.source.kind === 'group' ? (
                <>
                  <span className="feed-card__byline-sep">在</span>
                  {canOpenSource ? (
                    <Button
                      variant="text"
                      size="compact"
                      className="feed-card__source-btn"
                      aria-label={`打开与 ${sourceTitle} 的对话`}
                      onClick={stopAnd(() => actions.onOpenSource?.(card.blockKey))}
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
                  onClick={stopAnd(() => actions.onOpenSource?.(card.blockKey))}
                >
                  {card.timeLabel}
                </Button>
              ) : (
                <span className="feed-card__time-text">{card.timeLabel}</span>
              )}
              {card.editedLabel ? (
                <>
                  <span className="feed-card__dot" aria-hidden="true">·</span>
                  <span className="feed-card__time-text">{card.editedLabel}</span>
                </>
              ) : null}
            </div>
          </div>
          {card.unread ? <span className="feed-unread-dot" aria-label="未读动态" /> : null}
        </div>

        <p className="feed-card__summary">
          {card.message}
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

        {card.remoteOnly ? <p className="feed-card__time-text">{group ? '同群只读' : '请在原设备上操作'}</p> : null}
        {hasActions ? (
          <div className="feed-card__actions">
            {actions.onToggleReplies ? (
              <Button
                variant="ghost"
                size="compact"
                className={cx('feed-card__action', card.replies !== null && 'is-active')}
                aria-expanded={card.replies !== null}
                onClick={stopAnd(() => actions.onToggleReplies?.(card.blockKey))}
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
                  onClick={stopAnd(() => actions.onShare?.(card.blockKey))}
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
                onClick={stopAnd(() => actions.onToggleLike?.(card.blockKey))}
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
                onClick={stopAnd(() => actions.onToggleSave?.(card.blockKey))}
              >
                <Icon name="bookmark" size="sm" active={card.saved} />
                <span className="ui-visually-hidden">收藏</span>
              </Button>
            ) : null}

            {canUnpublish ? (
              <Button
                variant="ghost"
                size="compact"
                className="feed-card__action"
                disabled={card.pending.unpublish}
                onClick={stopAnd(() => actions.onUnpublish?.(card.blockKey))}
              >
                <span>下架</span>
              </Button>
            ) : null}

            {canOpenSource ? (
              <Button
                variant="ghost"
                size="compact"
                className="feed-card__action feed-card__action--source"
                aria-label={`在对话中查看：${card.message}`}
                onClick={stopAnd(() => actions.onOpenSource?.(card.blockKey))}
              >
                <span>查看对话</span>
                <Icon name="caret-right" size="sm" />
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>

      {card.replies !== null ? (
        <FeedBlockReplies blockKey={card.blockKey} replies={card.replies} actions={actions} />
      ) : null}
    </article>
  );
}
