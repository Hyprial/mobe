/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.3, §1.5, §1.19a, layer A):
 * - One message row renders its model only. Mine sit right in a light bubble; others sit left with an avatar, and in
 *   a group the first of a run carries the author's name.
 * - A `mobe://` reference is a button that hands the string unchanged to `onOpenReference`; P5 resolves it.
 * - Delivery stays on the row: 发送中…, 发送失败, 结果未知. A row held without its body says so instead of
 *   showing an empty bubble.
 * - The reply control is drawn only when `onQuote` is given (a group the reader can post to); a direct chat has no
 *   reply until the contract records one (P1-plan §1.8).
 * - (layer B) A mention is a green `@Name` token. A quoted message is a button 查看原消息 that asks the stream to
 *   find the original and highlight it; a highlighted row carries `chat-message--highlight`.
 * - (#2663) The states and reactions come from the daemon; `onReact` and `onResend` are given only when it takes
 *   them, and without them the row has neither control.
 */
import { useState } from 'react';
import { Avatar, defaultMobeLook } from '../../../../components/avatar';
import { Button, Icon, TruncatedText } from '../../../../components/primitives';
import type { MessageItemModel, TextSegment } from './message-view-model';
import { TaskHint, type TaskHintProps } from '../assistant/TaskHint';
import { ReactionChips, ReactionPicker, useLongPress, type OnReact } from './MessageReactions';
import { RecapCard } from './RecapCard';
import type { RecapActions } from './recap-model';

const RECEIPT_COPY = { delivered: '已送达对方设备', expired: '已过期，送达未确认', unconfirmed: '送达未确认' } as const;
const DELIVERY_COPY = { pending: '发送中…', failed: '发送失败', unknown: '待核对' } as const;

function renderText(segments: readonly TextSegment[], onOpenReference: (ref: string) => void) {
  return segments.map((segment, index) => {
    if (segment.kind === 'reference') {
      return (
        <Button key={index} variant="text" size="sm" className="chat-message__ref" onClick={() => onOpenReference(segment.ref)}>
          {segment.ref}
        </Button>
      );
    }
    if (segment.kind === 'mention') return <span key={index} className="chat-message__mention">@{segment.name}</span>;
    return <span key={index}>{segment.text}</span>;
  });
}

export interface MessageRowProps {
  readonly hint?: TaskHintProps;
  readonly item: MessageItemModel;
  readonly onOpenReference: (ref: string) => void;
  readonly onQuote?: (messageId: string) => void;
  readonly onLocate?: (messageId: string) => void;
  readonly onReact?: OnReact;
  readonly onResend?: (messageId: string) => void;
  readonly highlighted?: boolean;
  readonly recapActions: RecapActions;
}

export function MessageRow({ item, hint, onOpenReference, onQuote, onLocate, onReact, onResend, highlighted, recapActions }: MessageRowProps) {
  const [picking, setPicking] = useState(false);
  const reactable = onReact !== undefined && !item.recap && !item.delivery;
  const longPress = useLongPress(reactable ? () => setPicking(true) : undefined);
  const mine = item.author === 'me';
  const inlineMentions = new Set(item.segments.flatMap(segment => segment.kind === 'mention' ? [segment.name] : []));
  const additionalMentions = [...new Set(item.mentions)].filter(name => name && !inlineMentions.has(name));
  const className = `chat-message chat-message--${item.author}${highlighted ? ' chat-message--highlight' : ''}`;
  if (item.delivery === 'unknown') {
    return (
      <li className={className}>
        <span className="chat-message__delivery chat-message__delivery--unknown" role="status">{DELIVERY_COPY.unknown}</span>
      </li>
    );
  }
  return (
    <li className={className} data-message-id={item.id} data-author={item.author}>
      {!mine && (
        <span className="chat-message__avatar">
          <Avatar subject={{ kind: item.authorId?.startsWith('user:') ? 'person' : 'agent',
            name: item.authorName, look: defaultMobeLook(item.authorId ?? item.authorName) }}
            size={28} decorative />
        </span>
      )}
      <div className="chat-message__body">
        {item.showAuthor && <span className="chat-message__author">{item.authorName}</span>}
        {item.quote && (
          <Button variant="ghost" size="sm" className="chat-message__quote" data-quote-id={item.quote.messageId}
            aria-label={`查看原消息：${item.quote.authorName}`} disabled={!onLocate}
            onClick={() => { if (item.quote) onLocate?.(item.quote.messageId); }}>
            <TruncatedText className="chat-message__quote-author">{item.quote.authorName}</TruncatedText>
            <TruncatedText className="chat-message__quote-text">{item.quote.excerpt}</TruncatedText>
          </Button>
        )}
        {item.recap ? (
          <RecapCard key={item.recap.blockId} item={item.recap} text={item.text} actions={recapActions}>
            {renderText(item.segments, onOpenReference)}
          </RecapCard>
        ) : (
          <div className={`chat-message__bubble${reactable ? ' chat-message__bubble--reactable' : ''}`} {...longPress}>
            {item.bodyNotRecorded
              ? <span className="chat-message__missing">这条消息没有保存正文。</span>
              : renderText(item.segments, onOpenReference)}
            {additionalMentions.length > 0 && <div className="chat-message__mentions">
              {additionalMentions.map(name => <span key={name} className="chat-message__mention">@{name}</span>)}
            </div>}
          </div>
        )}
        {hint && <TaskHint key={hint.owner} {...hint} />}
        {item.reactions && !item.recap && (
          <ReactionChips messageId={item.id} reactions={item.reactions} readerId={item.readerId} onReact={onReact} />
        )}
        {(item.delivery || item.receipt || item.states?.length || reactable || onQuote) && (
          <div className="chat-message__meta">
            {item.receipt && <span className="chat-message__receipt">{RECEIPT_COPY[item.receipt]}</span>}
            {item.states?.map(line => (
              <span key={line.text} className={`chat-message__state chat-message__state--${line.tone}`}>
                {line.text}
                {line.resend && onResend && (
                  <Button variant="text" size="sm" className="chat-message__resend" onClick={() => onResend(item.id)}>重新发送</Button>
                )}
              </span>
            ))}
            {item.delivery && (
              <span className={`chat-message__delivery chat-message__delivery--${item.delivery}`}
                role={item.delivery === 'failed' ? 'alert' : 'status'}>
                {DELIVERY_COPY[item.delivery]}
              </span>
            )}
            {onQuote && !item.delivery && !item.bodyNotRecorded && (
              <Button variant="text" size="sm" className="chat-message__reply" aria-label={item.replyLabel}
                leadingIcon={<Icon name="reply" size="sm" />} onClick={() => onQuote(item.id)}>
                回复
              </Button>
            )}
            {reactable && onReact && (
              <ReactionPicker text={item.text} open={picking} onOpenChange={setPicking}
                onPick={label => onReact(item.id, label, true)} />
            )}
          </div>
        )}
      </div>
    </li>
  );
}
