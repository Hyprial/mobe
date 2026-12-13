import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { READ_DWELL_MS, createDwellTracker } from '../../../src/features/feed/impl/model/read-dwell';

describe('read dwell', () => {
  beforeEach(() => { vi.useFakeTimers(); });
  afterEach(() => { vi.useRealTimers(); });

  it('reads an item only after 1200 ms of full visibility', () => {
    const onDwell = vi.fn();
    const tracker = createDwellTracker({ onDwell });
    expect(READ_DWELL_MS).toBe(1200);
    tracker.visible('p.a', true);
    vi.advanceTimersByTime(1199);
    expect(onDwell).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(onDwell).toHaveBeenCalledExactlyOnceWith('p.a');
    tracker.visible('p.a', false);
    tracker.visible('p.a', true);
    vi.advanceTimersByTime(5000);
    expect(onDwell).toHaveBeenCalledOnce();
  });

  it('does not read an item that leaves the viewport or is only partly visible', () => {
    const onDwell = vi.fn();
    const tracker = createDwellTracker({ onDwell });
    tracker.visible('p.a', true);
    vi.advanceTimersByTime(800);
    tracker.visible('p.a', false);
    vi.advanceTimersByTime(5000);
    tracker.visible('p.b', false);
    vi.advanceTimersByTime(5000);
    expect(onDwell).not.toHaveBeenCalled();
  });

  it('restarts the count when the window loses focus or a popover opens', () => {
    const onDwell = vi.fn();
    const tracker = createDwellTracker({ onDwell });
    tracker.visible('p.a', true);
    vi.advanceTimersByTime(1000);
    tracker.setGate(false);
    vi.advanceTimersByTime(5000);
    expect(onDwell).not.toHaveBeenCalled();
    tracker.setGate(true);
    vi.advanceTimersByTime(1199);
    expect(onDwell).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);
    expect(onDwell).toHaveBeenCalledExactlyOnceWith('p.a');
  });

  it('starts closed when the gate is closed and opening the page alone reads nothing', () => {
    const onDwell = vi.fn();
    const tracker = createDwellTracker({ onDwell, gate: false });
    tracker.visible('p.a', true);
    vi.advanceTimersByTime(5000);
    expect(onDwell).not.toHaveBeenCalled();
    tracker.dispose();
    tracker.setGate(true);
    vi.advanceTimersByTime(5000);
    expect(onDwell).not.toHaveBeenCalled();
  });
});
