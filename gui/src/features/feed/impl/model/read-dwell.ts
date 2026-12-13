/**
 * Decision record (GUI rework P5, 2026-12-09; P5-plan §1.3 H07/H09, D02):
 * - An item counts as read only after it has been fully visible for 1200 ms without a break while the window has
 *   focus and no shell popover is open. Opening the page, a partly visible item and an item off screen clear
 *   nothing. Closing the gate (blur, popover) restarts every running count.
 * - Each id is reported once per tracker; a failed `feed.blocks.read` is not retried by the timer, the next page load
 *   reads the daemon's flag again.
 * - The tracker is plain timers so it is tested with fake timers; `useFullVisibility` is the only DOM part and
 *   does nothing where `IntersectionObserver` is missing (jsdom), so tests drive visibility through actions.
 * - `useFullVisibility` keeps the latest callback in a ref and observes again only when the element or the on/off
 *   state changes: the controller hands out new action functions on every render, and re-observing on each one
 *   reported "not visible" and restarted every running 1200 ms count whenever anything on the page rendered.
 */
import { useEffect, useRef, type RefObject } from 'react';

export const READ_DWELL_MS = 1200;
const FULLY_VISIBLE = 0.99;

export interface DwellTracker {
  readonly visible: (id: string, visible: boolean) => void;
  readonly setGate: (open: boolean) => void;
  readonly dispose: () => void;
}

export interface DwellOptions {
  readonly onDwell: (id: string) => void;
  readonly dwellMs?: number;
  readonly gate?: boolean;
}

export function createDwellTracker({ onDwell, dwellMs = READ_DWELL_MS, gate = true }: DwellOptions): DwellTracker {
  const shown = new Set<string>();
  const timers = new Map<string, ReturnType<typeof setTimeout>>();
  const done = new Set<string>();
  let open = gate;

  const stop = (id: string) => {
    const timer = timers.get(id);
    if (timer !== undefined) clearTimeout(timer);
    timers.delete(id);
  };
  const start = (id: string) => {
    if (!open || done.has(id) || timers.has(id)) return;
    timers.set(id, setTimeout(() => {
      timers.delete(id);
      if (!open || !shown.has(id) || done.has(id)) return;
      done.add(id);
      onDwell(id);
    }, dwellMs));
  };

  return {
    visible(id, visible) {
      if (visible) {
        shown.add(id);
        start(id);
      } else {
        shown.delete(id);
        stop(id);
      }
    },
    setGate(next) {
      if (next === open) return;
      open = next;
      if (!open) {
        for (const id of [...timers.keys()]) stop(id);
        return;
      }
      for (const id of shown) start(id);
    },
    dispose() {
      for (const id of [...timers.keys()]) stop(id);
      shown.clear();
    },
  };
}

/** Reports whether the element is fully inside the viewport; a no-op without IntersectionObserver. */
export function useFullVisibility(ref: RefObject<Element | null>, onChange: ((visible: boolean) => void) | undefined): void {
  const latest = useRef(onChange);
  latest.current = onChange;
  const enabled = onChange !== undefined;
  useEffect(() => {
    const element = ref.current;
    if (!element || !enabled || typeof IntersectionObserver === 'undefined') return undefined;
    let last = false;
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        const next = entry.isIntersecting && entry.intersectionRatio >= FULLY_VISIBLE;
        if (next !== last) {
          last = next;
          latest.current?.(next);
        }
      }
    }, { threshold: [0, FULLY_VISIBLE, 1] });
    observer.observe(element);
    return () => {
      observer.disconnect();
      if (last) latest.current?.(false);
    };
  }, [ref, enabled]);
}
