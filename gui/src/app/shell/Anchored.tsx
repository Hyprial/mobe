/**
 * Decision record (GUI rework F, 2026-12-08; F-interfaces.md §2.1):
 * - An anchored popover sits under its trigger. Escape and a press outside close it, and focus goes back to
 *   the trigger. On a phone the same content is shown as a bottom sheet by CSS; the behaviour is the same.
 * - The trigger stays in the tab order while open; the shell owns which popover is open, this only reports
 *   that it should close.
 * Decision record (GUI refresh batch 2, 2026-12-20; #1318 C08, #1342):
 * - The layer enters through the shared Motion module: `dropdown` (4px down from the anchor) below a trigger,
 *   `popover` (4px up) above one, `sheet` (8px up) on a phone. Reduced motion renders the final state.
 *   The closing layer is inert and hidden from assistive technology at once; only its fade remains.
 * - A press outside is a `pointerdown`, so a touch closes it as a mouse press does.
 * - Opened from the keyboard, focus moves into content that did not take focus itself (menus and search
 *   own their focus, including a menu still waiting for its items). When the layer closes while focus was
 *   inside it (Escape, a selection, a menu item that opened a dialog), focus returns to the trigger, so it
 *   never falls to the page body.
 * - Reopened during its exit, the layer element is reused but its content mounts afresh (keyed per opening),
 *   so a menu focuses its first item again instead of reviving the closing content.
 * - The root carries `data-focus-return`: a dialog opened from inside the layer returns focus to this trigger
 *   when the element that opened it has gone with the layer.
 */
import { Fragment, useEffect, useLayoutEffect, useRef, type ReactNode } from 'react';
import { Presence } from '../../components/motion';
import { useCompactLayout } from './use-compact-layout';

export interface AnchoredProps {
  readonly open: boolean;
  readonly onClose: () => void;
  readonly trigger: ReactNode;
  readonly children?: ReactNode;
  readonly placement?: 'below-start' | 'below-end' | 'above-start';
  readonly className?: string;
}

const FOCUSABLE = 'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function liveLayer(root: HTMLElement | null): HTMLElement | null {
  return root?.querySelector<HTMLElement>(':scope > .app-anchored__layer:not([inert])') ?? null;
}

function triggerOf(root: HTMLElement | null): HTMLElement | null {
  return root?.querySelector<HTMLElement>('[data-anchor-trigger] button, [data-anchor-trigger] [tabindex]') ?? null;
}

export function Anchored({ open, onClose, trigger, children, placement = 'below-start', className }: AnchoredProps) {
  const rootRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const focusInside = useRef(false);
  const compact = useCompactLayout();
  const shown = open && Boolean(children);
  const openingCount = useRef(0);
  const previousShown = useRef(shown);
  if (previousShown.current !== shown) {
    previousShown.current = shown;
    if (shown) openingCount.current += 1;
  }

  useLayoutEffect(() => {
    const root = rootRef.current;
    if (shown) {
      const layer = liveLayer(root);
      const anchor = root?.querySelector('[data-anchor-trigger]');
      const active = document.activeElement;
      if (layer && anchor && !layer.querySelector('[role="menu"]') && active instanceof Node && anchor.contains(active)) {
        layer.querySelector<HTMLElement>(FOCUSABLE)?.focus({ preventScroll: true });
      }
      focusInside.current = Boolean(layer && layer.contains(document.activeElement));
      return;
    }
    if (!focusInside.current) return;
    focusInside.current = false;
    const active = document.activeElement;
    if (!active || active === document.body || (root && root.contains(active))) triggerOf(root)?.focus({ preventScroll: true });
  }, [shown]);

  useEffect(() => {
    if (!open) return undefined;
    const root = rootRef.current;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      event.preventDefault();
      focusInside.current = false;
      onCloseRef.current();
      triggerOf(root)?.focus({ preventScroll: true });
    };
    const onPointer = (event: PointerEvent) => {
      if (root && event.target instanceof Node && root.contains(event.target)) return;
      onCloseRef.current();
    };
    const onFocusIn = (event: FocusEvent) => {
      focusInside.current = Boolean(event.target instanceof Node && liveLayer(root)?.contains(event.target));
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('pointerdown', onPointer);
    document.addEventListener('focusin', onFocusIn);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('pointerdown', onPointer);
      document.removeEventListener('focusin', onFocusIn);
    };
  }, [open]);

  const preset = compact ? 'sheet' : placement === 'above-start' ? 'popover' : 'dropdown';
  return (
    <div ref={rootRef} className={['app-anchored', className].filter(Boolean).join(' ')} data-focus-return="">
      <div data-anchor-trigger="">{trigger}</div>
      <Presence present={shown} id="layer" preset={preset}
        className={`app-popover app-anchored__layer app-anchored__layer--${placement}`}><Fragment key={openingCount.current}>{children}</Fragment></Presence>
    </div>
  );
}
