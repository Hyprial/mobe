import { useEffect, useState } from 'react';

/** 同步计算距目标时刻的剩余毫秒数，并按秒级边界调度重渲染直至归零。 */
export function useCountdown(targetMs: number | null): number {
  const [, setTick] = useState(0);
  const remaining = targetMs === null ? 0 : Math.max(0, targetMs - Date.now());

  useEffect(() => {
    if (targetMs === null) return;
    const left = Math.max(0, targetMs - Date.now());
    if (left === 0) return;

    let timer: ReturnType<typeof setTimeout> | null = null;
    const schedule = () => {
      const current = Math.max(0, targetMs - Date.now());
      setTick((value) => value + 1);
      if (current === 0) return;
      const delay = current > 1000 ? ((current - 1) % 1000) + 1 : current;
      timer = setTimeout(schedule, delay);
    };
    const initialDelay = left > 1000 ? ((left - 1) % 1000) + 1 : left;
    timer = setTimeout(schedule, initialDelay);
    return () => {
      if (timer !== null) clearTimeout(timer);
    };
  }, [targetMs]);

  return remaining;
}
