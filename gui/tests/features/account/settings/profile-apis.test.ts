/*
 * Decision record (GUI rework P4 layer D, 2026-12-09): the display-name port over user.profile.get/set. A method
 * the catalog does not admit is absent (§4.7), a malformed answer is an error, and a revision conflict carries
 * the daemon's current value. The fake client stands in for the generated client's two methods only.
 */
import { describe, expect, it, vi } from 'vitest';
import { DomainError, type MethodAccess, type RequestDiagnostics } from '../../../../src/client';
import type { GeneratedClient } from '../../../../src/client/generated';
import { createUserProfileApis, ProfileConflict } from '../../../../src/features/account';

const diagnostics: RequestDiagnostics = {
  method: 'user.profile.set', requestId: null, status: null, dispatch: 'dispatched',
  catalogDigest: null, attempts: 1, startedAt: 0, durationMs: 0,
};

function fakeClient() {
  const get = vi.fn();
  const set = vi.fn();
  return { get, set, client: { user: { profile: { get, set } } } as unknown as GeneratedClient };
}

describe('user profile ports', () => {
  it('has no method when the client lacks user.profile', () => {
    expect(createUserProfileApis({ client: {} as GeneratedClient })).toEqual({});
  });

  it('omits a method the catalog does not admit', () => {
    const access: MethodAccess = (method) => method === 'user.profile.set'
      ? { available: false, code: 'METHOD_NOT_FOUND' }
      : { available: true };
    const apis = createUserProfileApis({ client: fakeClient().client, methodAccess: access });
    expect(typeof apis.get).toBe('function');
    expect(apis.set).toBeUndefined();
  });

  it('accepts a full-length name made of Unicode characters', async () => {
    const { client, get } = fakeClient();
    const result = { displayName: '🐬'.repeat(64), revision: 2 };
    get.mockResolvedValueOnce(result);
    await expect(createUserProfileApis({ client }).get!()).resolves.toEqual(result);
  });

  it('reads the profile, an unset name included, and passes the signal', async () => {
    const { client, get } = fakeClient();
    get.mockResolvedValueOnce({ displayName: null, revision: 0 });
    const signal = new AbortController().signal;
    await expect(createUserProfileApis({ client }).get!(signal)).resolves.toEqual({ displayName: null, revision: 0 });
    expect(get).toHaveBeenCalledWith({}, { signal });
  });

  it.each([
    [{ displayName: '', revision: 1 }],
    [{ displayName: 'a'.repeat(65), revision: 1 }],
    [{ displayName: 'Ada', revision: -1 }],
    [{ displayName: 'Ada', revision: 1.5 }],
    [{ displayName: 'Ada' }],
    [null],
  ])('refuses a malformed read %j', async (answer) => {
    const { client, get } = fakeClient();
    get.mockResolvedValueOnce(answer);
    await expect(createUserProfileApis({ client }).get!()).rejects.toThrow('USER_PROFILE_RESULT_INVALID');
  });

  it('sends the target value with the expected revision, and refuses an unset name in the answer', async () => {
    const { client, set } = fakeClient();
    set.mockResolvedValueOnce({ displayName: 'Ada', revision: 4 });
    const apis = createUserProfileApis({ client });
    await expect(apis.set!('Ada', 3)).resolves.toEqual({ displayName: 'Ada', revision: 4 });
    expect(set).toHaveBeenCalledWith({ displayName: 'Ada', expectedRevision: 3 });
    set.mockResolvedValueOnce({ displayName: null, revision: 5 });
    await expect(apis.set!('Ada', 4)).rejects.toThrow('USER_PROFILE_RESULT_INVALID');
  });

  it('turns a revision conflict into ProfileConflict with the current value', async () => {
    const { client, set } = fakeClient();
    set.mockRejectedValueOnce(new DomainError('PROFILE_REVISION_CONFLICT', 'conflict', { displayName: 'Elsewhere', revision: 7 }, diagnostics));
    const error = await createUserProfileApis({ client }).set!('Ada', 3).catch((caught: unknown) => caught);
    expect(error).toBeInstanceOf(ProfileConflict);
    expect((error as ProfileConflict).current).toEqual({ displayName: 'Elsewhere', revision: 7 });
  });

  it('rethrows any other failure unchanged', async () => {
    const { client, set } = fakeClient();
    const failure = new DomainError('PROFILE_NAME_INVALID', 'invalid', null, diagnostics);
    set.mockRejectedValueOnce(failure);
    await expect(createUserProfileApis({ client }).set!('Ada', 3)).rejects.toBe(failure);
  });
});
