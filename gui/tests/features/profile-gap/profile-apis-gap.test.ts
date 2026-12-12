/**
 * DEV-UI-05 behavior tests (2026-12-12): user profile port refusal metadata without inventing profile records.
 */
import { describe, expect, it, vi } from 'vitest';
import type { MethodAccess } from '../../../src/client';
import type { GeneratedClient } from '../../../src/client/generated';
import { createUserProfileApis } from '../../../src/features/account';

describe('DEV-UI-05 user profile port refusals', () => {
  it('returns an empty object when user.profile handlers are absent on the client', () => {
    const decline: MethodAccess = () => ({ available: false, code: 'METHOD_NOT_FOUND' });
    expect(createUserProfileApis({ client: {} as GeneratedClient, methodAccess: decline })).toEqual({});
  });

  it('keeps declined methods undefined without inventing records while exposing refusal details', () => {
    const get = vi.fn();
    const set = vi.fn();
    const client = { user: { profile: { get, set } } } as unknown as GeneratedClient;
    const decline: MethodAccess = () => ({ available: false, code: 'METHOD_NOT_FOUND' });
    const apis = createUserProfileApis({ client, methodAccess: decline });
    expect(apis.get).toBeUndefined();
    expect(apis.set).toBeUndefined();
    expect(apis.refusals).toEqual({
      get: { code: 'METHOD_NOT_FOUND', source: 'user.profile.get' },
      set: { code: 'METHOD_NOT_FOUND', source: 'user.profile.set' },
    });
    expect(get).not.toHaveBeenCalled();
    expect(set).not.toHaveBeenCalled();
  });

  it('exposes only the refused method when one is admitted and the other declined', () => {
    const get = vi.fn(async () => ({ displayName: 'Ada', revision: 2 }));
    const set = vi.fn();
    const client = { user: { profile: { get, set } } } as unknown as GeneratedClient;
    const access: MethodAccess = (method) => (
      method === 'user.profile.set'
        ? { available: false, code: 'METHOD_NOT_FOUND' }
        : { available: true }
    );
    const apis = createUserProfileApis({ client, methodAccess: access });
    expect(typeof apis.get).toBe('function');
    expect(apis.set).toBeUndefined();
    expect(apis.refusals).toEqual({
      set: { code: 'METHOD_NOT_FOUND', source: 'user.profile.set' },
    });
  });
});
