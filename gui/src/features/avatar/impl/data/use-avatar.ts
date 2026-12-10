/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §2.5):
 * - Views only read avatars through these hooks. Without ports, or without the list port, the hooks return the
 *   fallback snapshot and send nothing.
 * - The request is made in an effect, once per key and store; the store merges keys from every hook in the same
 *   tick into one `avatar.list`.
 * - `useAvatars` returns a map rebuilt only when the store changes or the set of keys changes.
 */
import { useEffect, useMemo, useState, useSyncExternalStore } from 'react';
import type { AvatarKey, ResolvedAvatar } from './avatar-keys';
import { fallbackSnapshot } from './avatar-store';
import { sourceOf, storeOf, type AvatarPorts } from './ports';

const noSubscription = () => () => {};
const noVersion = () => 0;

/** The current avatar for one key; the fallback until the daemon answers. */
export function useAvatar(ports: AvatarPorts | undefined, key: AvatarKey): ResolvedAvatar {
  const store = ports?.list ? storeOf(ports) : undefined;
  const snapshot = useSyncExternalStore(
    store?.subscribe ?? noSubscription,
    () => (store ? store.get(key) : fallbackSnapshot(key)),
  );
  useEffect(() => {
    if (store && ports) store.request([key], sourceOf(ports));
  }, [store, ports, key]);
  return snapshot;
}

/** Reads a draft image by id and releases its URL when the consumer leaves. */
export function useAvatarImage(ports: AvatarPorts | undefined, imageId: string | null): string | null {
  const read = ports?.readImage;
  const [image, setImage] = useState<{ id: string; url: string; read: NonNullable<AvatarPorts['readImage']> } | null>(null);
  useEffect(() => {
    setImage(null);
    if (!read || imageId === null) return;
    let active = true;
    let loaded: string | null = null;
    void read(imageId).then((url) => {
      if (!active) {
        URL.revokeObjectURL(url);
        return;
      }
      loaded = url;
      setImage({ id: imageId, url, read });
    }, () => {});
    return () => {
      active = false;
      if (loaded !== null) URL.revokeObjectURL(loaded);
    };
  }, [read, imageId]);
  return image && image.id === imageId && image.read === read ? image.url : null;
}

/** The current avatars for several keys, in one map keyed by the given keys. */
export function useAvatars(
  ports: AvatarPorts | undefined,
  keys: readonly AvatarKey[],
): ReadonlyMap<AvatarKey, ResolvedAvatar> {
  const store = ports?.list ? storeOf(ports) : undefined;
  const version = useSyncExternalStore(store?.subscribe ?? noSubscription, store?.getVersion ?? noVersion);
  const joined = keys.join('\n');
  useEffect(() => {
    if (store && ports) store.request(joined ? (joined.split('\n') as AvatarKey[]) : [], sourceOf(ports));
  }, [store, ports, joined]);
  return useMemo(() => {
    const list = joined ? (joined.split('\n') as AvatarKey[]) : [];
    return new Map(list.map((key) => [key, store ? store.get(key) : fallbackSnapshot(key)]));
  }, [store, joined, version]);
}
