const USER_URI = /^user:u\.(?:ou_[0-9a-f]{16,64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/;

/** A phone session names its user by the bare account id (`u.…`); everywhere else the user is `user:u.…`. */
export function userAddress(identity?: string): string | undefined {
  return identity?.startsWith('u.') ? `user:${identity}` : identity;
}

/** `value` when a reader may see it as a name. An opaque account id never is one, with or without its prefixes. */
export function readableName(value: string | null | undefined): string | undefined {
  const name = value?.trim();
  const owner = name?.replace(/^user:/, '');
  return !owner || isCanonicalUserUri(`user:${owner}`) || isCanonicalUserUri(`user:u.${owner}`) ? undefined : name;
}

/** Stands for a person without a name in a list, told apart by the end of the address as in the recent chats. */
export function unnamedPerson(address: string): string {
  return `联系人 · ${address.slice(-4)}`;
}

export function isCanonicalUserUri(value: unknown): value is string {
  return typeof value === 'string' && USER_URI.test(value);
}
