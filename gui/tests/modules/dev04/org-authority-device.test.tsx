/*
 * Decision record (GUI rework P3, 2026-12-09; P3-plan §6.3, owner #21):
 * the new organisation page draws no 离开组织 or 删除根组织 entry, so the cases
 * that clicked them on the old settings page left with it. The data-layer
 * mapping of org.list authorityDevice stays here.
 */
import { describe, expect, it } from 'vitest';
import type { OrgStore } from '../../../src/features/org/impl/domain/context';
import type { OrgDomainSnapshot } from '../../../src/features/org/impl/domain/types';
import { createOrgLiveSourceForPort } from '../../support/org-backend';

function fakePort(result: (method: string) => unknown) {
  const calls: string[] = [];
  return {
    calls,
    async request(method: string) {
      calls.push(method);
      return result(method);
    },
  };
}

function memoryStore(initial: OrgDomainSnapshot): OrgStore {
  let current = initial;
  return {
    get: () => current,
    update: (next) => {
      current = next(current);
    },
  };
}

function row(org: string, authorityDevice?: boolean | null) {
  return {
    org,
      name: String(org).replace(/^group-/, ''),
    spaceId: `space-${org}`,
    role: 'owner',
    devices: 1,
    state: 'active',
    ...(authorityDevice === undefined ? {} : { authorityDevice }),
  };
}

describe('org.list authorityDevice 映射', () => {
  it('true/false/null 原样映射，字段缺失保持 null 不推断', async () => {
    const port = fakePort(() => ({
      orgs: [
        row('group-true', true),
        row('group-false', false),
        row('group-null', null),
        row('group-missing'),
      ],
      leftOrgs: [],
    }));
    const source = createOrgLiveSourceForPort(port);
    const store = memoryStore(source.initial);

    await source.createGateway(store).refresh(null);

    expect(store.get().orgs?.map((org) => org.authorityDevice)).toEqual([
      true,
      false,
      null,
      null,
    ]);
    expect(port.calls).not.toContain('org.leave');
  });
});
