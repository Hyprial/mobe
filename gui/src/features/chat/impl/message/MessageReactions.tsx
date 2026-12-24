/**
 * Decision record (message reactions, #2663, 2026-12-24; design conversation-files-2026-12-24, GUI):
 * - Four reactions; 赞 is the like that recaps already have. A label this version does not know is kept by the
 *   daemon and not drawn.
 * - The chips show who chose what as a count; pressing a chip sets or clears the reader's own. Without `onReact`
 *   they are plain text and there is no picker.
 * - The picker opens from the 加表情 button, shown while the pointer is on the message, and on a touch screen from a
 *   long press on the bubble; there the button stays for the keyboard and screen readers only. It takes no room in
 *   the row, so the states stay at the edge of the bubble. A long press no longer selects text, so the picker offers
 *   复制文字 in its place.
 * - The picker opens below the message, never over its text, and is scrolled into view under the last message.
 */
import { useEffect, useRef, useState, type PointerEvent } from 'react';
import { Button } from '../../../../components/primitives';
import type { MessageReaction } from '../../../../state/gui-view-model';

export const REACTIONS = [
  { label: 'like', emoji: '👍', name: '赞' },
  { label: 'heart', emoji: '❤️', name: '喜欢' },
  { label: 'smile', emoji: '😄', name: '开心' },
  { label: 'check', emoji: '✅', name: '完成' },
] as const;

export type OnReact = (messageId: string, label: string, on: boolean) => void;

const LONG_PRESS_MS = 450;
const MOVE_PX = 10;

/** Pointer handlers that call back when a finger rests on the element. */
export function useLongPress(onLongPress: (() => void) | undefined) {
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const start = useRef({ x: 0, y: 0 });
  const cancel = () => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  };
  useEffect(() => cancel, []);
  if (!onLongPress) return {};
  return {
    onPointerDown: (event: PointerEvent) => {
      cancel();
      if (event.pointerType !== 'touch') return;
      start.current = { x: event.clientX, y: event.clientY };
      timer.current = setTimeout(() => { timer.current = null; onLongPress(); }, LONG_PRESS_MS);
    },
    onPointerMove: (event: PointerEvent) => {
      if (Math.hypot(event.clientX - start.current.x, event.clientY - start.current.y) > MOVE_PX) cancel();
    },
    onPointerUp: cancel,
    onPointerCancel: cancel,
  };
}

export function ReactionChips({ messageId, reactions, readerId, onReact }: {
  readonly messageId: string;
  readonly reactions: readonly MessageReaction[];
  readonly readerId?: string;
  readonly onReact?: OnReact;
}) {
  const shown = REACTIONS.flatMap(reaction => {
    const by = reactions.find(item => item.label === reaction.label)?.by ?? [];
    return by.length ? [{ ...reaction, count: by.length, mine: readerId !== undefined && by.includes(readerId) }] : [];
  });
  if (!shown.length) return null;
  return (
    <div className="chat-reactions" role="group" aria-label="表情">
      {shown.map(({ label, emoji, name, count, mine }) => onReact ? (
        <Button key={label} variant="ghost" size="sm" className="chat-reactions__chip" aria-pressed={mine}
          aria-label={`${name}，${count} 个`} onClick={() => onReact(messageId, label, !mine)}>
          {emoji} {count}
        </Button>
      ) : (
        <span key={label} className="chat-reactions__chip" role="img" aria-label={`${name}，${count} 个`}>{emoji} {count}</span>
      ))}
    </div>
  );
}

export function ReactionPicker({ text, open, onOpenChange, onPick }: {
  readonly text: string;
  readonly open: boolean;
  readonly onOpenChange: (open: boolean) => void;
  readonly onPick: (label: string) => void;
}) {
  const root = useRef<HTMLDivElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  const [copyFailed, setCopyFailed] = useState(false);
  useEffect(() => {
    if (!open) return undefined;
    setCopyFailed(false);
    popover.current?.scrollIntoView?.({ block: 'nearest' });
    const outside = (event: Event) => {
      if (!root.current?.contains(event.target as Node)) onOpenChange(false);
    };
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      onOpenChange(false);
      root.current?.querySelector('button')?.focus();
    };
    document.addEventListener('pointerdown', outside);
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('pointerdown', outside);
      document.removeEventListener('keydown', escape);
    };
  }, [open, onOpenChange]);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(text);
      onOpenChange(false);
    } catch {
      setCopyFailed(true);
    }
  };
  return (
    <div ref={root} className="chat-reactions__picker" data-open={open || undefined}>
      <Button variant="text" size="sm" className="chat-reactions__add" aria-expanded={open}
        onClick={() => onOpenChange(!open)}>加表情</Button>
      {open && (
        <div ref={popover} className="chat-reactions__popover" role="group" aria-label="选择表情">
          {REACTIONS.map(({ label, emoji, name }) => (
            <Button key={label} variant="ghost" size="sm" className="chat-reactions__option" aria-label={name}
              onClick={() => { onOpenChange(false); onPick(label); }}>{emoji}</Button>
          ))}
          {text && <Button variant="ghost" size="sm" className="chat-reactions__copy" onClick={() => void copy()}>
            {copyFailed ? '复制失败' : '复制文字'}
          </Button>}
        </div>
      )}
    </div>
  );
}
