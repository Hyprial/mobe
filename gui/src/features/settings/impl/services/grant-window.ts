import { useLayoutEffect, useReducer } from 'react';
import type { GrantRow, ServiceModel } from './controller';

export function inWindow(expiresAtMs: number | null, now = Date.now()) {
  return expiresAtMs === null || (Number.isSafeInteger(expiresAtMs) && expiresAtMs > now);
}

function useDeadline(deadline: number) {
  const [, refresh] = useReducer(value => value + 1, 0);
  useLayoutEffect(() => {
    if (!Number.isFinite(deadline)) return;
    let timer: number | undefined;
    const check = () => {
      window.clearTimeout(timer);
      const delay = deadline - Date.now();
      if (delay <= 0) refresh();
      else timer = window.setTimeout(check, Math.min(delay, 2_147_483_647));
    };
    check();
    window.addEventListener('focus', check);
    document.addEventListener('visibilitychange', check);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('focus', check);
      document.removeEventListener('visibilitychange', check);
    };
  }, [deadline]);
}

export function useGrantWindow(model: ServiceModel, noticeUntil: number | null): ServiceModel {
  const now = Date.now();
  const notice = inWindow(noticeUntil, now) ? model.notice : undefined;
  let next = notice && noticeUntil !== null ? noticeUntil : Infinity;
  function current<T extends GrantRow>(row: T): T {
    if (!row.effective || row.expiresAtMs === null) return row;
    if (!inWindow(row.expiresAtMs, now)) return { ...row, effective: false };
    next = Math.min(next, row.expiresAtMs);
    return row;
  }
  const granted = model.granted?.map(current);
  const received = model.received?.map(current);
  useDeadline(next);
  return { ...model, granted, received, notice };
}
