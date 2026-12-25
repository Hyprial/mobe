/**
 * Whether the daemon was updated under this GUI (#3009). The GUI service keeps its old code until it is
 * reopened and refuses every request with CATALOG_STALE and the reason DAEMON_UPDATED. The same code without
 * that reason can pass on its own, so it is not remembered. A request that succeeds clears the state.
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

export function reportDaemonUpdated(value: boolean): void {
  if (updated === value) return;
  updated = value;
  for (const listener of listeners) listener();
}
