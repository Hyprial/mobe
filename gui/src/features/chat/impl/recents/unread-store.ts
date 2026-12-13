/**
 * Decision record (GUI rework P1, 2026-12-09; P1-plan §3.2 R5, layer D):
 * - Sidebar and search share one unread read per directory revision and connection. Reads are batched to the
 *   contract's limit; a failed refresh keeps the last daemon answer. A read marker refreshes the answer rather
 *   than guessing a new unread count, even when the marker's exact result is unknown.
 */
import type { ConversationPorts, ConversationUnreadItem } from '../ports';

type UnreadPort = NonNullable<ConversationPorts['unread']>;
type Head = { readonly conversationId: string; readonly lastMessageAtMs: number };
const BATCH_SIZE = 200;

class UnreadStore {
  private readonly listeners = new Set<() => void>();
  private heads: readonly Head[] = [];
  private fingerprint: string | null = null;
  private epoch = 0;
  private items: ReadonlyMap<string, ConversationUnreadItem> | undefined;

  constructor(private readonly read: UnreadPort) {}

  subscribe = (fn: () => void) => {
    this.listeners.add(fn);
    return () => { this.listeners.delete(fn); };
  };

  getSnapshot = () => this.items;

  setHeads(heads: readonly Head[]): void {
    const fingerprint = JSON.stringify(heads.map(row => [row.conversationId, row.lastMessageAtMs]));
    if (this.fingerprint === fingerprint) return;
    this.heads = heads;
    this.fingerprint = fingerprint;
    void this.refresh();
  }

  async refresh(): Promise<void> {
    const epoch = ++this.epoch;
    const ids = [...new Set(this.heads.map(row => row.conversationId))];
    try {
      const batches = [];
      for (let i = 0; i < ids.length; i += BATCH_SIZE) batches.push(this.read(ids.slice(i, i + BATCH_SIZE)));
      const items = (await Promise.all(batches)).flat();
      if (epoch !== this.epoch) return;
      this.items = new Map(items.map(item => [item.conversationId, item]));
      this.listeners.forEach(fn => fn());
    } catch {
      if (epoch === this.epoch) this.fingerprint = null;
    }
  }
}

const stores = new WeakMap<UnreadPort, UnreadStore>();

export function unreadStore(port: UnreadPort): UnreadStore {
  let store = stores.get(port);
  if (!store) stores.set(port, (store = new UnreadStore(port)));
  return store;
}
