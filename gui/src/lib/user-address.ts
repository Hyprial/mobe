const USER_URI = /^user:u\.(?:ou_[0-9a-f]{16,64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/;

/** A phone session names its user by the bare account id (`u.…`); everywhere else the user is `user:u.…`. */
export function userAddress(identity?: string): string | undefined {
  return identity?.startsWith('u.') ? `user:${identity}` : identity;
}

export function localUserAddress(identity?: string | null): string | undefined {
  const owner = identity?.replace(/^user:/, '');
  return owner && owner === owner.trim() && !owner.includes(':') ? `user:${owner}` : undefined;
}

/** `value` as a reader may see it, without the `user:` prefix. An opaque account id is never a name. */
export function readableName(value: string | null | undefined): string | undefined {
  const owner = value?.trim().replace(/^user:/, '').trim();
  return !owner || isCanonicalUserUri(`user:${owner}`) || isCanonicalUserUri(`user:u.${owner}`) ? undefined : owner;
}

/** Stands for a person without a name in a list, told apart by the end of the address as in the recent chats. */
export function unnamedPerson(address: string): string {
  return `联系人 · ${address.slice(-4)}`;
}

export function isCanonicalUserUri(value: unknown): value is string {
  return typeof value === 'string' && USER_URI.test(value);
}
