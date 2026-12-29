import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { agentDirectoryOf, type AgentsApi } from '../../../../src/features/agents';
import { createChatSendApi } from '../../../../src/features/chat-channels';
import { authenticatedTestActions } from '../../../support/demo-baseline';
import { agentTarget, harnessShell, orgList, renderOrgShell } from '../../../support/org/shell-harness';
import {
  agentRow, backend, group, lastPanel, openContacts, RESEARCH, selfMember, shellRecord, WRITER,
} from './contacts-harness';

const CONTACTS = [
  { owner: 'sun', uidRef: 'u.ou_aaaaaaaaaaaaaaaa', agent: RESEARCH },
  { owner: 'zhou', uidRef: 'u.ou_bbbbbbbbbbbbbbbb', agent: `a.${'s'.repeat(26)}` },
];

function namesakeDirectory() {
  return backend({
    'identity.users.list': () => ({
      users: CONTACTS.map(({ owner }) => ({
        owner, userKey: `uk-${owner}`, displayName: 'Kai', nickname: null, realName: null,
        kind: 'member', createdAtMs: 1, updatedAtMs: 1,
      })),
    }),
    'orgfs.members': (_, params) => ({
      members: [selfMember(params.spaceId), ...CONTACTS.map(({ owner, uidRef }) => ({
        space_id: params.spaceId, user: `user:${owner}`, uidRef, mode: 'ro', added_by: 'user:me', added_at: '2',
      }))],
    }),
    targets: () => ({
      targets: CONTACTS.map(({ owner, agent }, i) => {
        const uri = `agent:${owner}:node-${i}:${agent}`;
        return { ...agentTarget(agent, ['group-acme']), displayName: 'Code', actor: uri, targetUri: uri };
      }),
      orgDirectoryStatus: { 'group-acme': 'ok' },
    }),
  });
}

