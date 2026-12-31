/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §1.1, §1.5, layer A):
 * - The stream renders time separators, event lines and message rows in history order.
 * - Older pages: reaching the top asks for the next page once while none is loading, and the 加载更多消息 button
 *   stays as the keyboard path. Both call the same `onLoadOlder`; without it neither is drawn.
 * - The stream keeps to the newest message while the reader is at the bottom; reading older rows is not
 *   interrupted by a poll that adds nothing, or by a new message.
 * - (layer B, P1-plan §1.8, §1.8a) Finding a message (a quote's original, or the route's `focusMessageId`): a row
 *   in the window is scrolled to and highlighted for a moment; otherwise older pages are read one at a time
 *   until it appears. When the history has no older page, or a page adds nothing, the stream returns to the
 *   newest message and says 找不到这条消息 in place. The route is not changed.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Button } from '../../../../components/primitives';
import { firstTaskReply, type TaskHintProps } from '../assistant/TaskHint';
import { MessageDetails, MessageSearch, readable } from './MessageTools';
import { MessageRow } from './MessageRow';
import type { RecheckMessage } from './recheck-message';
import type { ChatItem } from './message-view-model';
import type { RecapActions } from './recap-model';

const NEAR_BOTTOM_PX = 48;
const NEAR_TOP_PX = 24;
const HIGHLIGHT_MS = 2400;

export interface MessageListProps {
  readonly topic?: string;
  readonly onRecheck?: RecheckMessage;
  readonly scope?: string;
  readonly assistantOwner?: string;
  readonly onCreateAssistant?: TaskHintProps['create'];
  readonly items: readonly ChatItem[];
  readonly canLoadOlder: boolean;
  readonly loadingOlder: boolean;
  readonly historyNotice: string | null;
  readonly onLoadOlder?: () => void;
  readonly onLatestVisible?: () => void;
  readonly onOpenReference: (ref: string) => void;
  readonly onQuote?: (messageId: string) => void;
  readonly focusMessageId?: string | null;
  readonly recapActions: RecapActions;
}

function rowOf(root: HTMLElement | null, messageId: string): HTMLElement | undefined {
  if (!root) return undefined;
  return Array.from(root.querySelectorAll<HTMLElement>('[data-message-id]'))
    .find(node => node.getAttribute('data-message-id') === messageId);
}

export function MessageList({
  items, topic, onRecheck, scope, canLoadOlder, loadingOlder, historyNotice, onLoadOlder, onLatestVisible, onOpenReference, onQuote,
  focusMessageId, recapActions, assistantOwner, onCreateAssistant,
}: MessageListProps) {
  const [inspected, inspect] = useState<{ id: string; scope?: string } | null>(null);
  const close = useCallback(() => inspect(null), []);
  const target = topic && inspected && inspected.scope === scope
    ? items.find(item => item.id === inspected.id) : undefined;
  useLayoutEffect(() => {
    if (inspected && (!target || !readable(target))) close();
  }, [target, inspected, close]);
  const hint = assistantOwner && onCreateAssistant ? firstTaskReply(items) : null;
  const scroller = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLOListElement>(null);
  const pinned = useRef(true);
  const lastViewport = useRef<{ height: number; top: number } | null>(null);
  const askedAt = useRef<number | null>(null);
  const [locating, setLocating] = useState<string | null>(null);
  const [highlight, setHighlight] = useState<string | null>(null);
  const [missing, setMissing] = useState(false);
  const lastId = items[items.length - 1]?.id ?? null;
  const loadOlder = canLoadOlder && onLoadOlder ? onLoadOlder : undefined;

  useLayoutEffect(() => {
    const node = scroller.current;
    if (node && pinned.current) node.scrollTop = node.scrollHeight;
  }, [lastId]);

  useLayoutEffect(() => {
    const node = scroller.current;
    const rows = list.current;
    if (!node || !rows || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => {
      if (pinned.current) node.scrollTop = node.scrollHeight;
      lastViewport.current = { height: node.clientHeight, top: node.scrollTop };
    });
    observer.observe(node);
    observer.observe(rows);
    return () => observer.disconnect();
  }, []);

  const locate = useCallback((messageId: string) => {
    askedAt.current = null;
    setMissing(false);
    setLocating(messageId);
  }, []);

  useEffect(() => {
    if (focusMessageId) locate(focusMessageId);
  }, [focusMessageId, locate]);

  useEffect(() => {
    if (!locating) return;
    if (items.some(item => item.kind === 'message' && item.id === locating)) {
      pinned.current = false;
      rowOf(scroller.current, locating)?.scrollIntoView?.({ block: 'center' });
      setHighlight(locating);
      setLocating(null);
      return;
    }
    if (loadingOlder) return;
    if (loadOlder && askedAt.current !== items.length) {
      askedAt.current = items.length;
      loadOlder();
      return;
    }
    setLocating(null);
    setMissing(true);
    pinned.current = true;
    const node = scroller.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [locating, items, loadingOlder, loadOlder]);

  useEffect(() => {
    if (!onLatestVisible || focusMessageId || locating) return;
    const visible = () => {
      if (pinned.current && document.visibilityState !== 'hidden') onLatestVisible();
    };
    visible();
    document.addEventListener('visibilitychange', visible);
    return () => document.removeEventListener('visibilitychange', visible);
  }, [focusMessageId, lastId, locating, onLatestVisible]);

  useEffect(() => {
    if (!highlight) return undefined;
    const timer = setTimeout(() => setHighlight(null), HIGHLIGHT_MS);
    return () => clearTimeout(timer);
  }, [highlight]);

  return (
    <>
      {topic && <MessageSearch key={scope} items={items} locate={locate} older={loadOlder} busy={loadingOlder} />}
      {topic && target && readable(target) && <MessageDetails key={target.id} recheck={onRecheck} item={target} topic={topic} close={close} />}
      <div
        ref={scroller}
        className="chat-stream"
        onScroll={(event) => {
          const node = event.currentTarget;
          const previous = lastViewport.current;
          if (pinned.current && previous && node.clientHeight < previous.height && node.scrollTop >= previous.top) {
            node.scrollTop = node.scrollHeight;
          }
          lastViewport.current = { height: node.clientHeight, top: node.scrollTop };
          pinned.current = node.scrollHeight - node.scrollTop - node.clientHeight <= NEAR_BOTTOM_PX;
          if (pinned.current && !locating && document.visibilityState !== 'hidden') onLatestVisible?.();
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
        <ol ref={list} className="chat-stream__list" aria-label="消息">
          {items.map(item => {
            if (item.kind === 'time') {
              return <li key={item.id} className="chat-stream__time" role="separator" aria-label={item.label}>{item.label}</li>;
            }
            if (item.kind === 'event') {
              return <li key={item.id} className="chat-stream__event" data-message-id={item.id}>
                {item.bodyNotRecorded ? '这条消息没有保存正文。' : item.text}
              </li>;
            }
            return (
              <MessageRow key={item.id} item={item} onInspect={topic && readable(item) ? id => inspect({ id, scope }) : undefined}
                hint={hint?.id === item.id && assistantOwner && onCreateAssistant
                  ? { owner: assistantOwner, create: onCreateAssistant, task: hint.task } : undefined} onOpenReference={onOpenReference} onQuote={onQuote}
                onLocate={locate} highlighted={highlight === item.id} recapActions={recapActions} />
            );
          })}
        </ol>
        {missing && <p className="chat-stream__locate" role="status">找不到这条消息</p>}
      </div>
    </>
  );
}
