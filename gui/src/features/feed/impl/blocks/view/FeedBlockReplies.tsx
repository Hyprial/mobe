/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.5, B07, B12, D03):
 * - Renders inline replies and the continuation composer for a feed post from `FeedRepliesViewModel`.
 * - Stops click propagation at the section boundary so interactions inside replies never trigger card navigation.
 * - Composer follows the three model states: `null` renders nothing, `not-member` shows `FEED_COPY.replyNotMember`,
 *   and `open` shows the optional directed-reply preview, controlled draft textarea, submit button and inline notice.
 * - A failed replies read offers 「重试」 only when the model says the read may be retried and a retry action exists.
 */
import { Avatar } from '../../../../../components/avatar';
import { Button, ErrorState, Icon, IconButton, LoadingState } from '../../../../../components/primitives';
import { FEED_COPY } from '../feed-blocks-outcomes';
import type { FeedActions, FeedRepliesViewModel } from '../feed-blocks-view-model';

export interface FeedRepliesProps {
  readonly blockKey: string;
  readonly replies: FeedRepliesViewModel;
  readonly actions: FeedActions;
}

/** Inline replies list and continuation composer rendered beneath an expanded feed card. */
export function FeedBlockReplies({ blockKey, replies, actions }: FeedRepliesProps) {
  return (
    <section
      className="feed-replies"
      aria-label="评论"
      onClick={(event) => event.stopPropagation()}
    >
      {replies.status === 'loading' ? <LoadingState className="feed-replies__state" /> : null}
      {replies.status === 'error' ? (
        <ErrorState
          className="feed-replies__state"
          message={replies.errorText ?? FEED_COPY.repliesFailed}
          retryable={replies.retryable && actions.onRetryReplies !== undefined}
          onRetry={() => actions.onRetryReplies?.(blockKey)}
        />
      ) : null}
      {replies.status === 'ready' && replies.items.length > 0 ? (
        <ul className="feed-replies__list">
          {replies.items.map((item) => (
            <li key={item.messageId} className="feed-reply">
              <Avatar subject={item.avatar} size={24} decorative />
              <div className="feed-reply__body">
                <div className="feed-reply__head">
                  <span className="feed-reply__author">{item.author}</span>
                  {actions.onOpenComment ? (
                    <Button
                      variant="text"
                      size="compact"
                      className="feed-reply__trigger"
                      onClick={() => actions.onOpenComment?.(blockKey, item.messageId)}
                    >
                      查看原消息
                    </Button>
                  ) : null}
                  {actions.onReplyTo ? (
                    <Button
                      variant="text"
                      size="compact"
                      className="feed-reply__trigger"
                      onClick={() => actions.onReplyTo?.(blockKey, { messageId: item.messageId, author: item.author })}
                    >
                      <Icon name="reply" size="sm" />
                      <span>回复</span>
                    </Button>
                  ) : null}
                </div>
                {item.quote ? <blockquote className="feed-reply__quote">{item.quote}</blockquote> : null}
                <p className="feed-reply__text">{item.text}</p>
              </div>
            </li>
          ))}
        </ul>
      ) : null}

      {replies.composer?.mode === 'not-member' ? (
        <p className="feed-replies__not-member">{FEED_COPY.replyNotMember}</p>
      ) : null}

      {replies.composer?.mode === 'open' ? (
        <div className="feed-composer">
          {replies.composer.replyTo ? (
            <div className="feed-composer__reply-to">
              <span className="feed-composer__reply-label">回复 {replies.composer.replyTo.author}</span>
              {actions.onReplyTo ? (
                <IconButton
                  icon="x"
                  label="取消回复"
                  onClick={() => actions.onReplyTo?.(blockKey, null)}
                />
              ) : null}
            </div>
          ) : null}
          <div className="feed-composer__row">
            <textarea
              className="feed-composer__input ui-native-control"
              aria-label="续写这段对话"
              placeholder="续写这段对话"
              rows={2}
              value={replies.composer.draft}
              disabled={replies.composer.busy}
              onChange={(event) => actions.onDraftChange?.(blockKey, event.target.value)}
            />
            {actions.onSubmitReply ? (
              <Button
                variant="primary"
                size="sm"
                disabled={replies.composer.busy}
                loading={replies.composer.busy}
                onClick={() => actions.onSubmitReply?.(blockKey)}
              >
                续写
              </Button>
            ) : null}
          </div>
          {replies.composer.notice ? (
            <p
              className="feed-composer__notice"
              role="status"
              aria-live="polite"
              data-inline-feedback="state"
            >
              {replies.composer.notice}
            </p>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
