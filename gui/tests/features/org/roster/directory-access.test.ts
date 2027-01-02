import { describe, expect, it } from 'vitest';
import type { OrgStore } from '../../../../src/features/org/impl/domain/context';
import type { OrgDomainSnapshot } from '../../../../src/features/org';
import { orgManageModel } from '../../../../src/features/org/impl/manage/org-manage-view-model';
import { createOrgLiveSourceForPort } from '../../../support/org-backend';
import { agentTarget, domainError, notServed, orgList, orgPortDouble } from '../../../support/org/shell-harness';

const parent = 'group-acme';
const child = 'group-design';
const mine = 'u.ou_aaaaaaaaaaaaaaaa';
const peer = 'u.ou_bbbbbbbbbbbbbbbb';
const shared = 'a.shared';
const privateAgent = 'a.private';

async function directory() {
  const state = {
    failure: '', seats: 1, uid: mine, deviceId: 'dev-a', deviceOwner: 'user:me',
    space: 'space-child', listed: true, self: 'user:me', network: '',
  };
  const port = orgPortDouble((method, params) => {
    switch (method) {
      case 'org.list': return orgList([
        { org: parent, role: 'owner', current: true },
        ...(state.listed ? [{ org: child, role: 'owner' as const, parent, spaceId: state.space }] : []),
      ]);
      case 'targets': return {
        targets: [agentTarget(shared, [parent, child]), agentTarget(privateAgent, [child]), agentTarget('a.local')],
        orgDirectoryStatus: { [parent]: 'ok', [child]: 'ok' },
      };
      case 'hosts': return { hosts: [] };
      case 'org.network': {
        const org = String(params.org);
        const self = { deviceId: state.deviceId, owner: state.self };
        const device = { ...self, owner: state.deviceOwner, presence: 'online', updatedAt: '1' };
        const problem = org === child ? state.network : '';
        return {
          orgs: [problem === 'wrong org' ? parent : org], self,
          unavailableOrgs: problem === 'unavailable' ? [{ org }] : [],
          dataProblems: problem === 'inconsistent' ? [{ org }] : [],
          paneStatus: { directory: { available: true }, mappedPeers: { available: false }, sidecar: { available: false } },
          directory: { [org]: problem === 'duplicate device' ? [device, device] : [device] },
        };
      }
      case 'orgfs.spaces': return { spaces: [state.space, `space-${parent}`].map(space_id => ({
        space_id, owner: 'user:me', name: space_id, created_at: '1',
      })) };
      case 'orgfs.status': return { space_id: params.spaceId };
      case 'orgfs.ls': return { nodes: [] };
      case 'orgfs.members': {
        const target = params.spaceId === state.space;
        const failure = target ? state.failure : '';
        if (failure === 'ORG_ACTION_NOT_AUTHORIZED' || failure === 'SERVICE_UNAVAILABLE') {
          throw domainError(failure, method, 'dispatched');
        }
        const member = (user: string, uidRef: string, index: number) => ({
          user, ...(uidRef ? { uidRef } : {}), space_id: params.spaceId, mode: 'rw', added_by: 'user:me', added_at: String(index),
        });
        return {
          ...(failure ? { identityError: failure } : {}),
          members: [member('user:bob', peer, 0), ...Array.from({ length: target ? state.seats : 1 },
            (_, i) => member(state.self, target ? state.uid : mine, i + 1))],
        };
      }
      default: return notServed(method);
    }
  });
  const source = createOrgLiveSourceForPort(port);
  let snapshot = source.initial;
  const store: OrgStore = { get: () => snapshot, update: next => { snapshot = next(snapshot); } };
  const gateway = source.createGateway(store);
  await gateway.refresh(parent);
  await gateway.loadOrgDetail(child);
  const focus = () => gateway.loadOrgDetail(child, {
    roster: snapshot.details[child].rosterScope!, signal: new AbortController().signal,
  });
  return { state, gateway, focus, get: store.get };
}

function sheet(snapshot: OrgDomainSnapshot) {
  return orgManageModel({
    snapshot, viewedId: parent, requestedTab: 'sub-orgs', detailError: null,
    sheet: { kind: 'sub-org', orgId: child },
    offers: { createSubOrg: true, deleteOrg: true, invite: true, remove: true, rename: true },
  }).subOrg;
}

