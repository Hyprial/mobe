const USER_URI = /^user:u\.(?:ou_[0-9a-f]{16,64}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/;

export function isCanonicalUserUri(value: unknown): value is string {
  return typeof value === 'string' && USER_URI.test(value);
}
