/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §2.5, F-interfaces §8.3, §8.7-3):
 * - Each port exists only when the session may call its method (`accessRefusal` is null) and the generated client
 *   has the handler. `avatar.*` are declared but not implemented in the real daemon, so there every port is
 *   absent and every avatar resolves to its fallback; under the Contract Mock they are present.
 * - `upload` needs begin, append and commit together; any one missing means no upload port.
 * - The same client and method access give the same ports object, and every ports object for one client shares
 *   one store. A different client disposes the previous store (reconnect).
 * - `set` writes the returned avatar into the store at once; `AVATAR_REVISION_CONFLICT` invalidates the key so
 *   the next read fetches the current revision. The error is still thrown to the avatar page.
 * Decision record (DEV-UI-05, 2026-12-12):
 * - When `client.avatar` handlers exist but `methodAccess` declines them, the callable port methods remain
 *   undefined (never fabricating records or dispatching declined requests) while `refusals` records the catalog
 *   refusals so the avatar editor can report them via `useNotifyUnavailable` on user action.
 */
import { accessRefusal, DomainError, type MethodAccess, type MethodRefusal } from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';
import type { MobeLook } from '../../../../components/avatar';
import { daemonSubjectOf, resolveRecord, type AvatarKey, type ResolvedAvatar } from './avatar-keys';
import { AvatarStore, type AvatarSource } from './avatar-store';
import { readImageUrl, uploadImage } from './image-bytes';

export interface AvatarChange {
  readonly look?: MobeLook;
  readonly imageId?: string | null;
  readonly expectedRevision: number;
}

export interface AvatarPortRefusals {
  readonly list?: MethodRefusal;
  readonly readImage?: MethodRefusal;
  readonly set?: MethodRefusal;
  readonly upload?: MethodRefusal;
}

export interface AvatarPorts {
  readonly list?: (keys: readonly AvatarKey[]) => Promise<readonly ResolvedAvatar[]>;
  readonly readImage?: (imageId: string) => Promise<string>;
  readonly set?: (key: AvatarKey, change: AvatarChange) => Promise<ResolvedAvatar>;
  readonly upload?: (
    file: File,
    signal?: AbortSignal,
    onProgress?: (sent: number, total: number) => void,
  ) => Promise<{ readonly imageId: string }>;
  readonly refusals?: AvatarPortRefusals;
}

export interface AvatarPortInput {
  readonly client: GeneratedClient;
  readonly methodAccess: MethodAccess;
}

const storesByClient = new WeakMap<object, AvatarStore>();
const storesByPorts = new WeakMap<AvatarPorts, AvatarStore>();
const portsByClient = new WeakMap<object, Map<MethodAccess, AvatarPorts>>();
let currentClient: { readonly client: object; readonly store: AvatarStore } | null = null;

function storeForClient(client: object): AvatarStore {
  if (currentClient && currentClient.client !== client) {
    currentClient.store.dispose();
    storesByClient.delete(currentClient.client);
    portsByClient.delete(currentClient.client);
  }
  let store = storesByClient.get(client);
  if (!store) {
    store = new AvatarStore();
    storesByClient.set(client, store);
  }
  currentClient = { client, store };
  return store;
}

/** The store behind a ports object; ports built by hand get a store of their own. */
export function storeOf(ports: AvatarPorts): AvatarStore {
  let store = storesByPorts.get(ports);
  if (!store) {
    store = new AvatarStore();
    storesByPorts.set(ports, store);
  }
  return store;
}

/** The read half of a ports object, as the store uses it. */
export function sourceOf(ports: AvatarPorts): AvatarSource {
  return { list: ports.list, readImage: ports.readImage };
}

function revisionConflict(error: unknown): boolean {
  return error instanceof DomainError && error.code === 'AVATAR_REVISION_CONFLICT';
}

function buildPorts(client: GeneratedClient, access: MethodAccess, store: AvatarStore): AvatarPorts {
  const avatar = client.avatar;
  const ports: {
    list?: AvatarPorts['list'];
    readImage?: AvatarPorts['readImage'];
    set?: AvatarPorts['set'];
    upload?: AvatarPorts['upload'];
    refusals?: AvatarPortRefusals;
  } = {};
  const refusals: {
    list?: MethodRefusal;
    readImage?: MethodRefusal;
    set?: MethodRefusal;
    upload?: MethodRefusal;
  } = {};
  if (typeof avatar?.list === 'function') {
    const refusal = accessRefusal(access, 'avatar.list');
    if (refusal === null) {
      ports.list = async (keys) => {
        const subjects = new Map<string, AvatarKey>();
        for (const key of keys) {
          const subject = daemonSubjectOf(key);
          if (subject) subjects.set(subject, key);
        }
        if (subjects.size === 0) return [];
        const result = await avatar.list({ subjects: [...subjects.keys()] });
        return result.avatars.flatMap((record) => {
          const key = subjects.get(record.subject);
          return key ? [resolveRecord(key, record)] : [];
        });
      };
    } else {
      refusals.list = refusal;
    }
  }
  if (typeof avatar?.image?.read === 'function') {
    const refusal = accessRefusal(access, 'avatar.image.read');
    if (refusal === null) {
      ports.readImage = (imageId) => readImageUrl((params) => avatar.image.read(params), imageId);
    } else {
      refusals.readImage = refusal;
    }
  }
  if (typeof avatar?.set === 'function') {
    const refusal = accessRefusal(access, 'avatar.set');
    if (refusal === null) {
      ports.set = async (key, change) => {
        const subject = daemonSubjectOf(key);
        if (!subject) throw new TypeError(`${key} has no daemon avatar`);
        try {
          const { avatar: record } = await avatar.set({ subject, ...change });
          const resolved = resolveRecord(key, record);
          store.put(resolved, sourceOf(ports));
          return store.get(key);
        } catch (error) {
          if (revisionConflict(error)) store.invalidate(key, sourceOf(ports));
          throw error;
        }
      };
    } else {
      refusals.set = refusal;
    }
  }
  const upload = avatar?.image?.upload;
  if (
    typeof upload?.begin === 'function'
    && typeof upload?.append === 'function'
    && typeof upload?.commit === 'function'
  ) {
    const refusal = accessRefusal(access, 'avatar.image.upload.begin')
      ?? accessRefusal(access, 'avatar.image.upload.append')
      ?? accessRefusal(access, 'avatar.image.upload.commit');
    if (refusal === null) {
      ports.upload = (file, signal, onProgress) => uploadImage({
        begin: (params) => upload.begin(params),
        append: (params) => upload.append(params),
        commit: (params) => upload.commit(params),
      }, file, signal, onProgress);
    } else {
      refusals.upload = refusal;
    }
  }
  if (Object.keys(refusals).length > 0) ports.refusals = refusals;
  return ports;
}

/** Avatar ports for one connection; the same client and access always give the same object. */
export function createAvatarPorts(input: AvatarPortInput): AvatarPorts {
  const store = storeForClient(input.client);
  let byAccess = portsByClient.get(input.client);
  if (!byAccess) {
    byAccess = new Map();
    portsByClient.set(input.client, byAccess);
  }
  let ports = byAccess.get(input.methodAccess);
  if (!ports) {
    ports = buildPorts(input.client, input.methodAccess, store);
    byAccess.set(input.methodAccess, ports);
    storesByPorts.set(ports, store);
  }
  return ports;
}
