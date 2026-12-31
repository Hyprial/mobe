import { describe, expect, it } from 'vitest';
import type { OrgStore } from '../../../src/features/org/impl/domain/context';
import {
  childOrgs,
  orgTree,
  resolveViewedOrgId,
  rootOf,
} from '../../../src/features/org';
import type {
  OrgDomainSnapshot,
  OrgSummary,
} from '../../../src/features/org/impl/domain/types';
import { UNWIRED_SNAPSHOT } from '../../../src/features/org';
import {
  createOrgLiveSourceForPort,
  createOrgfsRequestApiForPort,
  createOrgRequestApiForPort,
} from '../../support/org-backend';
import { CREATE_TO_REPEAT, createToRepeat, domainError } from '../../support/org/shell-harness';

function fakePort(result: (method: string, params: Record<string, unknown>) => unknown) {
  const calls: { method: string; params: Record<string, unknown> }[] = [];
  return {
    calls,
    async request(method: string, params: Record<string, unknown>) {
      calls.push({ method, params });
      return result(method, params);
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

function org(id: string, parentId: string | null = null): OrgSummary {
  return {
    id,
    name: id.replace(/^group-/, ''),
    kind: 'work',
    role: 'member',
    lifecycle: 'active',
    ownerLabel: null,
    authorityDevice: null,
    deviceCount: null,
    parentId,
    tailnetId: null,
  };
}

const LIST = {
  ok: true,
  leftOrgs: [],
  notices: [],
  orgs: [
    { org: 'group-acme',
        name: 'acme',
        spaceId: 'space-acme', role: 'owner', devices: 2, state: 'active', kind: 'work', current: true, authorityDevice: true, tailnetId: 'tn-acme' },
    { org: 'group-acme-design',
        name: 'acme-design',
        spaceId: 'space-design', role: 'member', devices: 0, state: 'active', kind: 'work', current: false, authorityDevice: null, parent: 'group-acme', tailnetId: 'tn-acme' },
    { org: 'group-beta',
        name: 'beta',
        spaceId: null, role: null, devices: 1, state: 'active', kind: 'work', current: false, authorityDevice: null },
  ],
};

const CREATE_SPACE_ID = '11111111-1111-4111-8111-111111111111';
const CREATE_ACL_SPACE_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';

const CREATE_RESULT = {
  org: 'group-acme-ops',
  name: 'acme-ops',
  spaceId: CREATE_SPACE_ID,
  aclSpaceId: CREATE_ACL_SPACE_ID,
  space: { spaceId: CREATE_SPACE_ID, name: 'group-acme-ops', owner: 'user:me', createdAt: '2026-12-09T09:30:00Z' },
  aclSpace: { spaceId: CREATE_ACL_SPACE_ID, name: 'group-acme-ops-acl', owner: 'user:me', createdAt: '2026-12-09T09:30:00Z' },
  existed: false,
  aclExisted: false,
  tailnetInitialized: true,
  published: true,
  devicePublished: true,
};

const INVITE_RESULT = {
  org: 'group-acme',
  spaceId: 'space-acme',
  aclSpaceId: 'space-acme-acl',
  link: 'https://mobe.example/join#v2.example-only',
  deepLink: 'mobe://join#v2.example-only',
  command: "mobe org join 'https://mobe.example/join#v2.example-only'",
  invite: 'mobe-invite:v2:example-only',
  expiresAt: '2026-12-09T09:30:00Z',
};

describe('org list rows carry the tree', () => {
  it('maps parent and tailnetId onto every summary, null when absent', async () => {
    const port = fakePort((method) => {
      if (method === 'org.list') return LIST;
      if (method === 'targets') return { ok: true, targets: [] };
      throw Object.assign(new Error('unused'), { code: 'NOT_FOUND' });
    });
    const source = createOrgLiveSourceForPort(port);
    const store = memoryStore(source.initial);
    const gateway = source.createGateway(store);
    await gateway.refresh(null);
    const orgs = store.get().orgs ?? [];
    expect(orgs.map((row) => [row.id, row.parentId, row.tailnetId])).toEqual([
      ['group-acme', null, 'tn-acme'],
      ['group-acme-design', 'group-acme', 'tn-acme'],
      ['group-beta', null, null],
    ]);
  });
});

describe('roster detail lifetime', () => {
  it('rejects a mixed roster instead of displaying rows from another space', async () => {
    const port = fakePort(() => ({ members: ['space-acme', 'space-other'].map(space_id => ({
      space_id, user: 'user:me', mode: 'rw', added_by: 'user:me', added_at: '1',
    })) }));
    await expect(createOrgfsRequestApiForPort(port).members('space-acme')).rejects.toThrow(/格式不正确/);
  });

  it.each([{ spaceId: 'space-new' }, { role: 'member' }])('discards a delayed read when the same id changes %o', async change => {
    const row = LIST.orgs[0]!;
    let changed = false;
    let release!: () => void;
    const waiting = new Promise<void>(resolve => { release = resolve; });
    const port = fakePort(async method => {
      if (method === 'org.list') return { ...LIST, orgs: [changed ? { ...row, ...change } : row] };
      if (method === 'targets') return { targets: [] };
      if (method === 'orgfs.members') {
        await waiting;
        return { members: [] };
      }
      throw new Error('unused');
    });
    const source = createOrgLiveSourceForPort(port);
    const store = memoryStore(source.initial);
    const gateway = source.createGateway(store);
    await gateway.refresh(null, { listOnly: true });
    const pending = gateway.loadOrgDetail(row.org);
    changed = true;
    await gateway.refresh(null, { listOnly: true });
    release();
    await pending;
    expect(store.get().details[row.org]).toBeUndefined();
  });
});

describe('createOrg under a parent', () => {
  it('sends parent to org.create and returns a summary that names it', async () => {
    const port = fakePort((method) => {
      if (method === 'org.create') return CREATE_RESULT;
      throw new Error(`unexpected ${method}`);
    });
    const api = createOrgRequestApiForPort(port);
    const outcome = await api.createOrg('group-acme-ops', CREATE_SPACE_ID, 'group-acme');
    expect(port.calls).toEqual([
      { method: 'org.create', params: { name: 'group-acme-ops', spaceId: CREATE_SPACE_ID, parent: 'group-acme' } },
    ]);
    expect(outcome.org.parentId).toBe('group-acme');
  });

  it('leaves parent out of the request for a root organisation', async () => {
    const port = fakePort(() => CREATE_RESULT);
    await createOrgRequestApiForPort(port).createOrg('group-acme-ops', CREATE_SPACE_ID);
    expect(port.calls[0]?.params).toEqual({ name: 'group-acme-ops', spaceId: CREATE_SPACE_ID });
  });

  it.each([
    ['saved', createToRepeat('saved'), { message: CREATE_TO_REPEAT.saved.cause, unknown: true, commitState: 'saved' }],
    ['unknown', createToRepeat('unknown'), { message: CREATE_TO_REPEAT.unknown.cause, unknown: true, commitState: 'unknown' }],
    ['not stated', domainError('SUBMIT_OUTCOME_UNKNOWN', 'org.create', 'dispatched'), { message: 'SUBMIT_OUTCOME_UNKNOWN' }],
  ])('sends once and answers with the cause when the commit state is %s', async (_state, error, expected) => {
    const port = fakePort(() => { throw error; });
    const source = createOrgLiveSourceForPort(port);
    const result = await source.createGateway(memoryStore(source.initial)).createOrg('acme-ops', 'group-acme', CREATE_SPACE_ID);
    expect(result).toEqual({ kind: 'failed', code: 'SUBMIT_OUTCOME_UNKNOWN', ...expected });
    expect(port.calls.map((call) => call.method)).toEqual(['org.create']);
  });

  it('passes the parent and one generated space ID through the gateway', async () => {
    const port = fakePort((method, params) => {
      if (method === 'org.create') {
        const spaceId = String(params.spaceId);
        return { ...CREATE_RESULT, spaceId, space: { ...CREATE_RESULT.space, spaceId } };
      }
      if (method === 'org.list') return LIST;
      if (method === 'targets') return { ok: true, targets: [] };
      throw Object.assign(new Error('unused'), { code: 'NOT_FOUND' });
    });
    const source = createOrgLiveSourceForPort(port);
    const store = memoryStore(source.initial);
    const gateway = source.createGateway(store);
    await gateway.createOrg('acme-ops', 'group-acme');
    expect(port.calls.find((call) => call.method === 'org.create')?.params).toEqual({
      name: 'acme-ops',
      spaceId: expect.any(String),
      parent: 'group-acme',
    });
  });
});

describe('one-time invitation contract', () => {
  it('does not display an unverified invitation when an account check was requested', async () => {
    const port = fakePort(() => INVITE_RESULT);
    await expect(createOrgRequestApiForPort(port).invite('group-acme', true)).rejects.toThrow(/格式不正确/);
    expect(port.calls).toEqual([{ method: 'org.invite', params: { org: 'group-acme', verifyAccount: true } }]);
  });

  it.each([
    ['mobe://join#v4.', 'mobe-invite:v4:'],
    ['mobe://other#v4.test', 'mobe-invite:v4:test'],
    ['mobe://join#v4.one', 'mobe-invite:v4:two'],
    ['mobe://join#v4.one', 'mobe-invite:v4:one'],
  ])('never offers an inconsistent account invitation (%s)', async (link, invite) => {
    const port = fakePort(() => ({ ...INVITE_RESULT, link, deepLink: link, invite }));
    await expect(createOrgRequestApiForPort(port).invite('group-acme', true)).rejects.toThrow(/格式不正确/);
    expect(port.calls).toHaveLength(1);
  });

  it('sends only the organisation and does not require retired reply fields', async () => {
    const port = fakePort(() => INVITE_RESULT);
    const result = await createOrgRequestApiForPort(port).invite('group-acme');
    expect(port.calls).toEqual([{ method: 'org.invite', params: { org: 'group-acme' } }]);
    expect(result).toMatchObject({ link: INVITE_RESULT.link, joinCommand: INVITE_RESULT.command });
  });
});

describe('org tree selectors', () => {
  const orgs = [
    org('group-acme'),
    org('group-beta'),
    org('group-acme-design', 'group-acme'),
    org('group-acme-design-ux', 'group-acme-design'),
    org('group-acme-ops', 'group-acme'),
    org('group-lost-child', 'group-not-joined'),
  ];

  it('orders children under their parent with depth, keeping list order', () => {
    expect(orgTree(orgs).map((row) => [row.org.id, row.depth])).toEqual([
      ['group-acme', 0],
      ['group-acme-design', 1],
      ['group-acme-design-ux', 2],
      ['group-acme-ops', 1],
      ['group-beta', 0],
      ['group-lost-child', 0],
    ]);
  });

  it('survives a parent cycle without dropping or repeating rows', () => {
    const cyclic = [org('group-a', 'group-b'), org('group-b', 'group-a')];
    const ids = orgTree(cyclic).map((row) => row.org.id);
    expect(ids.slice().sort()).toEqual(['group-a', 'group-b']);
  });

  it('lists direct children only', () => {
    expect(childOrgs(orgs, 'group-acme').map((row) => row.id)).toEqual([
      'group-acme-design',
      'group-acme-ops',
    ]);
    expect(childOrgs(orgs, 'group-beta')).toEqual([]);
  });

  it('finds the joined root, stopping where the parent is not joined', () => {
    expect(rootOf(orgs, 'group-acme-design-ux')?.id).toBe('group-acme');
    expect(rootOf(orgs, 'group-acme')?.id).toBe('group-acme');
    expect(rootOf(orgs, 'group-lost-child')?.id).toBe('group-lost-child');
    expect(rootOf(orgs, 'group-missing')).toBeNull();
  });
});

describe('resolveViewedOrgId', () => {
  const snapshot = (currentOrgId: string | null, ids: readonly string[] | null): OrgDomainSnapshot => ({
    ...UNWIRED_SNAPSHOT,
    status: 'ready',
    orgs: ids === null ? null : ids.map((id) => org(id)),
    currentOrgId,
  });

  it('uses the shell choice when it is listed', () => {
    expect(resolveViewedOrgId('group-beta', snapshot('group-acme', ['group-acme', 'group-beta']))).toBe('group-beta');
  });

  it('falls back to the daemon current org when the shell choice is not listed', () => {
    expect(resolveViewedOrgId('group-gone', snapshot('group-acme', ['group-acme', 'group-beta']))).toBe('group-acme');
  });

  it('uses the daemon current org when the shell has no choice', () => {
    expect(resolveViewedOrgId(null, snapshot('group-beta', ['group-acme', 'group-beta']))).toBe('group-beta');
  });

  it('takes the first row when the daemon current org is not listed', () => {
    expect(resolveViewedOrgId(null, snapshot(null, ['group-acme', 'group-beta']))).toBe('group-acme');
    expect(resolveViewedOrgId(null, snapshot('group-gone', ['group-acme']))).toBe('group-acme');
  });

  it('is null without organisations', () => {
    expect(resolveViewedOrgId('group-acme', snapshot(null, []))).toBeNull();
    expect(resolveViewedOrgId('group-acme', snapshot(null, null))).toBeNull();
  });
});
