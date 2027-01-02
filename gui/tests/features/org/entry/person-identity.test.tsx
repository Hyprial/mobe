import { act, fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { conversationsModule } from '../../../../src/app/routes/conversations';
import { createGeneratedClient } from '../../../../src/client/generated';
import type { OrgDetail, OrgDomainSnapshot } from '../../../../src/features/org';
import { peopleFromMembers } from '../../../../src/features/org/impl/domain/selectors';
import { objectOrgPillModel } from '../../../../src/features/org/impl/entry/org-entry-view-model';
import { ORGS, ORG_TEAM, ORG_PARTNER, ownerSnapshot, teamDetail } from '../../../support/org-fixture-data';
import { harnessShell, renderOrgShell } from '../../../support/org/shell-harness';
import { backend, selfMember } from '../../account/contacts/contacts-harness';

const accounts = ['sun', 'zhou'];

describe('member identity in the shared person panel', () => {
  it('keeps the selected account beside the matching nickname and organisation', async () => {
    const port = backend({
      'identity.users.list': () => ({
        users: accounts.map(owner => ({
          owner, userKey: `uk-${owner}`, displayName: 'Kai', nickname: null, realName: null,
          kind: 'member', createdAtMs: 1, updatedAtMs: 1,
        })),
      }),
      'orgfs.members': (_, params) => ({
        members: [selfMember(params.spaceId), ...accounts.map((owner, index) => ({
          space_id: params.spaceId, user: `user:${owner}`, uidRef: `u.ou_${String(index).repeat(16)}`,
          mode: 'ro', added_by: 'user:me', added_at: '2',
        }))],
      }),
    });
    const client = createGeneratedClient({
      async invoke<TResult>(method: string, params: object = {}): Promise<TResult> {
        return await port.request(method, params as Record<string, unknown>) as TResult;
      },
    });
    await renderOrgShell(port, {
      extraModules: [conversationsModule],
      capabilities: {
        client,
        methodAccess: method => method === 'identity.users.list'
          ? { available: true } : { available: false, code: 'METHOD_NOT_FOUND' },
      },
    });
    act(() => harnessShell().navigate({ page: 'contacts' }));
    const row = (await screen.findByText(/@zhou/)).closest('li')!;
    fireEvent.click(within(row).getByText('Kai'));
    const panel = await screen.findByRole('complementary', { name: 'Kai' });
    expect(within(panel).getByRole('button', { name: '组织 acme' })).toBeVisible();
    expect(panel).toHaveTextContent('@zhou');
    expect(panel).not.toHaveTextContent(/@sun|u\.ou_/);
  });
});

function roster(...accounts: string[]) {
  return peopleFromMembers({
    members: accounts.map(account => ({ user: `user:${account}`, spaceId: 'space-docs' })),
    spaceId: 'space-docs', spaceOwner: 'user:me', selfOwner: 'user:me', devices: [],
  });
}

const team = { ...ORGS[ORG_TEAM], spaceId: 'space-docs' };
const detail = { ...teamDetail(), people: roster('me', 'zhou') };

function person(overrides: Partial<OrgDetail>, snapshot: Partial<OrgDomainSnapshot> = {}, userId = 'zhou') {
  return objectOrgPillModel({ kind: 'person', userId }, {
    ...ownerSnapshot(), orgs: [team], details: { [ORG_TEAM]: { ...detail, ...overrides } }, ...snapshot,
  }, ORG_TEAM);
}

describe('identity disclosure requires a unique current membership', () => {
  it('uses the roster account for both supported subject keys', () => {
    expect(person({}, {}, 'user:zhou')).toMatchObject({ account: 'zhou' });
    expect(person({})).toMatchObject({ account: 'zhou' });
  });

  it.each([
    { people: roster('zhou') },
    { people: roster('me', 'zhou', 'zhou') },
    { people: roster('me', 'me', 'zhou') },
    { spaces: [] },
  ])('does not disclose an account from an untrusted roster %#', overrides => {
    expect(person(overrides)).not.toEqual(expect.objectContaining({ account: expect.anything() }));
  });

  it.each([
    { identityError: 'MEMBER_REVOKED' },
    { identityIssue: '成员身份未确认' },
    { pendingRoster: { spaceId: team.spaceId, spaceOwner: 'user:me', selfOwner: 'user:me' } },
  ])('drops the stale organisation when membership is not confirmed %#', overrides => {
    expect(person(overrides)).toBeNull();
  });

  it('drops revoked or pending organisations even with a retained roster', () => {
    expect(person({}, { leftOrgs: [ORG_TEAM] })).toBeNull();
    expect(person({}, { orgs: [{ ...team, legacyActive: true }] })).toBeNull();
    expect(person({}, { status: 'error' })).toBeNull();
  });

  it('does not disclose a canonical uid as an account', () => {
    const uid = 'u.ou_aaaaaaaaaaaaaaaa';
    expect(person({ people: roster('me', uid) }, {}, uid)).not.toHaveProperty('account');
  });

  it('requires a unique organisation, a synced self and an unambiguous target', () => {
    const people = roster('me', 'zhou')!;
    const chatTargetId = 'user:u.ou_aaaaaaaaaaaaaaaa';
    expect.soft(person({}, { orgs: [team, team] })).not.toHaveProperty('account');
    expect.soft(person({ people: [{ ...people[0], sync: 'syncing' }, people[1]] })).not.toHaveProperty('account');
    expect.soft(person({ people: people.map(row => ({ ...row, chatTargetId })) })).not.toHaveProperty('account');
    expect.soft(person({ people: [people[0], { ...people[1], account: 'sun' }] })).not.toHaveProperty('account');
  });

  it('does not borrow an account from another shared organisation', () => {
    const other = { ...ORGS[ORG_PARTNER], spaceId: team.spaceId };
    expect(person({}, {
      orgs: [{ ...team, spaceId: 'other-space' }, other],
      details: { [ORG_TEAM]: { ...detail, people: roster('me') }, [ORG_PARTNER]: detail },
    })).not.toHaveProperty('account');
  });
});
