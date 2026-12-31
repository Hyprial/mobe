import { fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it } from 'vitest';
import { OrgDomainProvider, createUnwiredGateway, type OrgDomainSource } from '../../../src/features/org';
import { renderWithNotifications } from '../../support/notify-harness';
import { newOrgDetail } from '../../support/org-fixture-data';
import { GroupNewHarness, GroupPanelHarness, STATIC_PEOPLE } from './group-harness';
import { ALICE, ZHOU, makeGroupDetail, makeMember, makeNewCapabilities, makeOrgSource } from './group-picker-fixtures';

afterEach(() => { window.history.replaceState(null, ''); });

function directory(includeMember: boolean, authority: boolean): OrgDomainSource {
  const id = 'acme';
  const base = makeOrgSource([{ id, name: 'Acme' }]).initial;
  const common = { source: 'orgfs' as const, sync: 'synced' as const, machineIds: [], agentIds: [] };
  return {
    initial: { ...base, currentOrgId: id, orgs: base.orgs!.map(org => ({ ...org, authorityDevice: authority })) },
    createGateway: store => ({
      ...createUnwiredGateway(),
      async loadOrgDetail() {
        const owner = { ...common, id: ALICE, account: 'alice', displayName: 'alice', isMe: true,
          role: 'owner' as const, chatTargetId: 'user:u.ou_aaaaaaaaaaaaaaaa' };
        const member = { ...common, id: ZHOU, account: 'zhou', displayName: 'zhou', isMe: false,
          role: 'member' as const, chatTargetId: 'user:u.ou_bbbbbbbbbbbbbbbb' };
        store.update(state => ({ ...state, details: {
          [id]: { ...newOrgDetail(), people: includeMember ? [owner, member] : [owner] },
        } }));
        return { kind: 'ok', value: undefined };
      },
    }),
  };
}

async function openPicker(page: string, name: 'displayName' | 'nickname' | 'realName', includeMember = true, authority = true) {
  const source = directory(includeMember, authority);
  const caps = makeNewCapabilities();
  const capabilities = { ...caps, groupAdmin: { ...caps.groupAdmin!, getGroup: async () => makeGroupDetail({
    members: [makeMember(ALICE, 'user', 'Alice', { manager: true })],
  }) } };
  const people = async () => {
    const [, row] = await STATIC_PEOPLE();
    return [
      { ...row, displayName: null, [name]: '周末小帮手' },
      { ...row, userKey: 'outside', owner: 'zhou2', displayName: '组织外成员' },
      { ...row, userKey: 'guest', kind: 'guest' as const, displayName: '访客姓名' },
    ];
  };
  renderWithNotifications(<OrgDomainProvider source={source}>
    {page === 'create' ? <GroupNewHarness capabilities={capabilities} people={people} currentOrgId="acme" />
      : <GroupPanelHarness capabilities={capabilities} ports={{ people }} />}
  </OrgDomainProvider>);
  if (page === 'manage') {
    fireEvent.click(await screen.findByRole('button', { name: '管理成员' }));
    fireEvent.click(screen.getByRole('button', { name: '＋ 添加成员' }));
  }
  const role = page === 'create' ? 'switch' : 'checkbox';
  const agent = page === 'create' ? '周末小帮手 · Agent' : '周末小帮手';
  await screen.findByRole(role, { name: agent });
  return {
    agent: () => screen.queryByRole(role, { name: agent }),
    person: () => screen.queryByRole(role, { name: '周末小帮手 @zhou' }),
    search: (value: string) => fireEvent.change(screen.getByRole('searchbox'), { target: { value } }),
  };
}

for (const page of ['create', 'manage']) {
  it.each(['displayName', 'nickname', 'realName'] as const)(page + ' finds an enrolled member by %s and account beside a namesake Agent', async name => {
    const picker = await openPicker(page, name);
    picker.search('周末小帮手');
    await waitFor(() => expect(picker.person()).toBeEnabled());
    fireEvent.click(picker.person()!);
    expect(picker.agent()).not.toBeChecked();
    for (const query of ['zhou', '@zhou']) {
      picker.search(query);
      expect(picker.person()).toBeChecked();
      expect(picker.agent()).toBeNull();
    }
    picker.search('组织外成员');
    expect(screen.queryByText('组织外成员')).toBeNull();
  });

  it(page + ' never supplies organization membership from the local directory', async () => {
    const picker = await openPicker(page, 'realName', false);
    picker.search('@zhou');
    expect(picker.person()).toBeNull();
    expect(screen.getByText('没有匹配的成员')).toBeVisible();
  });

  it(page + ' keeps the resolved person disabled on a non-managing device', async () => {
    const picker = await openPicker(page, 'realName', true, false);
    await waitFor(() => expect(picker.person()).toBeDisabled());
  });
}
