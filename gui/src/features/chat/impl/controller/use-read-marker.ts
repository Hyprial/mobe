/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §3.2 R5):
 * - The stream reports the end of a rendered history, not route entry. The marker carries a daemon message id,
 *   is serialized per conversation, and is not automatically replayed after an unknown result.
 */
import { useMemo } from 'react';
import { methodRefusal } from '../../../../client';
import type { UnavailableDetail } from '../../../../components/notifications';
import type { ConversationPorts } from '../ports';
import { unreadStore } from '../recents/unread-store';

type MarkPort = NonNullable<ConversationPorts['markRead']>;
type Report = (subject: string, detail: UnavailableDetail) => void;

interface ReadWork {
  last: string | null;
  queued: string | null;
  running: boolean;
}

const readWorkByPort = new WeakMap<MarkPort, Map<string, ReadWork>>();

function workFor(port: MarkPort, id: string): ReadWork {
  let byId = readWorkByPort.get(port);
  if (!byId) readWorkByPort.set(port, (byId = new Map()));
  let work = byId.get(id);
  if (!work) byId.set(id, (work = { last: null, queued: null, running: false }));
  return work;
}

export function useReadMarker(
  ports: Pick<ConversationPorts, 'markRead' | 'unread' | 'groupReadStateOnly'> | undefined,
  id: string | null,
  through: string | undefined,
  report: Report,
): (() => void) | undefined {
  const mark = ports?.groupReadStateOnly && !id?.startsWith('g.') ? undefined : ports?.markRead;
  const unread = ports?.unread;
  return useMemo(() => {
    if (!mark || !id || !through) return undefined;
    const store = unread ? unreadStore(unread) : undefined;
    const work = workFor(mark, id);
    const flush = async (): Promise<void> => {
      work.running = true;
      try {
        while (work.queued) {
          const target = work.queued;
          work.queued = null;
          if (work.last === target || store?.getSnapshot()?.get(id)?.lastReadMessageId === target) continue;
          work.last = target;
          try {
            await mark(id, target);
          } catch (error) {
            const refusal = methodRefusal(error);
            if (refusal) report('标记已读', refusal);
          }
        }
      } finally {
        work.running = false;
        void store?.refresh();
      }
    };
    return () => {
      if (work.last === through || store?.getSnapshot()?.get(id)?.lastReadMessageId === through) return;
      work.queued = through;
      if (!work.running) void flush();
    };
  }, [id, mark, report, through, unread]);
}
