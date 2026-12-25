/**
 * Whether the daemon was updated under this GUI (#3009). The GUI service keeps its old code until it is
 * reopened and refuses every request with CATALOG_STALE and the reason DAEMON_UPDATED. The same code without
 * that reason can pass on its own, so it is not remembered. Nothing in this page can heal it, so it stays
 * until the page is loaded anew.
 */
let updated = false;
const listeners = new Set<() => void>();

export function isDaemonUpdated(): boolean {
  return updated;
}

export function subscribeDaemonUpdated(listener: () => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function reportDaemonUpdated(): void {
  if (updated) return;
  updated = true;
  for (const listener of listeners) listener();
}
