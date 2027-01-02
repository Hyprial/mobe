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
 */
import { useContext, useEffect, useId, useRef, useState } from 'react';
import { DirectPeer } from './direct-peer';
import { Avatar, defaultMobeLook } from '../../../../components/avatar';
import { Button, IconButton, Icon, Menu, TruncatedText, type MenuItem } from '../../../../components/primitives';
import type { MessageItemModel, TextSegment } from './message-view-model';
import { TaskHint, type TaskHintProps } from '../assistant/TaskHint';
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
  readonly onInspect?: (id: string) => void;
  readonly highlighted?: boolean;
  readonly recapActions: RecapActions;
}

export function MessageRow({ item, hint, onOpenReference, onQuote, onLocate, onInspect, highlighted, recapActions }: MessageRowProps) {
  const mine = item.author === 'me';
  const peer = useContext(DirectPeer);
  const inlineMentions = new Set(item.segments.flatMap(segment => segment.kind === 'mention' ? [segment.name] : []));
  const additionalMentions = [...new Set(item.mentions)].filter(name => name && !inlineMentions.has(name));
  const className = `chat-message chat-message--${item.author}${highlighted ? ' chat-message--highlight' : ''}`;
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRoot = useRef<HTMLDivElement>(null);
  const menuId = useId();
  const canPublish = Boolean(onQuote && !item.delivery && !item.bodyNotRecorded && !item.recap && recapActions.onOpenPublication);
  useEffect(() => {
    if (!menuOpen) return undefined;
    const dismiss = (event: Event) => {
      if (!menuRoot.current?.contains(event.target as Node)) setMenuOpen(false);
    };
    document.addEventListener('pointerdown', dismiss);
    document.addEventListener('focusin', dismiss);
    return () => {
      document.removeEventListener('pointerdown', dismiss);
      document.removeEventListener('focusin', dismiss);
    };
  }, [menuOpen]);
  const operationItems: MenuItem[] = [
    ...(canPublish ? [{ id: 'publication', icon: 'share' as const, label: '引用到动态', onSelect: () => {
      setMenuOpen(false);
      recapActions.onOpenPublication?.(item.id);
    } }] : []),
    ...(onInspect ? [{ id: 'details', icon: 'info' as const, label: '消息详情', onSelect: () => {
      setMenuOpen(false);
      onInspect(item.id);
    } }] : []),
  ];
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
          <Avatar subject={peer.avatar ?? { kind: item.authorId?.startsWith('user:') ? 'person' : 'agent',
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
          <div className="chat-message__bubble">
            {item.bodyNotRecorded
              ? <span className="chat-message__missing">这条消息没有保存正文。</span>
              : renderText(item.segments, onOpenReference)}
            {additionalMentions.length > 0 && <div className="chat-message__mentions">
              {additionalMentions.map(name => <span key={name} className="chat-message__mention">@{name}</span>)}
            </div>}
          </div>
        )}
        {peer.replyId === item.id && peer.onNewGroup && <Button size="sm" variant="secondary" onClick={peer.onNewGroup}>新建群聊</Button>}
        {hint && <TaskHint key={hint.owner} {...hint} />}
        {(item.delivery || item.receipt || onQuote || onInspect) && (
          <div className="chat-message__meta">
            {item.receipt && <span className="chat-message__receipt">{RECEIPT_COPY[item.receipt]}</span>}
            {item.delivery && (
              <span className={`chat-message__delivery chat-message__delivery--${item.delivery}`}
                role={item.delivery === 'failed' ? 'alert' : 'status'}>
                {DELIVERY_COPY[item.delivery]}
              </span>
            )}
            {operationItems.length > 0 ? (
              <div ref={menuRoot} className="chat-message__operations">
                <IconButton icon="dots-three" label="消息操作" expanded={menuOpen} controls={menuOpen ? menuId : undefined}
                  onClick={() => setMenuOpen(value => !value)} />
                {menuOpen ? <div id={menuId} className="chat-message__operations-menu"><Menu label="消息操作" autoFocus items={operationItems} /></div> : null}
              </div>
            ) : null}
            {onQuote && !item.delivery && !item.bodyNotRecorded && (
              <Button variant="text" size="sm" className="chat-message__reply" aria-label={item.replyLabel}
                leadingIcon={<Icon name="reply" size="sm" />} onClick={() => onQuote(item.id)}>
                回复
              </Button>
            )}
          </div>
        )}
      </div>
    </li>
  );
}
