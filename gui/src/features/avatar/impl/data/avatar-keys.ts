/**
 * Decision record (GUI rework P2, 2026-12-09; P2-plan §2.5, C §2.0, §2.5):
 * - GUI keys are `user:<owner>`, `agent:<agentId>`, `group:<conversationId>` and `org:<org>`; the same set of
 *   keys as the shell's avatar draft store. An agent key carries the `a.<id>` agentId, never the actor name.
 * - A key maps to the daemon subject `user:<owner>`, `a.<id>` or `g.<id>`. Organisations have no daemon avatar.
 *   A key whose subject does not match the contract pattern (draft keys `agent:new`, `group:new`, malformed ids)
 *   is never sent; it resolves to the fallback look.
 * - The fallback look is `defaultMobeLook(daemon subject)`, so an agent falls back on `a.<id>` exactly as the
 *   F avatar rules derive it; an organisation falls back on no look (the first-letter tile).
 * - A record without a look and without an image is unset and reported as `source: 'default'`.
 * Decision record (DEV-UI-05, 2026-12-12):
 * - `onboarding.status` can return `owner` already prefixed with `user:` (e.g. `user:alice@example.test`); `avatarKey`
 *   strips a single leading `user:` prefix on user subjects so the key never double-prefixes `user:user:...`.
 */
import { defaultMobeLook, type MobeLook } from '../../../../components/avatar';
import type { AvatarListResult } from '../../../../client/generated/types';

export type AvatarKey = `user:${string}` | `agent:${string}` | `group:${string}` | `org:${string}`;

export type AvatarKeySubject =
  | { readonly kind: 'user'; readonly owner: string }
  | { readonly kind: 'agent'; readonly agentId: string }
  | { readonly kind: 'group'; readonly conversationId: string }
  | { readonly kind: 'org'; readonly org: string };

export interface ResolvedAvatar {
  readonly key: AvatarKey;
  readonly look: MobeLook | null;
  readonly image: string | null;
  readonly imageId: string | null;
  readonly revision: number;
  readonly source: 'daemon' | 'default';
}

export type AvatarRecord = AvatarListResult['avatars'][number];

const DAEMON_SUBJECT = /^(user:[^\s:]+|a\.[a-z2-7]{26}|g\.[a-z2-7]{26})$/;

/** Builds the GUI key for one avatar subject; prefer it over writing key strings by hand. */
export function avatarKey(subject: AvatarKeySubject): AvatarKey {
  switch (subject.kind) {
    case 'user': {
      const owner = subject.owner.startsWith('user:') ? subject.owner.slice('user:'.length) : subject.owner;
      return `user:${owner}`;
    }
    case 'agent': return `agent:${subject.agentId}`;
    case 'group': return `group:${subject.conversationId}`;
    case 'org': return `org:${subject.org}`;
  }
}

function stableIdOf(key: AvatarKey): string {
  if (key.startsWith('agent:')) return key.slice('agent:'.length);
  if (key.startsWith('group:')) return key.slice('group:'.length);
  return key;
}

/** The daemon `avatar.*` subject for a key, or null when the key has no daemon avatar. */
export function daemonSubjectOf(key: AvatarKey): string | null {
  if (key.startsWith('org:')) return null;
  const subject = stableIdOf(key);
  return DAEMON_SUBJECT.test(subject) ? subject : null;
}

/** The fallback avatar for a key: a stable mobé for people, agents and groups, no look for organisations. */
export function fallbackAvatar(key: AvatarKey): ResolvedAvatar {
  return {
    key,
    look: key.startsWith('org:') ? null : defaultMobeLook(stableIdOf(key)),
    image: null,
    imageId: null,
    revision: 0,
    source: 'default',
  };
}

/** Projects one daemon avatar record onto a key; the image URL is filled in later by the image reader. */
export function resolveRecord(key: AvatarKey, record: AvatarRecord): ResolvedAvatar {
  const fallback = fallbackAvatar(key);
  const set = record.look !== null || record.image !== null;
  return {
    key,
    look: record.look ?? fallback.look,
    image: null,
    imageId: record.image?.imageId ?? null,
    revision: record.revision,
    source: set ? 'daemon' : 'default',
  };
}
