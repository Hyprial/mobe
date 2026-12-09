/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.5, layer A):
 * - The stream renders time separators, event lines and message rows in history order.
 * - Older pages: reaching the top asks for the next page once while none is loading, and the 加载更多消息 button
 *   stays as the keyboard path. Both call the same `onLoadOlder`; without it neither is drawn.
 * - The stream keeps to the newest message while the reader is at the bottom; reading older rows is not
 *   interrupted by a poll that adds nothing, or by a new message.
 */
import { useLayoutEffect, useRef } from 'react';
import { Button } from '../../../../components/primitives';
import { MessageRow } from './MessageRow';
import type { ChatItem } from './message-view-model';

const NEAR_BOTTOM_PX = 48;
const NEAR_TOP_PX = 24;

export interface MessageListProps {
  readonly items: readonly ChatItem[];
  readonly canLoadOlder: boolean;
  readonly loadingOlder: boolean;
  readonly historyNotice: string | null;
  readonly onLoadOlder?: () => void;
  readonly onOpenReference: (ref: string) => void;
  readonly onQuote?: (messageId: string) => void;
}

export function MessageList({
  items, canLoadOlder, loadingOlder, historyNotice, onLoadOlder, onOpenReference, onQuote,
}: MessageListProps) {
  const scroller = useRef<HTMLDivElement>(null);
  const pinned = useRef(true);
  const lastId = items[items.length - 1]?.id ?? null;

  useLayoutEffect(() => {
    const node = scroller.current;
    if (node && pinned.current) node.scrollTop = node.scrollHeight;
  }, [lastId]);

  const loadOlder = canLoadOlder && onLoadOlder ? onLoadOlder : undefined;

  return (
    <div
      ref={scroller}
      className="chat-stream"
      onScroll={(event) => {
        const node = event.currentTarget;
        pinned.current = node.scrollHeight - node.scrollTop - node.clientHeight <= NEAR_BOTTOM_PX;
        if (node.scrollTop <= NEAR_TOP_PX && loadOlder && !loadingOlder) loadOlder();
      }}
    >
      {loadOlder && (
        <div className="chat-stream__older">
          <Button variant="ghost" size="sm" loading={loadingOlder} disabled={loadingOlder} onClick={loadOlder}>
            加载更多消息
          </Button>
        </div>
      )}
      {historyNotice && <p className="chat-stream__notice" role="status">{historyNotice}</p>}
      <ol className="chat-stream__list" aria-label="消息">
        {items.map(item => {
          if (item.kind === 'time') {
            return <li key={item.id} className="chat-stream__time" role="separator" aria-label={item.label}>{item.label}</li>;
          }
          if (item.kind === 'event') {
            return <li key={item.id} className="chat-stream__event" data-message-id={item.id}>{item.text}</li>;
          }
          return <MessageRow key={item.id} item={item} onOpenReference={onOpenReference} onQuote={onQuote} />;
        })}
      </ol>
    </div>
  );
}
