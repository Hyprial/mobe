/**
 * One swipe belongs to the first input stream that starts it. Touch-capable browsers can deliver
 * both streams for a single contact. Suppress the synthetic click only after a horizontal swipe.
 */
import { useRef, type HTMLAttributes } from 'react';

interface GuideGesturesInput {
  readonly enabled: boolean;
  readonly onStep: (delta: -1 | 1) => void;
}

type Point = { readonly clientX: number; readonly clientY: number };
type Source = number | 'touch';

export function useGuideGestures({ enabled, onStep }: GuideGesturesInput): HTMLAttributes<HTMLElement> {
  const gesture = useRef<{ source: Source; x: number; y: number } | null>(null);
  const wheel = useRef({ distance: 0, lastStep: 0, direction: 0 });
  const suppressUntil = useRef(0);

  function start(source: Source, target: EventTarget, point?: Point) {
    if (!point || gesture.current || !enabled) return;
    if (target instanceof Element && target.closest('.collab-guide__close, .collab-guide__dots')) return;
    gesture.current = { source, x: point.clientX, y: point.clientY };
  }

  function finish(source: Source, point?: Point) {
    const origin = gesture.current;
    if (!origin || origin.source !== source) return;
    gesture.current = null;
    if (!point || !enabled) return;
    const dx = point.clientX - origin.x;
    const dy = point.clientY - origin.y;
    if (Math.abs(dx) < 32 || Math.abs(dx) <= 1.2 * Math.abs(dy)) return;
    suppressUntil.current = Date.now() + 300;
    onStep(dx < 0 ? 1 : -1);
  }

  return {
    onPointerDown(event) {
      if (event.pointerType !== 'mouse' || event.button === 0) {
        start(event.pointerId, event.target, event);
      }
    },
    onPointerUp: event => finish(event.pointerId, event),
    onPointerCancel: event => finish(event.pointerId),
    onTouchStart: event => start('touch', event.target, event.touches[0]),
    onTouchEnd: event => finish('touch', event.changedTouches[0]),
    onTouchCancel: () => finish('touch'),
    onClickCapture(event) {
      if (Date.now() >= suppressUntil.current) return;
      suppressUntil.current = 0;
      event.preventDefault();
      event.stopPropagation();
    },
    onWheel(event) {
      if (!enabled || event.ctrlKey) return;
      const delta = Math.abs(event.deltaY) >= Math.abs(event.deltaX) ? event.deltaY : event.deltaX;
      if (!delta) return;
      const dir = delta > 0 ? 1 : -1;
      const current = wheel.current;
      const now = Date.now();
      const discrete = event.deltaMode !== 0 || Math.abs(delta) >= 40;
      if (dir !== current.direction) current.distance = 0;
      else if (!discrete && now - current.lastStep < 180) return;
      current.distance += delta;
      current.direction = dir;
      if (!discrete && Math.abs(current.distance) < 24) return;
      current.distance = 0;
      current.lastStep = now;
      onStep(dir);
    },
    onKeyDown(event) {
      if (!enabled) return;
      const forward = event.key === 'ArrowRight' || event.key === 'ArrowDown';
      if (!forward && event.key !== 'ArrowLeft' && event.key !== 'ArrowUp') return;
      event.preventDefault();
      onStep(forward ? 1 : -1);
    },
  };
}
