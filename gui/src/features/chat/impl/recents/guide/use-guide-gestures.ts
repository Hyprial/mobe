/**
 * Decision record (DEV-UI-07 collaboration guide, 2026-12-12):
 * - Encapsulates #522 B06 pagination gestures: mouse wheel down/up, pointer and touch horizontal
 *   swipe, keyboard arrow navigation, and post-swipe click suppression so switching cards never
 *   triggers the primary action button accidentally.
 * - Single-card state disables wheel/swipe interception so sidebar scrolling and direct clicks stay
 *   completely untouched.
 * - Pointer and touch handlers share a single active gesture ref so touch devices firing both
 *   touch and pointer streams never double-step.
 */
import {
  useCallback,
  useEffect,
  useRef,
  type KeyboardEvent,
  type MouseEvent,
  type PointerEvent,
  type TouchEvent,
  type WheelEvent,
} from 'react';

const SWIPE_THRESHOLD_PX = 32;
const SWIPE_AXIS_RATIO = 1.2;
const WHEEL_STEP_THRESHOLD = 24;
const WHEEL_INERTIA_MAX_DELTA = 40;
const WHEEL_INERTIA_COOLDOWN_MS = 180;
const CLICK_SUPPRESS_MS = 300;
const IGNORED_GESTURE_SELECTOR = '.collab-guide__close, .collab-guide__dots';

interface GestureState {
  readonly source: 'pointer' | 'touch';
  readonly pointerId?: number;
  readonly startX: number;
  readonly startY: number;
  currentX: number;
  currentY: number;
}

export interface GuideGesturesInput {
  readonly enabled: boolean;
  readonly onStep: (delta: -1 | 1) => void;
}

export interface GuideGestures {
  readonly onWheel: (event: WheelEvent<HTMLElement>) => void;
  readonly onPointerDown: (event: PointerEvent<HTMLElement>) => void;
  readonly onPointerMove: (event: PointerEvent<HTMLElement>) => void;
  readonly onPointerUp: (event: PointerEvent<HTMLElement>) => void;
  readonly onPointerCancel: () => void;
  readonly onTouchStart: (event: TouchEvent<HTMLElement>) => void;
  readonly onTouchMove: (event: TouchEvent<HTMLElement>) => void;
  readonly onTouchEnd: (event: TouchEvent<HTMLElement>) => void;
  readonly onTouchCancel: () => void;
  readonly onClickCapture: (event: MouseEvent<HTMLElement>) => void;
  readonly onKeyDown: (event: KeyboardEvent<HTMLElement>) => void;
  readonly consumeSuppressedClick: () => boolean;
}

function isIgnoredTarget(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(IGNORED_GESTURE_SELECTOR) !== null;
}

