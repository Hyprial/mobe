/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §2.5):
 * - One cache per daemon client: every slice that calls `createAvatarPorts` for the same client shares it, and a
 *   new client (reconnect) releases the previous cache together with its `blob:` URLs.
 * - Keys asked for in the same tick are merged into one `avatar.list` call, at most 100 subjects each; cached keys
 *   and keys without a daemon subject (organisations, draft keys) are never sent.
 * - Reads never report errors: a failed or missing record resolves to the fallback look and stays cached until the
 *   key is invalidated (a revision conflict) or the client changes. There is no polling and no local storage.
 * - Each image id is read once; the URL is shared by every key showing that image.
 * - Snapshots are stable objects so `useSyncExternalStore` re-renders only when the store changes.
 */
import { daemonSubjectOf, fallbackAvatar, type AvatarKey, type ResolvedAvatar } from './avatar-keys';

const BATCH_LIMIT = 100;

export interface AvatarSource {
  readonly list?: (keys: readonly AvatarKey[]) => Promise<readonly ResolvedAvatar[]>;
  readonly readImage?: (imageId: string) => Promise<string>;
}

const fallbacks = new Map<AvatarKey, ResolvedAvatar>();

/** The shared fallback snapshot for a key; the same object every time. */
export function fallbackSnapshot(key: AvatarKey): ResolvedAvatar {
  let snapshot = fallbacks.get(key);
  if (!snapshot) {
    snapshot = fallbackAvatar(key);
    fallbacks.set(key, snapshot);
  }
  return snapshot;
}

/** Cache of resolved avatars for one daemon client. */
export class AvatarStore {
  private readonly entries = new Map<AvatarKey, ResolvedAvatar>();
  private readonly requested = new Set<AvatarKey>();
  private readonly urls = new Map<string, Promise<string | null>>();
  private readonly resolvedUrls = new Map<string, string>();
  private readonly listeners = new Set<() => void>();
  private pending: { keys: Set<AvatarKey>; source: AvatarSource } | null = null;
  private disposed = false;
  version = 0;

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  readonly getVersion = (): number => this.version;

  get(key: AvatarKey): ResolvedAvatar {
    return this.entries.get(key) ?? fallbackSnapshot(key);
  }

  /** Asks for keys not seen yet; keys asked in the same tick share one `avatar.list` per 100 subjects. */
  request(keys: readonly AvatarKey[], source: AvatarSource): void {
    if (!source.list || this.disposed) return;
    for (const key of keys) {
      if (this.requested.has(key) || daemonSubjectOf(key) === null) continue;
      this.requested.add(key);
      if (!this.pending) {
        this.pending = { keys: new Set(), source };
        queueMicrotask(() => this.flush());
      }
      this.pending.keys.add(key);
    }
  }

  /** Stores a resolved avatar (after `avatar.set`) and tells every subscriber. */
  put(resolved: ResolvedAvatar, source: AvatarSource): void {
    if (this.disposed) return;
    this.requested.add(resolved.key);
    this.store([resolved], source);
  }

  /** Forgets a key and reads it again (after a revision conflict). */
  invalidate(key: AvatarKey, source: AvatarSource): void {
    this.requested.delete(key);
    this.request([key], source);
  }

  /** Releases every `blob:` URL; the store answers fallbacks from now on. */
  dispose(): void {
    this.disposed = true;
    for (const url of this.resolvedUrls.values()) URL.revokeObjectURL(url);
    this.resolvedUrls.clear();
    this.urls.clear();
    this.entries.clear();
    this.changed();
  }

  private flush(): void {
    const batch = this.pending;
    this.pending = null;
    if (!batch || this.disposed) return;
    const keys = [...batch.keys];
    for (let start = 0; start < keys.length; start += BATCH_LIMIT) {
      void this.load(keys.slice(start, start + BATCH_LIMIT), batch.source);
    }
  }

  private async load(keys: readonly AvatarKey[], source: AvatarSource): Promise<void> {
    let resolved: readonly ResolvedAvatar[] = [];
    try {
      resolved = (await source.list?.(keys)) ?? [];
    } catch {
      resolved = [];
    }
    if (this.disposed) return;
    const byKey = new Map(resolved.map((entry) => [entry.key, entry]));
    this.store(keys.map((key) => byKey.get(key) ?? fallbackSnapshot(key)), source);
  }

  private store(resolved: readonly ResolvedAvatar[], source: AvatarSource): void {
    for (const entry of resolved) {
      const url = entry.imageId ? this.resolvedUrls.get(entry.imageId) ?? null : null;
      this.entries.set(entry.key, url ? { ...entry, image: url } : entry);
      if (entry.imageId && !url) void this.attachImage(entry.key, entry.imageId, source);
    }
    this.changed();
  }

  private async attachImage(key: AvatarKey, imageId: string, source: AvatarSource): Promise<void> {
    if (!source.readImage) return;
    let pending = this.urls.get(imageId);
    if (!pending) {
      pending = source.readImage(imageId).then(
        (url) => {
          if (this.disposed) {
            URL.revokeObjectURL(url);
            return null;
          }
          this.resolvedUrls.set(imageId, url);
          return url;
        },
        () => null,
      );
      this.urls.set(imageId, pending);
    }
    const url = await pending;
    const current = this.entries.get(key);
    if (!url || this.disposed || !current || current.imageId !== imageId || current.image === url) return;
    this.entries.set(key, { ...current, image: url });
    this.changed();
  }

  private changed(): void {
    this.version += 1;
    for (const listener of [...this.listeners]) listener();
  }
}
