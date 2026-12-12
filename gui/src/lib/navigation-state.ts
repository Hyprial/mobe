/**
 * Page-local presentation data belongs to the current browser history entry. Never change the URL,
 * replace an unfamiliar state object, or rely on this best-effort cache for delivery or authorisation.
 */
export function readNavigationValue(key: string): unknown {
  try {
    return window.history.state?.[key];
  } catch {
    return undefined;
  }
}

export function writeNavigationValue(key: string, value: unknown): void {
  try {
    const state: unknown = window.history.state;
    if (state !== null && (typeof state !== 'object' || Object.getPrototypeOf(state) !== Object.prototype)) return;
    const next: Record<string, unknown> = { ...state };
    if (value === undefined) delete next[key];
    else next[key] = value;
    window.history.replaceState(next, '');
  } catch {
    return;
  }
}