function expectHidden(snapshot: OrgDomainSnapshot) {
  expect(snapshot.details[child]).toMatchObject({ people: null, agents: null, machines: null, network: null });
  expect(snapshot.details[child].previousRoster).toBeUndefined();
  expect(snapshot.orgAgentDirectory?.[child] ?? null).toBeNull();
  expect(snapshot.orgAgentDirectoryStatus?.[child]).not.toBe('ok');
  expect(snapshot.agentOrgs?.[privateAgent]).toBeUndefined();
  expect(snapshot.agentOrgs?.[shared]).toEqual([parent]);
  expect(snapshot.agentOrgs?.['a.local']).toEqual([]);
  expect(snapshot.orgAgentDirectory?.[parent]?.map(row => row.id)).toEqual([shared]);
  expect(sheet(snapshot)).toMatchObject({ agents: null, deletable: false });
}

describe('organisation access across directory refreshes', () => {
  it.each(['full', 'focus', 'detail'])('removes both directions of Agent visibility after a %s refusal', async mode => {
    const { get, gateway, state, focus } = await directory();
    expect(sheet(get())).toMatchObject({ agents: [shared, privateAgent], deletable: true });
    state.failure = mode === 'detail' ? 'ORG_ACTION_NOT_AUTHORIZED' : 'MEMBER_REVOKED';
    if (mode === 'full') await gateway.refresh(child);
    else if (mode === 'focus') await focus();
    else await gateway.loadOrgDetail(child);
    expectHidden(get());
    await gateway.refresh(parent);
    expectHidden(get());
    await gateway.refresh(null, { listOnly: true });
    expectHidden(get());
  });

  it.each([0, 2])('does not publish another person with %i self seats', async count => {
    const { get, gateway, state, focus } = await directory();
    state.seats = count;
    await focus();
    expectHidden(get());
    await gateway.refresh(child);
    expectHidden(get());
  });

  it.each(['MEMBER_REVOKED', 'ORG_ACTION_NOT_AUTHORIZED'])('requires renewed proof after %s', async failure => {
    const { get, gateway, state, focus } = await directory();
    state.failure = failure;
    await focus();
    state.failure = '';
    for (const uid of ['', 'bad', peer, 'u.ou_cccccccccccccccc']) {
      state.uid = uid;
      await gateway.refresh(child);
      expect(get().details[child].identityError).toBe(failure);
    }
    state.uid = mine;
    await gateway.refresh(child);
    expect(sheet(get())).toMatchObject({ agents: [shared, privateAgent], deletable: true });
    expect(get().details[child].people?.length).toBe(2);
  });

  it.each([
    { deviceId: 'other' }, { deviceOwner: 'user:other' }, { space: 'space-other' },
    { self: 'user:other', deviceOwner: 'user:other' },
    { network: 'wrong org' }, { network: 'unavailable' }, { network: 'inconsistent' }, { network: 'duplicate device' },
  ])('ignores a mismatched recovery scope %#', async change => {
    const { get, gateway, state, focus } = await directory();
    state.failure = 'MEMBER_REVOKED';
    await focus();
    Object.assign(state, change, { failure: '' });
    await gateway.refresh(child);
    expect(get().details[child].identityError).toBe('MEMBER_REVOKED');
    expectHidden(get());
  });

  it('keeps the last trusted roster for a later mismatched read', async () => {
    const { get, gateway, state } = await directory();
    state.failure = 'MEMBER_REVOKED';
    await gateway.refresh(child);
    expect(get().details[child].people).toBeNull();
    expect(get().details[child].presentationRoster?.map(person => person.account)).toContain('bob');
  });

  it('does not trust a username-only roster after disappearance and relisting', async () => {
    const { get, gateway, state, focus } = await directory();
    state.failure = 'MEMBER_REVOKED';
    await focus();
    state.listed = false;
    await gateway.refresh(parent);
    expect(get().agentOrgs?.[privateAgent]).toBeUndefined();
    state.listed = true;
    state.failure = '';
    state.uid = '';
    await gateway.refresh(null, { listOnly: true });
    await gateway.loadOrgDetail(child);
    expectHidden(get());
    state.uid = mine;
    await gateway.refresh(child);
    expect(get().agentOrgs?.[privateAgent]).toEqual([child]);
  });

  it('keeps a temporary failure distinct from a rejected membership', async () => {
    const { get, state, focus } = await directory();
    state.failure = 'SERVICE_UNAVAILABLE';
    await focus();
    expect(get().details[child].previousRoster?.map(person => person.account)).toContain('bob');
    expect(get().agentOrgs?.[privateAgent]).toEqual([child]);
  });
});
