import { useEffect, useMemo, useState } from 'react';
import type { GuiCapabilities } from '../../../app/capabilities';

interface HistoryReader {
  refresh(): Promise<void>;
  reconcile(): Promise<void>;
}

export function useHistorySubscription(
  reader: HistoryReader | null,
  documentId: string | null,
  watchHistory: GuiCapabilities['watchHistory'],
): boolean {
  const scope = useMemo(() => ({ reader, documentId, watchHistory }), [reader, documentId, watchHistory]);
  const [interrupted, setInterrupted] = useState<typeof scope | null>(null);
  useEffect(() => {
    const { reader, documentId, watchHistory } = scope;
    if (!reader) return;
    console.warn('[probe-stream] hook', Boolean(documentId), Boolean(watchHistory));
    let active = true;
    let hidden = document.visibilityState === 'hidden';
    const foreground = () => {
      const wasHidden = hidden;
      hidden = document.visibilityState === 'hidden';
      if (wasHidden && !hidden) void reader.refresh();
    };
    document.addEventListener('visibilitychange', foreground);
    const stop = documentId && watchHistory ? watchHistory(documentId, kind => {
      if (!active || document.visibilityState === 'hidden') return;
      console.warn('[probe-stream] notify', kind);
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
