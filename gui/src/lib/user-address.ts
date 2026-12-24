const USER_URI = /^user:u\.(?:ou_[0-9a-f]{16,64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/;

/** A phone session names its user by the bare account id (`u.…`); everywhere else the user is `user:u.…`. */
export function userAddress(identity?: string): string | undefined {
  return identity?.startsWith('u.') ? `user:${identity}` : identity;
}

export function isCanonicalUserUri(value: unknown): value is string {
  return typeof value === 'string' && USER_URI.test(value);
}
