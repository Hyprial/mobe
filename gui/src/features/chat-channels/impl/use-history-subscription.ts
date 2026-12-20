import { useEffect, useMemo, useState } from 'react';
import type { GuiCapabilities } from '../../../app/capabilities';
import { isCanonicalUserUri } from '../../../lib/user-address';

interface HistoryReader {
  refresh(): Promise<void>;
  reconcile(): Promise<void>;
}

export function useHistorySubscription(
  reader: HistoryReader | null,
  documentId: string | null,
  watchHistory: GuiCapabilities['watchHistory'],
  waitingPeer?: string | null,
): boolean {
  const target = documentId ?? (isCanonicalUserUri(waitingPeer) ? waitingPeer : null);
  const scope = useMemo(() => ({ reader, target, watchHistory }), [reader, target, watchHistory]);
  const [interrupted, setInterrupted] = useState<typeof scope | null>(null);
  useEffect(() => {
    const { reader, target, watchHistory } = scope;
    if (!reader) return;
    let active = true;
    let hidden = document.visibilityState === 'hidden';
    const foreground = () => {
      const wasHidden = hidden;
      hidden = document.visibilityState === 'hidden';
      if (wasHidden && !hidden) void reader.refresh();
    };
    document.addEventListener('visibilitychange', foreground);
    const stop = target && watchHistory ? watchHistory(target, kind => {
      if (!active || document.visibilityState === 'hidden') return;
      if (kind === 'interrupted') {
        setInterrupted(scope);
        void reader.reconcile();
      } else if (kind === 'reset') {
        setInterrupted(null);
        void reader.reconcile();
      } else if (kind === 'history') {
        void reader.refresh();
      }
    }) : undefined;
    return () => {
      active = false;
      document.removeEventListener('visibilitychange', foreground);
      stop?.();
    };
  }, [scope]);
  return interrupted === scope || Boolean(reader && documentId && !watchHistory);
}
