/**
 * Decision record (GUI rework P5, 2026-12-09; conversation recap blocks #746, 2026-12-13):
 * - Renders one live-block feed card from `FeedCardViewModel` and dispatches interactions through `FeedActions`.
 * - Every inner control stops click propagation so action buttons never trigger blank-area card navigation.
 * - Shows last-edited timestamp when the live recap block was edited, and 「下架」 when `canUnpublish` is true.
 * - In liked/saved lists (`asLink`), an accessible `role="link"` control opens the block in the full feed;
 *   otherwise blank-area clicks open the source conversation at the live block.
 */
import { useCallback, useEffect, useRef, useState, type KeyboardEvent, type MouseEvent } from 'react';
import { Avatar } from '../../../../../components/avatar';
import { Button, ConfirmDialog, Icon, cx, type MenuItem } from '../../../../../components/primitives';
import { FEED_COPY } from '../feed-blocks-outcomes';
import type { FeedActions, FeedCardViewModel } from '../feed-blocks-view-model';
import { useFullVisibility } from '../../model/read-dwell';
import { FeedMenu } from './FeedMenu';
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
  const actions: FeedActions = card.remoteOnly ? { onTag: available.onTag } : available;
  const [unpublishOpen, setUnpublishOpen] = useState(false);
  const [unpublishConfirmation, setUnpublishConfirmation] = useState<{
    readonly publishedAtMs: number;
    readonly publishedVersionMs: number;
  } | null>(null);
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
  useEffect(() => {
    setUnpublishOpen(false);
    setUnpublishConfirmation(null);
  }, [card.blockKey, canUnpublish]);

  const handleCardClick = (event: MouseEvent<HTMLElement>) => {
    if (!canClickCard || event.defaultPrevented) return;
    const target = event.target as HTMLElement | null;
    if (!event.currentTarget.contains(target) || target?.closest('.feed-replies')) return;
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

  const hasActions = Boolean(actions.onToggleReplies || actions.onShare || actions.onToggleLike || actions.onToggleSave || canUnpublish);
  const menuItems: MenuItem[] = [
    ...(actions.onToggleSave ? [{
      id: 'save', icon: 'bookmark' as const, label: card.saved ? '取消收藏' : '收藏',
      onSelect: () => { actions.onToggleSave?.(card.blockKey); },
    }] : []),
    ...(canUnpublish ? [{
      id: 'unpublish', icon: 'trash' as const, label: '下架',
      onSelect: () => {
        setUnpublishConfirmation({
          publishedAtMs: card.publishedAtMs,
          publishedVersionMs: card.publishedVersionMs,
        });
        setUnpublishOpen(true);
      },
    }] : []),
  ];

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
          {canOpenSource ? (
            <Button variant="ghost" size="sm" className="feed-card__locate"
              aria-label={`在对话中查看：${card.message}`}
              onClick={stopAnd(() => actions.onOpenSource?.(card.blockKey))}>
              <Icon name="arrow-right" />
            </Button>
          ) : null}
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

        {card.sourceMessage ? (
          <blockquote className="feed-card__quote" data-quote-id={card.sourceMessage.messageId}>
            <span className="feed-card__quote-label">引用自 {card.sourceMessage.authorName}</span>
            <span className="feed-card__quote-text">{card.sourceMessage.excerpt}</span>
          </blockquote>
        ) : null}

        {card.remoteOnly ? <p className="feed-card__time-text">请在原设备上操作</p> : null}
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

            {menuItems.length > 0 ? (
              <FeedMenu key={card.blockKey} label="动态菜单"
                bookmark={actions.onToggleSave ? { saved: card.saved, pending: card.pending.save || card.pending.unpublish } : undefined}
                items={menuItems} />
            ) : null}
          </div>
        ) : null}
      </div>

      {unpublishOpen && canUnpublish ? (
        <ConfirmDialog
          open
          title="下架这条动态？"
          body="下架后，动态列表将不再显示这条内容。聊天里的原文和引用仍可见。"
          confirmLabel="确认下架"
          tone="danger"
          confirmDisabled={card.pending.unpublish}
          onCancel={() => {
            setUnpublishOpen(false);
            setUnpublishConfirmation(null);
          }}
          onConfirm={() => {
            setUnpublishOpen(false);
            if (!card.pending.unpublish) {
              if (unpublishConfirmation
                && Number.isFinite(unpublishConfirmation.publishedAtMs)
                && Number.isFinite(unpublishConfirmation.publishedVersionMs)) {
                actions.onUnpublish?.(card.blockKey, unpublishConfirmation);
              } else {
                actions.onUnpublish?.(card.blockKey);
              }
            }
          }}
        />
      ) : null}

      {card.replies !== null ? (
        <FeedBlockReplies blockKey={card.blockKey} replies={card.replies} actions={actions} />
      ) : null}
    </article>
  );
}