export function useGuideGestures({ enabled, onStep }: GuideGesturesInput): GuideGestures {
  const gestureRef = useRef<GestureState | null>(null);
  const wheelAccumRef = useRef(0);
  const lastWheelRef = useRef<{ readonly dir: -1 | 1; readonly at: number } | null>(null);
  const suppressClickRef = useRef(false);
  const suppressTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearSuppressTimer = useCallback(() => {
    if (suppressTimerRef.current !== null) {
      clearTimeout(suppressTimerRef.current);
      suppressTimerRef.current = null;
    }
  }, []);

  useEffect(() => () => {
    clearSuppressTimer();
  }, [clearSuppressTimer]);

  const armClickSuppression = useCallback(() => {
    suppressClickRef.current = true;
    clearSuppressTimer();
    suppressTimerRef.current = setTimeout(() => {
      suppressClickRef.current = false;
      suppressTimerRef.current = null;
    }, CLICK_SUPPRESS_MS);
  }, [clearSuppressTimer]);

  const consumeSuppressedClick = useCallback((): boolean => {
    if (!suppressClickRef.current) return false;
    suppressClickRef.current = false;
    clearSuppressTimer();
    return true;
  }, [clearSuppressTimer]);

  const finishGesture = useCallback((endX: number, endY: number) => {
    const gesture = gestureRef.current;
    gestureRef.current = null;
    if (!gesture || !enabled) return;
    const dx = endX - gesture.startX;
    const dy = endY - gesture.startY;
    if (Math.abs(dx) < SWIPE_THRESHOLD_PX) return;
    if (Math.abs(dx) <= Math.abs(dy) * SWIPE_AXIS_RATIO) return;
    armClickSuppression();
    onStep(dx < 0 ? 1 : -1);
  }, [armClickSuppression, enabled, onStep]);

  const onWheel = useCallback((event: WheelEvent<HTMLElement>) => {
    if (!enabled) return;
    const raw = Math.abs(event.deltaY) >= Math.abs(event.deltaX) ? event.deltaY : event.deltaX;
    if (raw === 0) return;
    event.preventDefault();
    const dir: -1 | 1 = raw > 0 ? 1 : -1;
    const now = Date.now();
    const previous = lastWheelRef.current;
    const isDiscrete = event.deltaMode !== 0 || Math.abs(raw) >= WHEEL_INERTIA_MAX_DELTA;
    if (!isDiscrete && previous && previous.dir === dir && now - previous.at < WHEEL_INERTIA_COOLDOWN_MS) {
      return;
    }
    if (previous && previous.dir !== dir) {
      wheelAccumRef.current = 0;
    }
    wheelAccumRef.current += raw;
    if (isDiscrete || Math.abs(wheelAccumRef.current) >= WHEEL_STEP_THRESHOLD) {
      wheelAccumRef.current = 0;
      lastWheelRef.current = { dir, at: now };
      onStep(dir);
    }
  }, [enabled, onStep]);

  const onPointerDown = useCallback((event: PointerEvent<HTMLElement>) => {
    if (!enabled || gestureRef.current !== null || isIgnoredTarget(event.target)) return;
    if (event.pointerType === 'mouse' && event.button !== 0) return;
    gestureRef.current = {
      source: 'pointer',
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      currentX: event.clientX,
      currentY: event.clientY,
    };
  }, [enabled]);

  const onPointerMove = useCallback((event: PointerEvent<HTMLElement>) => {
    const gesture = gestureRef.current;
    if (!gesture || gesture.source !== 'pointer') return;
    if (gesture.pointerId !== undefined && gesture.pointerId !== event.pointerId) return;
    gesture.currentX = event.clientX;
    gesture.currentY = event.clientY;
  }, []);

  const onPointerUp = useCallback((event: PointerEvent<HTMLElement>) => {
    const gesture = gestureRef.current;
    if (!gesture || gesture.source !== 'pointer') return;
    if (gesture.pointerId !== undefined && gesture.pointerId !== event.pointerId) return;
    finishGesture(event.clientX, event.clientY);
  }, [finishGesture]);

  const onTouchStart = useCallback((event: TouchEvent<HTMLElement>) => {
    if (!enabled || gestureRef.current !== null || isIgnoredTarget(event.target)) return;
    const touch = event.touches[0];
    if (!touch) return;
    gestureRef.current = {
      source: 'touch',
      startX: touch.clientX,
      startY: touch.clientY,
      currentX: touch.clientX,
      currentY: touch.clientY,
    };
  }, [enabled]);

  const onTouchMove = useCallback((event: TouchEvent<HTMLElement>) => {
    const gesture = gestureRef.current;
    if (!gesture || gesture.source !== 'touch') return;
    const touch = event.touches[0];
    if (!touch) return;
    gesture.currentX = touch.clientX;
    gesture.currentY = touch.clientY;
  }, []);

  const onTouchEnd = useCallback((event: TouchEvent<HTMLElement>) => {
    const gesture = gestureRef.current;
    if (!gesture || gesture.source !== 'touch') return;
    const touch = event.changedTouches[0];
    finishGesture(touch ? touch.clientX : gesture.currentX, touch ? touch.clientY : gesture.currentY);
  }, [finishGesture]);

  const onCancel = useCallback(() => {
    gestureRef.current = null;
  }, []);

  const onClickCapture = useCallback((event: MouseEvent<HTMLElement>) => {
    if (!consumeSuppressedClick()) return;
    event.preventDefault();
    event.stopPropagation();
  }, [consumeSuppressedClick]);

  const onKeyDown = useCallback((event: KeyboardEvent<HTMLElement>) => {
    if (!enabled) return;
    if (event.key === 'ArrowRight' || event.key === 'ArrowDown') {
      event.preventDefault();
      onStep(1);
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') {
      event.preventDefault();
      onStep(-1);
    }
  }, [enabled, onStep]);

  return {
    onWheel,
    onPointerDown,
    onPointerMove,
    onPointerUp,
    onPointerCancel: onCancel,
    onTouchStart,
    onTouchMove,
    onTouchEnd,
    onTouchCancel: onCancel,
    onClickCapture,
    onKeyDown,
    consumeSuppressedClick,
  };
}