describe('contacts routing', () => {
  it.each([
    'ready', 'paired account', 'expired', 'wrong account', 'unconfirmed device', 'conflicting actor', 'wrong uid', 'read only',
  ])('uses the signed-in session when the real contacts route is %s', async state => {
    const member = selfMember('space-group-acme');
    const owner = state === 'wrong account' ? 'other' : member.uidRef;
    const self = { owner: `user:${member.uidRef}`, deviceId: 'dev-a' };
    const actor = state === 'paired account' ? owner : state === 'conflicting actor' ? 'user:other' : `user:${owner}`;
    const unexpected = async () => { throw new Error('Unexpected send'); };
    const port = backend({
      'org.network': (_, { org }) => ({
        orgs: [org], self, unavailableOrgs: [], dataProblems: [],
        paneStatus: { directory: { available: true }, mappedPeers: { available: false }, sidecar: { available: false } },
        directory: { [String(org)]: [{ ...self, presence: 'online', updatedAt: '1' }] },
      }),
      'orgfs.members': (_, { spaceId }) => ({ members: [
        { ...member, user: self.owner, uidRef: state === 'wrong uid' ? CONTACTS[1].uidRef : member.uidRef },
        { space_id: spaceId, user: 'user:bob', uidRef: CONTACTS[0].uidRef, mode: 'ro', added_by: 'user:me', added_at: '2' },
      ] }),
    });
    await renderOrgShell(port, {
      extraModules: [{ id: 'conversations', pages: { chat: () => null } }],
      capabilities: {
        account: { ...authenticatedTestActions(), getAccountState: async () => ({
          account: { status: 'authenticated', owner, loginExpired: state === 'expired' },
          device: state === 'unconfirmed device' ? { status: 'unknown', message: '待核对' } : { status: 'ready' },
        }) },
        agents: { list: async () => [agentRow(WRITER, 'Writer', 'online')] } as AgentsApi,
        chatSession: { actor, generation: 'one' },
        chatSend: state === 'read only' ? undefined : createChatSendApi({ send: unexpected, keyLookup: unexpected }),
        chatTargets: async () => [{ ...agentTarget(RESEARCH, ['group-acme']), displayName: 'Research' }],
      },
    });
    act(() => harnessShell().navigate({ page: 'contacts' }));
    await screen.findByText('bob');
    await screen.findByText('Research');
    for (const name of ['bob', 'Research']) {
      const send = { name: `给 ${name} 发消息` };
      if (state === 'ready' || state === 'paired account') expect(await screen.findByRole('button', send)).toBeEnabled();
      else expect(screen.queryByRole('button', send)).toBeNull();
    }
  });

  it('keeps personal Agent chat available without an organisation', async () => {
    const port = backend({ 'org.list': () => orgList([]), targets: () => ({ targets: [agentTarget(WRITER)] }) });
    const rows = within(group(await openContacts(port), 'agents'));
    fireEvent.click(await rows.findByRole('button', { name: '给 Writer 发消息' }));
    await waitFor(() => expect(shellRecord.routes).toEqual([{ page: 'chat', targetUri: agentTarget(WRITER).targetUri }]));
  });

  describe.each(['Bob Chen', 'Research'])('confirming access before messaging %s', name => {
    const bob = (space_id: unknown) => ({
      space_id, user: 'user:bob', uidRef: CONTACTS[0].uidRef, mode: 'ro', added_by: 'user:me', added_at: '2',
    });
    const send = () => screen.findByRole('button', { name: `给 ${name} 发消息` });

    it.each([
      'missing self', 'duplicate self', 'unverified self', 'changed self', 'legacy-active', 'pending',
      'waiting-for-sync', 'unknown', 'missing space', 'replaced space', 'explicit exit', 'shared space',
      'missing device', 'changed device', 'unavailable directory', 'duplicate device',
    ])('does not navigate when the refresh finds %s', async reason => {
      let changed = false;
      const port = backend({
        'org.list': () => {
          const list = orgList([{ org: 'group-acme', role: 'owner', current: true }]);
          if (!changed) return list;
          const org = list.orgs[0];
          if (reason === 'explicit exit') return { ...list, leftOrgs: [org.org] };
          if (reason === 'shared space') return { ...list, orgs: [org, { ...org, org: 'group-other', current: false }] };
          const authority = {
            authorities: ['dev-a'], eligibleDevices: [], localRole: 'owner',
            leaseRemainingSeconds: null, policy: 'owner-grant', syncState: reason,
          };
          return { ...list, orgs: [{
            ...org,
            ...(reason === 'legacy-active' ? { state: reason } : {}),
            ...(['pending', 'waiting-for-sync', 'unknown'].includes(reason) ? { authority } : {}),
            ...(reason === 'missing space' ? { spaceId: null } : {}),
            ...(reason === 'replaced space' ? { spaceId: 'replacement' } : {}),
          }] };
        },
        'orgfs.spaces': () => ({ spaces: ['space-group-acme', 'replacement'].map(space_id => ({
          space_id, owner: 'user:me', name: 'acme', created_at: '1',
        })) }),
        'org.network': (_, { org }) => {
          const self = { owner: 'user:me', deviceId: changed && reason === 'changed device' ? 'dev-c' : 'dev-a' };
          const current = { ...self, presence: 'online', updatedAt: '1' };
          const devices = changed && reason === 'missing device' ? [] : [current];
          if (changed && reason === 'duplicate device') devices.push(current);
          return { orgs: [org], self, unavailableOrgs: [], dataProblems: [],
            paneStatus: { directory: { available: !changed || reason !== 'unavailable directory' },
              mappedPeers: { available: false }, sidecar: { available: false } },
            directory: { [String(org)]: devices } };
        },
        'orgfs.members': (_, { spaceId }) => {
          const me = selfMember(spaceId);
          const other = bob(spaceId);
          if (changed) {
            if (reason === 'missing self') return { members: [other] };
            if (reason === 'duplicate self') return { members: [me, me, other] };
            if (reason === 'unverified self') return { members: [{ ...me, uidRef: undefined }, other] };
            if (reason === 'changed self') return { members: [{ ...me, uidRef: CONTACTS[1].uidRef }, other] };
          }
          return { members: [me, other] };
        },
      });
      await openContacts(port);
      const button = await send();
      changed = true;
      await act(async () => { fireEvent.click(button); });
      expect(shellRecord.routes).toEqual([]);
      if (['missing self', 'explicit exit', 'shared space'].includes(reason)) {
        expect(screen.queryByRole('button', { name: `给 ${name} 发消息` })).toBeNull();
      }
    });

    it('rejects an org list refresh superseded by an unfinished detail read', async () => {
      const gates: (() => void)[] = [];
      let competing = false;
      const port = backend({ 'orgfs.members': async (_, { spaceId }) => {
        if (competing) await new Promise<void>(resolve => gates.push(resolve));
        return { members: [selfMember(spaceId), bob(spaceId)] };
      } });
      await openContacts(port);
      const button = await send();
      competing = true;
      await act(async () => { fireEvent.click(button); });
      expect(gates).toHaveLength(1);
      await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重读组织详情' })); });
      expect(gates).toHaveLength(2);
      await act(async () => gates[0]());
      expect(shellRecord.routes).toEqual([]);
      await act(async () => gates[1]());
      expect(shellRecord.routes).toEqual([]);
    });
  });

  it('distinguishes members with the same name before opening a profile or choosing a chat target', async () => {
    const page = await openContacts(namesakeDirectory());
    const members = within(group(page, 'members'));
    expect(await members.findAllByText('Kai')).toHaveLength(2);
    for (const [index, { owner, uidRef }] of CONTACTS.entries()) {
      const rows = members.getAllByRole('listitem').filter(row => row.textContent?.includes(owner));
      expect(rows).toHaveLength(1);
      const contact = within(rows[0]);
      fireEvent.click(contact.getByText('Kai'));
      expect(lastPanel()).toEqual({ kind: 'person', userId: owner });
      expect(shellRecord.routes).toHaveLength(index);
      fireEvent.click(contact.getByRole('button', { name: /发消息/ }));
      await waitFor(() => expect(shellRecord.routes).toHaveLength(index + 1));
      expect(shellRecord.routes.at(-1)).toEqual({ page: 'chat', targetUri: `user:${uidRef}`, orgId: 'group-acme' });
    }
  });

  it('filters the viewed directory by kind, shared display name and account and clears only the query', async () => {
    const page = await openContacts(namesakeDirectory());
    const view = within(page);
    const members = () => within(group(page, 'members'));
    const agents = () => within(group(page, 'agents'));
    expect(await members().findAllByText('Kai')).toHaveLength(2);
    expect(await agents().findAllByText('Code')).toHaveLength(2);
    const search = view.queryByRole('searchbox') ?? view.getByPlaceholderText(/搜索/);
    const query = (value: string) => fireEvent.change(search, { target: { value } });
    fireEvent.click(view.getByText('只看 Agent'));
    expect(view.getByRole('button', { name: '只看 Agent' })).toHaveAttribute('aria-pressed', 'true');
    query('SUN');
    expect(agents().getAllByRole('listitem')).toHaveLength(1);
    expect(agents().getByRole('listitem')).toHaveTextContent('sun');
    query('Code');
    expect(agents().getAllByRole('listitem')).toHaveLength(2);
    expect(page.querySelector('[data-contacts-group="members"] li')).toBeNull();
    query('');
    fireEvent.click(view.getByText('只看成员'));
    query('Kai');
    expect(members().getAllByText('Kai')).toHaveLength(2);
    query('@sun');
    expect(members().getAllByRole('listitem')).toHaveLength(1);
    fireEvent.click(members().getByText('Kai'));
    expect(lastPanel()).toEqual({ kind: 'person', userId: 'sun' });
    expect(search).toHaveValue('@sun');
    query('no-such-member');
    expect(page.querySelector('[data-contacts-group="members"] li')).toBeNull();
    expect(view.getByText(/没有匹配|无结果|未找到/)).toBeVisible();
    query('');
    expect(members().getAllByText('Kai')).toHaveLength(2);
    expect(page.querySelector('[data-contacts-group="agents"] li')).toBeNull();
    fireEvent.click(view.getByText('全部'));
    expect(agents().getAllByText('Code')).toHaveLength(2);
    expect(shellRecord.routes).toEqual([]);
  });

  it('disambiguates same-name remote Agents by provider and shows the selected organisation on their read-only cards', async () => {
    const page = await openContacts(namesakeDirectory());
    const agents = within(group(page, 'agents'));
    expect(await agents.findAllByText('Code')).toHaveLength(2);
    for (const { owner } of CONTACTS) {
      const rows = agents.getAllByRole('listitem').filter(row => row.textContent?.includes(owner));
      expect(rows).toHaveLength(1);
      fireEvent.click(within(rows[0]).getByText('Code'));
      const card = screen.getByRole('dialog', { name: 'Code' });
      expect(card).toHaveTextContent(owner);
      expect(card).toHaveTextContent('acme');
      expect(card).toHaveTextContent('职责未确认');
      expect(card).toHaveTextContent('可发消息');
      expect(within(card).queryByRole('button', { name: /编辑|移出|授权/ })).toBeNull();
      fireEvent.click(within(card).getByRole('button', { name: '关闭对话框' }));
    }
    expect(shellRecord.panels).toEqual([]);
    expect(shellRecord.routes).toEqual([]);
  });

  it.each(['different organisation', 'conflicting provider'])('rejects an Agent after a target recheck finds a %s', async reason => {
    const uri = `agent:bob:dev-b:${RESEARCH}`;
    const alias = `agent:zhou:dev-c:${RESEARCH}`;
    const remote = { ...agentTarget(RESEARCH, ['group-acme', 'group-beta']), displayName: 'Research', actor: uri, targetUri: uri };
    let targets = [remote];
    const port = backend({
      'org.list': () => orgList([{ org: 'group-acme', current: true }, { org: 'group-beta' }]),
      targets: () => ({
        targets,
        orgDirectoryStatus: { 'group-acme': 'ok', 'group-beta': 'ok' },
      }),
    });
    const page = await openContacts(port);
    const agents = within(group(page, 'agents'));
    const send = await agents.findByRole('button', { name: '给 Research 发消息' });
    targets = reason === 'different organisation'
      ? [{ ...remote, orgs: ['group-beta'] }]
      : [{ ...remote, actor: alias, targetUri: alias }, remote];
    const reads = port.calls.filter(call => call.method === 'targets').length;
    await act(async () => { fireEvent.click(send); });
    expect(port.calls.filter(call => call.method === 'targets').length).toBeGreaterThan(reads);
    expect(shellRecord.routes).toEqual([]);
    expect(agents.queryByRole('button', { name: '给 Research 发消息' })?.matches(':enabled')).not.toBe(true);
  });

  it.each(['offline', 'undeliverable', 'different actor'])('rejects a shared Agent whose latest read reports %s', async reason => {
    let checking = false;
    let reads = 0;
    const current = { ...agentTarget(RESEARCH, ['group-acme']), displayName: 'Research' };
    const denied = reason === 'offline' ? { status: 'offline' } : reason === 'undeliverable'
      ? { deliverable: false } : { actor: `agent:other:node-b:${RESEARCH}` };
    const port = backend({ targets: () => ({
      targets: [checking && ++reads > 1 ? { ...current, ...denied } : current],
      orgDirectoryStatus: { 'group-acme': 'ok' },
    }) });
    const agents = within(group(await openContacts(port), 'agents'));
    const send = await agents.findByRole('button', { name: '给 Research 发消息' });
    checking = true;
    await act(async () => { fireEvent.click(send); });
    expect(reads).toBeGreaterThan(1);
    expect(shellRecord.routes).toEqual([]);
    expect(agents.queryByRole('button', { name: '给 Research 发消息' })).toBeNull();
  });

  it('omits other organisations from the Agent list and search results', async () => {
    const port = backend({
      'org.list': () => orgList([{ org: 'group-acme', current: true }, { org: 'group-beta' }]),
      targets: () => ({
        targets: [
          { ...agentTarget(RESEARCH, ['group-beta']), displayName: 'Beta only' },
          { ...agentTarget(CONTACTS[1].agent, ['group-acme']), displayName: 'Acme only' },
        ],
        orgDirectoryStatus: { 'group-acme': 'ok', 'group-beta': 'ok' },
      }),
    });
    const page = await openContacts(port);
    const agents = within(group(page, 'agents'));
    expect(await agents.findByText('Acme only')).toBeVisible();
    expect(agents.queryByText('Beta only')).toBeNull();
    fireEvent.change(within(page).getByRole('searchbox'), { target: { value: 'beta' } });
    expect(agents.queryAllByRole('listitem')).toHaveLength(0);
  });

  it.each([
    'changed uid', 'duplicate uid', 'lost membership', 'MEMBER_REVOKED', 'MEMBERSHIP_LEASE_EXPIRED',
  ])('revalidates a member in the same organisation before navigating (%s)', async reason => {
    let changed = false;
    const denied = reason.startsWith('MEMBER');
    const port = backend({
      'org.list': () => orgList(changed && reason === 'lost membership' ? [] : [{ org: 'group-acme', current: true }]),
      'orgfs.members': (_, params) => {
        const uidRef = CONTACTS[changed && reason === 'changed uid' ? 1 : 0].uidRef;
        const bob = { space_id: params.spaceId, user: 'user:bob', uidRef, mode: 'ro', added_by: 'user:me', added_at: '2' };
        const me = selfMember(params.spaceId);
        if (changed && denied) return { members: [me, bob], identityError: reason };
        return { members: changed && reason === 'duplicate uid' ? [me, bob, { ...bob, user: 'user:sun' }] : [me, bob] };
      },
    });
    const page = await openContacts(port);
    const members = within(group(page, 'members'));
    const send = await members.findByRole('button', { name: '给 Bob Chen 发消息' });
    if (denied) fireEvent.click(members.getByText('Bob Chen'));
    const reads = port.calls.filter(call => call.method === 'org.list').length;
    changed = true;
    await act(async () => { fireEvent.click(send); });
    expect(port.calls.filter(call => call.method === 'org.list').length).toBeGreaterThan(reads);
    expect(shellRecord.routes).toEqual([]);
    if (reason !== 'changed uid') expect(members.queryByRole('button', { name: '给 Bob Chen 发消息' })).toBeNull();
    if (denied) {
      expect(members.queryByText('Bob Chen')).toBeNull();
      expect(lastPanel()).toBeNull();
      expect(within(group(page, 'agents')).queryByText('Research')).toBeNull();
      expect(members.getByRole('button', { name: '重新读取成员身份' })).toBeEnabled();
    }
  });

  it('shows the local provider card from the row without opening a chat', async () => {
    const agent = { ...agentRow(WRITER, 'Code', 'online'), actor: 'Code' };
    const agents = { list: async () => [agent] } as AgentsApi;
    const rows = within(group(await openContacts(backend(), { agents }), 'agents'));
    const name = await rows.findByText('Code');
    expect(name.closest('li')).toHaveTextContent(/所属账号\s*·\s*@?me/);
    fireEvent.click(name);
    expect(shellRecord.routes).toEqual([]);
    expect(lastPanel()).toEqual({ kind: 'agent', agentId: WRITER });
  });

  it.each(['online', 'offline', 'shared offline'])('allows local delivery to the stable address when %s', async state => {
    const offline = state !== 'online';
    const target = { ...agentTarget(WRITER, state === 'shared offline' ? ['group-acme'] : undefined),
      status: offline ? 'offline' : 'online' };
    const agent = { ...agentRow(WRITER, 'Code', 'online'), actor: 'Code',
      ...(offline ? { runState: { runtime: 'offline' as const, noProcess: true as const } } : {}) };
    let reads = 0;
    const agents = { list: async () => { reads++; return [agent]; } } as AgentsApi;
    const port = backend({ targets: () => ({ targets: [target], orgDirectoryStatus: { 'group-acme': 'ok' } }) });
    const rows = within(group(await openContacts(port, { agents }), 'agents'));
    fireEvent.click(await rows.findByRole('button', { name: '给 Code 发消息' }));
    await waitFor(() => expect(shellRecord.routes).toEqual([{ page: 'chat', targetUri: agent.uri }]));
    expect(reads).toBeGreaterThan(1);
  });

  it.each(['owner', 'host', 'actor'])('rejects local delivery when the fresh %s no longer matches', async field => {
    const agent = agentRow(WRITER, 'Writer', 'online');
    let changed = false;
    const conflict = field === 'actor' ? agentTarget(RESEARCH).targetUri : 'other';
    const agents = { list: async () => [changed ? { ...agent, [field]: conflict } : agent] } as AgentsApi;
    const rows = within(group(await openContacts(backend(), { agents }), 'agents'));
    const send = await rows.findByRole('button', { name: '给 Writer 发消息' });
    changed = true;
    await act(async () => { fireEvent.click(send); });
    expect(shellRecord.routes).toEqual([]);
    expect(rows.queryByRole('button', { name: '给 Writer 发消息' })).toBeNull();
  });

  it.each(['other owner', 'wrong uri', 'not deliverable'])('blocks local delivery with %s', async reason => {
    const owner = reason === 'other owner' ? 'other' : 'me';
    const uri = `agent:${owner}:node-a:${WRITER}`;
    const agent = { ...agentRow(WRITER, 'Writer', 'online'), actor: uri, owner,
      uri: reason === 'wrong uri' ? agentTarget(RESEARCH).targetUri : uri };
    const target = { ...agentTarget(WRITER), targetUri: uri, actor: uri, deliverable: reason !== 'not deliverable' };
    const agents = { list: async () => [agent] } as AgentsApi;
    const page = await openContacts(backend({ targets: () => ({ targets: [target] }) }), { agents });
    const rows = within(group(page, 'agents'));
    expect(await rows.findByRole('button', { name: '给 Writer 发消息 · 没有可发消息的地址' })).toBeDisabled();
    expect(shellRecord.routes).toEqual([]);
  });

  it.each(['wrong owner', 'wrong host', 'wrong key', 'opaque', 'duplicate'])('hides a local provider with %s data from the row and search', async reason => {
    const writer = { ...agentRow(WRITER, 'Writer', 'online'), actor: 'writer' };
    const opaque = CONTACTS[0].uidRef;
    const agent = reason === 'wrong owner' ? { ...writer, owner: 'other' }
      : reason === 'wrong host' ? { ...writer, host: 'other' }
      : reason === 'wrong key' ? { ...writer, uri: agentTarget(RESEARCH).targetUri }
      : reason === 'opaque' ? { ...writer, owner: opaque, uri: `agent:${opaque}:node-a:${WRITER}` } : writer;
    const agents = { list: async () => reason === 'duplicate' ? [writer, { ...writer, actor: 'other' }] : [agent] } as AgentsApi;
    const port = backend({ targets: () => ({ targets: [agentTarget(WRITER, ['group-acme'])] }) });
    const page = await openContacts(port, { agents });
    const rows = within(group(page, 'agents'));
    await within(group(page, 'members')).findByText('Bob Chen');
    expect(rows.queryByText(/所属账号 · @?(me|other|u\.)/)).toBeNull();
    expect(group(page, 'agents')).not.toHaveTextContent(/@(me|other|u\.)/);
    expect(rows.queryByRole('button', { name: '给 Writer 发消息' })).toBeNull();
    fireEvent.change(within(page).getByRole('searchbox'), { target: { value: '@' + agent.owner } });
    expect(rows.queryByText('Writer')).toBeNull();
  });

  it.each(['deleted', 'deleting', 'stopped', 'reassigned'])('rejects late delivery to a shared local Agent that was %s', async reason => {
    let checking = false;
    let reads = 0;
    let release: (() => void) | undefined;
    let current = [agentRow(WRITER, 'Writer', 'online')];
    const agents = { list: async () => current } as AgentsApi;
    const port = backend({ targets: async () => {
      if (checking && ++reads === 3) await new Promise<void>(resolve => { release = resolve; });
      return { targets: [agentTarget(WRITER, ['group-acme'])], orgDirectoryStatus: { 'group-acme': 'ok' } };
    } });
    const rows = within(group(await openContacts(port, { agents }), 'agents'));
    const send = await rows.findByRole('button', { name: '给 Writer 发消息' });
    checking = true;
    await act(async () => { fireEvent.click(send); });
    expect(release).toBeDefined();
    current = reason === 'deleted' ? [] : reason === 'deleting' ? [{ ...current[0], deleting: true }]
      : reason === 'stopped' ? [agentRow(WRITER, 'Writer', 'offline')] : [{ ...current[0], owner: 'other' }];
    await act(async () => { await agentDirectoryOf(agents)!.refresh(); });
    await act(async () => { release!(); });
    expect(shellRecord.routes).toEqual([]);
  });

  it('does not offer a disabled local Agent even when its address is still listed', async () => {
    const agents = { list: async () => [agentRow(WRITER, 'Writer', 'offline')] } as AgentsApi;
    const rows = within(group(await openContacts(backend(), { agents }), 'agents'));
    await rows.findByText('Research');
    expect(rows.queryByRole('button', { name: '给 Writer 发消息' })).toBeNull();
  });

  it('rechecks a local Agent that stopped after its address was listed', async () => {
    let online = true;
    const agents = { list: async () => [agentRow(WRITER, 'Writer', online ? 'online' : 'offline')] } as AgentsApi;
    const rows = within(group(await openContacts(backend(), { agents }), 'agents'));
    const send = await rows.findByRole('button', { name: '给 Writer 发消息' });
    online = false;
    await act(async () => { fireEvent.click(send); });
    expect(shellRecord.routes).toEqual([]);
    expect(rows.queryByRole('button', { name: '给 Writer 发消息' })).toBeNull();
  });

  it('rejects an Agent still advertised after access to the organisation is revoked', async () => {
    let joined = true;
    const page = await openContacts(backend({
      'org.list': () => orgList(joined ? [{ org: 'group-acme', current: true }] : []),
    }));
    const rows = within(group(page, 'agents'));
    const send = await rows.findByRole('button', { name: '给 Research 发消息' });
    joined = false;
    await act(async () => { fireEvent.click(send); });
    expect(shellRecord.routes).toEqual([]);
    expect(rows.queryByRole('button', { name: '给 Research 发消息' })).toBeNull();
  });
});
