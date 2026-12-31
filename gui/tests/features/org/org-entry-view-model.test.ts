import { describe, expect, it } from 'vitest';
import { UNWIRED_SNAPSHOT } from '../../../src/features/org';
import {
  accountOrgLine,
  objectOrgPillModel,
  orgPillModel,
  orgSwitcherRows,
  selectionFor,
} from '../../../src/features/org/impl/entry/org-entry-view-model';
import type {
  OrgDetail,
  OrgDomainSnapshot,
  OrgPerson,
  OrgSummary,
} from '../../../src/features/org/impl/domain/types';

function org(id: string, role: OrgSummary['role'], parentId: string | null = null): OrgSummary {
  return {
    id,
    name: id.replace(/^group-/, ''),
    kind: 'work',
    role,
    lifecycle: 'active',
    ownerLabel: null,
    authorityDevice: null,
    deviceCount: null,
    parentId,
    tailnetId: null,
  };
}

function person(id: string, isMe = false): OrgPerson {
  return {
    id,
    displayName: id.replace(/^user:/, ''),
    account: id.replace(/^user:/, ''),
    role: 'member',
    source: 'orgfs',
    sync: 'synced',
    isMe,
    machineIds: [],
    agentIds: [],
  };
}

function detail(people: readonly OrgPerson[] | null): OrgDetail {
  return {
    people,
    agents: null,
    machines: null,
    spaces: null,
    files: {},
    trash: {},
    config: null,
    routes: null,
    stats: null,
    updatedAt: null,
  };
}

const ORGS = [
  org('group-acme', 'owner'),
  org('group-beta', null),
  org('group-acme-design', 'member', 'group-acme'),
];

function ready(overrides: Partial<OrgDomainSnapshot> = {}): OrgDomainSnapshot {
  return { ...UNWIRED_SNAPSHOT, status: 'ready', orgs: ORGS, currentOrgId: 'group-acme', ...overrides };
}

describe('orgPillModel', () => {
  it('is unwired, loading or error before a list is known', () => {
    expect(orgPillModel(UNWIRED_SNAPSHOT, null)).toEqual({ status: 'unwired', current: null });
    expect(orgPillModel({ ...UNWIRED_SNAPSHOT, status: 'loading' }, null)).toEqual({ status: 'loading', current: null });
    expect(orgPillModel({ ...UNWIRED_SNAPSHOT, status: 'error', readError: 'x' }, null)).toEqual({ status: 'error', current: null });
  });

  it('is none for an empty list', () => {
    expect(orgPillModel(ready({ orgs: [], currentOrgId: null }), null)).toEqual({ status: 'none', current: null });
  });

  it('is error, not none, when a re-read failed over an empty list', () => {
    expect(orgPillModel(ready({ orgs: [], currentOrgId: null, status: 'error', readError: 'x' }), null))
      .toEqual({ status: 'error', current: null });
    expect(orgPillModel(ready({ status: 'error', readError: 'x' }), null).status).toBe('ready');
  });

  it('names the viewed organisation, and keeps it while a refresh is loading', () => {
    expect(orgPillModel(ready(), 'group-beta')).toEqual({ status: 'ready', current: { id: 'group-beta', name: 'beta' } });
    expect(orgPillModel(ready({ status: 'loading' }), 'group-acme').current?.name).toBe('acme');
  });
});

describe('orgSwitcherRows', () => {
  it('keeps confirmed ownership when the local authority has no sync estimate', () => {
    const snapshot = ready({ orgs: [{
      ...org('group-acme', 'owner'),
      authority: {
        policy: 'owner-grant', authorities: ['node-1'], eligibleDevices: ['node-1'],
        syncState: 'unknown', localRole: null, leaseRemainingSeconds: null,
      },
    }] });
    expect(orgSwitcherRows(snapshot, null)[0]).toMatchObject({ manageable: true, roleLabel: '所有者 · OrgFS 空间' });
  });

  it('lists the tree with role subtitles, the viewed row and owner-only manage', () => {
    expect(orgSwitcherRows(ready(), 'group-acme-design')).toEqual([
      { id: 'group-acme', name: 'acme', depth: 0, roleLabel: '所有者 · OrgFS 空间', current: false, manageable: true, viewable: false },
      { id: 'group-acme-design', name: 'acme-design', depth: 1, roleLabel: '成员 · OrgFS 空间', current: true, manageable: false, viewable: true },
      { id: 'group-beta', name: 'beta', depth: 0, roleLabel: '角色未确认', current: false, manageable: false, viewable: false },
    ]);
  });

  it('places every descendant directly under its parent, deepest last, whatever the list order', () => {
    const orgs = [
      org('group-z-leaf', 'member', 'group-y-child'),
      org('group-root-b', 'member'),
      org('group-y-child', 'owner', 'group-root-a'),
      org('group-root-a', 'owner'),
    ];
    expect(orgSwitcherRows(ready({ orgs, currentOrgId: 'group-root-a' }), null).map((row) => [row.id, row.depth])).toEqual([
      ['group-root-b', 0], ['group-root-a', 0], ['group-y-child', 1], ['group-z-leaf', 2],
    ]);
  });

  it('is empty without a list', () => {
    expect(orgSwitcherRows(UNWIRED_SNAPSHOT, null)).toEqual([]);
  });
});

