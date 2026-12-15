/**
 * Decision record (GUI rework F, 2026-12-08; F-interfaces.md §2.1):
 * - An anchored popover sits under its trigger. Escape and a press outside close it, and focus goes back to
 *   the trigger. On a phone the same content is shown as a bottom sheet by CSS; the behaviour is the same.
 * - The trigger stays in the tab order while open; the shell owns which popover is open, this only reports
 *   that it should close.
 */
import { useEffect, useRef, type ReactNode } from 'react';

export interface AnchoredProps {
  readonly open: boolean;
  readonly onClose: () => void;
  readonly trigger: ReactNode;
  readonly children?: ReactNode;
  readonly placement?: 'below-start' | 'below-end' | 'above-start';
  readonly className?: string;
}

export function Anchored({ open, onClose, trigger, children, placement = 'below-start', className }: AnchoredProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    if (!open) return undefined;
    const root = rootRef.current;
    const returnFocus = () => root?.querySelector<HTMLElement>('[data-anchor-trigger] button, [data-anchor-trigger] [tabindex]')?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      event.preventDefault();
      onCloseRef.current();
      returnFocus();
    };
    const onPointer = (event: PointerEvent | MouseEvent) => {
      if (root && event.target instanceof Node && root.contains(event.target)) return;
      onCloseRef.current();
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onPointer);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onPointer);
    };
  }, [open]);

  return (
    <div ref={rootRef} className={['app-anchored', className].filter(Boolean).join(' ')}>
      <div data-anchor-trigger="">{trigger}</div>
      {open && children ? <div className={`app-popover app-anchored__layer app-anchored__layer--${placement}`}>{children}</div> : null}
    </div>
  );
}
