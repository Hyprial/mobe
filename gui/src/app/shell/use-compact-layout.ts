/**
 * Decision record (GUI rework F, 2026-12-08; F-interfaces.md §8.9):
 * - The phone layout starts at 820px, the same width as the shell CSS media query. Without matchMedia the
 *   desktop layout is used.
 */
import { useEffect, useState } from 'react';

export const COMPACT_QUERY = '(max-width: 820px)';

function query(): MediaQueryList | null {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function' ? window.matchMedia(COMPACT_QUERY) : null;
}

export function useCompactLayout(): boolean {
  const [compact, setCompact] = useState(() => query()?.matches ?? false);
  useEffect(() => {
    const list = query();
    if (!list) return undefined;
    setCompact(list.matches);
    const onChange = (event: { matches: boolean }) => setCompact(event.matches);
    list.addEventListener('change', onChange);
    return () => list.removeEventListener('change', onChange);
  }, []);
  return compact;
}