describe('selectionFor', () => {
  it('writes null for the daemon current organisation and the id otherwise', () => {
    expect(selectionFor('group-acme', ready())).toBeNull();
    expect(selectionFor('group-beta', ready())).toBe('group-beta');
  });
});

describe('accountOrgLine', () => {
  it('names the role and the viewed organisation', () => {
    expect(accountOrgLine(ready(), null)).toBe('所有者 · acme');
    expect(accountOrgLine(ready(), 'group-acme-design')).toBe('成员 · acme-design');
    expect(accountOrgLine(ready(), 'group-beta')).toBe('角色未确认 · beta');
  });

  it('says there is no organisation only for a read empty list', () => {
    expect(accountOrgLine(ready({ orgs: [], currentOrgId: null }), null)).toBe('还没有组织');
    expect(accountOrgLine(ready({ orgs: [], currentOrgId: null, status: 'error', readError: 'read failed' }), null)).toBe('组织读取失败');
  });

  it('draws no line while unwired, loading without a list, or failed without a list', () => {
    expect(accountOrgLine(UNWIRED_SNAPSHOT, null)).toBeNull();
    expect(accountOrgLine({ ...UNWIRED_SNAPSHOT, status: 'loading' }, null)).toBeNull();
    expect(accountOrgLine({ ...UNWIRED_SNAPSHOT, status: 'error', readError: 'x' }, null)).toBeNull();
  });
});

describe('objectOrgPillModel', () => {
  const withPeople = ready({
    details: {
      'group-acme': detail([person('user:me', true), person('user:zhou')]),
      'group-beta': detail([person('user:zhou')]),
      'group-acme-design': detail(null),
    },
  });

  it('shows no pill for a group conversation', () => {
    expect(objectOrgPillModel({ kind: 'group', conversationId: 'g1' }, withPeople, null)).toBeNull();
  });

  it('names the shared organisation for a person, the viewed one first, and counts the rest', () => {
    expect(objectOrgPillModel({ kind: 'person', userId: 'zhou' }, withPeople, 'group-beta')).toEqual({
      kind: 'org', orgId: 'group-beta', name: 'beta', more: 1,
    });
    expect(objectOrgPillModel({ kind: 'person', userId: 'zhou' }, withPeople, 'group-acme-design')).toEqual({
      kind: 'org', orgId: 'group-acme', name: 'acme', more: 1,
    });
  });

  it('shows no pill for a person sharing no read organisation', () => {
    expect(objectOrgPillModel({ kind: 'person', userId: 'nobody' }, withPeople, null)).toBeNull();
  });

  it('names an agent’s organisations from the directory, and offers join or create for none', () => {
    const agents = ready({ agentOrgs: { 'a.one': ['group-acme-design', 'group-beta'], 'a.two': [], 'a.gone': ['group-left'] } });
    expect(objectOrgPillModel({ kind: 'agent', agentId: 'a.one' }, agents, 'group-beta')).toEqual({
      kind: 'org', orgId: 'group-beta', name: 'beta', more: 1,
    });
    expect(objectOrgPillModel({ kind: 'agent', agentId: 'a.two' }, agents, null)).toEqual({ kind: 'join' });
    expect(objectOrgPillModel({ kind: 'agent', agentId: 'a.gone' }, agents, null)).toEqual({ kind: 'join' });
  });

  it('shows nothing for an agent while the directory is unknown', () => {
    expect(objectOrgPillModel({ kind: 'agent', agentId: 'a.one' }, ready({ agentOrgs: null }), null)).toBeNull();
    expect(objectOrgPillModel({ kind: 'agent', agentId: 'a.unlisted' }, ready({ agentOrgs: {} }), null)).toBeNull();
  });
});
