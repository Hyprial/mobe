import { accessRefusal, ClientError, type MethodAccess } from '../../../../client';
import type { GeneratedClient } from '../../../../client/generated';
import type { IdentityUsersAddParams, IdentityUsersListResult } from '../../../../client/generated/types';

export type LocalUser = IdentityUsersListResult['users'][number];

export type AddLocalUserResult =
  | { readonly kind: 'ok' }
  | { readonly kind: 'failed' | 'unknown'; readonly text: string };

export type AddLocalUser = (params: IdentityUsersAddParams) => Promise<AddLocalUserResult>;

export interface ContactUsersPort {
  readonly list: () => Promise<readonly LocalUser[]>;
  readonly add?: AddLocalUser;
}

export const UNKNOWN_LOCAL_USER_ADD = {
  kind: 'unknown',
  text: '结果未知。请重读本地用户，确认记录是否已经登记。',
} as const;

const ADD_ERRORS: Readonly<Record<string, string>> = {
  USER_EXISTS: '这个用户已登记。',
  USER_OWNER_REQUIRED: '请填写用户账号。',
  USER_OWNER_FORBIDDEN: '访客不能填写用户账号。',
  INVALID_ARGUMENT: '请核对用户类型和账号格式。',
  IDENTITY_SOURCE_UNAVAILABLE: '无法访问本地用户目录。',
  IDENTITY_OVERRIDE_FORBIDDEN: '当前会话无权登记本地用户。',
};

export function localUserName(row: LocalUser): string | null {
  for (const value of [row.displayName, row.nickname, row.realName]) {
    const name = value?.trim();
    if (name) return name;
  }
  return null;
}

export function memberDisplayNames(rows: readonly LocalUser[]): ReadonlyMap<string, string> {
  const names = new Map<string, string>();
  for (const row of rows) {
    const name = localUserName(row);
    if (row.kind === 'member' && row.owner && name !== null) names.set(row.owner, name);
  }
  return names;
}

export function createContactUsersPort(
  client: GeneratedClient | undefined,
  methodAccess: MethodAccess | undefined,
): ContactUsersPort | undefined {
  const port = client?.identity?.users;
  if (!port || typeof port.list !== 'function' || accessRefusal(methodAccess, 'identity.users.list') !== null) {
    return undefined;
  }
  const list = async () => {
    const { users } = await port.list({});
    if (!Array.isArray(users)) throw new TypeError('Invalid local user directory');
    return users;
  };
  if (typeof port.add !== 'function' || accessRefusal(methodAccess, 'identity.users.add') !== null) return { list };

  const add: AddLocalUser = async (params) => {
    try {
      const result = await port.add(params);
      const user = result?.user;
      const expectedOwner = params.kind === 'member' ? params.owner?.trim() : null;
      if (typeof user?.userKey !== 'string' || !user.userKey || user.kind !== params.kind || user.owner !== expectedOwner) {
        return UNKNOWN_LOCAL_USER_ADD;
      }
      return { kind: 'ok' };
    } catch (error) {
      if (!(error instanceof ClientError) || error.dispatch === 'unknown' || error.code === 'DAEMON_ERROR') {
        return UNKNOWN_LOCAL_USER_ADD;
      }
      return { kind: 'failed', text: ADD_ERRORS[error.code] ?? '新增本地用户失败。' };
    }
  };
  return { list, add };
}
