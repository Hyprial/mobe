/**
 * Decision record (GUI rework P3 layer D, 2026-12-09; P3-plan §2.1, §3 通讯录成员名, C-methods §0.5):
 * - Member display names come from `identity.users.list`, keyed by the row's `owner`. `user:<owner>` is not the
 *   `userKey`, so a row only names a member whose `owner` matches.
 * - The port is absent when the client has no such method or the served catalogue refuses it. A read that fails
 *   later is the same to the page: members keep their owner segment, nothing is reported, since a name is not
 *   the member list and the list has its own failure state.
 * - Guests have no organisation seat (P3-plan O10); only rows with an owner are read.
 */
import { accessRefusal, type MethodAccess } from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';

export interface ContactUsersPort {
  /** Owner segment (no `user:` prefix) → display name. */
  readonly displayNames: () => Promise<ReadonlyMap<string, string>>;
}

function nameOf(row: { displayName: string | null; nickname: string | null; realName: string | null }): string | null {
  for (const value of [row.displayName, row.nickname, row.realName]) {
    if (value !== null && value.trim() !== '') return value.trim();
  }
  return null;
}

export function createContactUsersPort(
  client: GeneratedClient | undefined,
  methodAccess: MethodAccess | undefined,
): ContactUsersPort | undefined {
  const port = client?.identity?.users;
  if (!port || typeof port.list !== 'function' || accessRefusal(methodAccess, 'identity.users.list') !== null) {
    return undefined;
  }
  return {
    displayNames: async () => {
      const { users: rows } = await port.list({});
      const names = new Map<string, string>();
      for (const row of rows) {
        const name = nameOf(row);
        if (row.owner !== null && row.owner !== '' && name !== null) names.set(row.owner, name);
      }
      return names;
    },
  };
}
