/**
 * Decision record (GUI rework P4 layer D, 2026-12-09; P4-plan §1.2, §2.5):
 * - The display-name port over user.profile.get / user.profile.set. Each method exists only when the served
 *   catalog admits it; an absent method means its row is not rendered (§4.7). The avatar is not here: it is read
 *   through the shared avatar loader.
 * - set is a target-value write sent once (retry: never in the generated client). A revision conflict comes back
 *   as ProfileConflict carrying the daemon's current value; the caller decides what to show.
 * - Results are checked before they reach a view model; a malformed answer is an error, never a guessed value.
 */
import { accessRefusal, DomainError, type MethodAccess } from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';

export const DISPLAY_NAME_MAX = 64;

export interface UserProfile {
  readonly displayName: string | null;
  readonly revision: number;
}

export interface UserProfileApis {
  readonly get?: (signal?: AbortSignal) => Promise<UserProfile>;
  readonly set?: (displayName: string, expectedRevision: number) => Promise<UserProfile>;
}

export interface UserProfileApisInput {
  readonly client: GeneratedClient;
  readonly methodAccess?: MethodAccess;
}

export class ProfileConflict extends Error {
  readonly current: UserProfile;

  constructor(current: UserProfile) {
    super('PROFILE_REVISION_CONFLICT');
    this.name = 'ProfileConflict';
    this.current = current;
  }
}

function isRevision(value: unknown): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 0;
}

function isName(value: unknown): value is string {
  return typeof value === 'string' && value.length >= 1 && value.length <= DISPLAY_NAME_MAX;
}

function checkProfile(value: unknown, allowNull: boolean): UserProfile {
  const record = value as { readonly displayName?: unknown; readonly revision?: unknown } | null | undefined;
  const nameOk = isName(record?.displayName) || (allowNull && record?.displayName === null);
  if (!record || !nameOk || !isRevision(record.revision)) throw new Error('USER_PROFILE_RESULT_INVALID');
  return { displayName: record.displayName as string | null, revision: record.revision };
}

export function createUserProfileApis({ client, methodAccess }: UserProfileApisInput): UserProfileApis {
  const profile = client.user?.profile;
  const admits = (method: string, handler: unknown) =>
    typeof handler === 'function' && accessRefusal(methodAccess, method) === null;
  return {
    ...(admits('user.profile.get', profile?.get) ? {
      get: async (signal?: AbortSignal) => checkProfile(await profile!.get({}, { signal }), true),
    } : {}),
    ...(admits('user.profile.set', profile?.set) ? {
      set: async (displayName: string, expectedRevision: number) => {
        try {
          return checkProfile(await profile!.set({ displayName, expectedRevision }), false);
        } catch (error) {
          if (error instanceof DomainError && error.code === 'PROFILE_REVISION_CONFLICT') {
            throw new ProfileConflict(checkProfile(error.data, true));
          }
          throw error;
        }
      },
    } : {}),
  };
}
