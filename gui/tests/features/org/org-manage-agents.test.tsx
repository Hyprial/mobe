import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { createOrgLiveSourceForPort } from '../../support/org-backend';
import {
  agentTarget, harnessRoute, harnessShell, notServed, orgList, orgPortDouble, refreshOrgList, renderOrgShell,
  type OrgHandler, type OrgPortDouble,
} from '../../support/org/shell-harness';

const owner = 'user:test@example.invalid';
const machine = 'd.' + '1'.repeat(32);
const spaceId = '10000000-0000-4000-8000-000000000001';
const org = 'group-' + spaceId;
const selectionRevision = '10000000-0000-4000-8000-000000000002';
const nextRevision = '10000000-0000-4000-8000-000000000003';
const target = { org, spaceId, role: 'owner', name: '研发', current: true } as const;
const agentId = 'a.' + 'a'.repeat(26);
const name = 'agent:test@example.invalid:' + machine + ':' + agentId;
const assistant = { actor: 'writing', displayName: '写作助手', uri: name, machine, owner, agentId, status: 'stopped' };
const listing = (listed: boolean) => ({ org: target.name, spaceId, listed });
const added = { agentId, ...listing(true), changed: true };

function setup(overrides: Record<string, OrgHandler> = {}) {
  let listed = false;
  return orgPortDouble((method, params) => {
    if (overrides[method]) return overrides[method](method, params);
    switch (method) {
      case 'org.list': return { ...orgList([target]), selectionRevision };
      case 'org.network': return {
        orgs: [org], unavailableOrgs: [], dataProblems: [], directory: { [org]: [] },
        self: { deviceId: machine, owner },
      };
      case 'targets': return { targets: [] };
      case 'hosts': return { hosts: [] };
      case 'orgfs.spaces': return { spaces: [] };
      case 'agent.list': return { ok: true, agents: [assistant], agentsWithoutRoutine: [] };
      case 'agent.org.list': return { agentId, orgs: [listing(listed)] };
      case 'agent.org.add':
        listed = true;
        return added;
      default: return notServed(method);
    }
  });
}

const writes = (port: OrgPortDouble) => port.calls.filter(({ method }) => [
  'agent.org.add', 'agent.org.remove', 'agent.create', 'service.grant', 'service.revoke', 'conversations.members.add',
].includes(method));

async function manage(port: OrgPortDouble) {
  await renderOrgShell(port);
  act(() => harnessShell().navigate({ page: 'org-manage', orgId: org }));
  await screen.findByRole('tab', { name: '基础信息' });
}

async function open(port: OrgPortDouble) {
  await manage(port);
  fireEvent.click(screen.getByRole('tab', { name: 'Agent' }));
  fireEvent.click(await screen.findByRole('button', { name: '添加 Agent' }));
  return within(await screen.findByRole('dialog'));
}

async function select(port: OrgPortDouble) {
  const picker = await open(port);
  fireEvent.click(await picker.findByText(assistant.displayName));
  return picker.getByRole('button', { name: '确认添加' });
}

it('returns focus to the original button on Escape without adding the selected Agent', async () => {
  const port = setup();
  const picker = await open(port);
  const radio = picker.getByRole('radio');
  fireEvent.click(radio);
  radio.focus();
  fireEvent.keyDown(radio, { key: 'Escape' });
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByRole('button', { name: '添加 Agent' })).toHaveFocus();
  expect(writes(port)).toEqual([]);
});

it('only lists local owned unlisted agents and cancellation never writes', async () => {
  const rows = [assistant, { ...assistant, owner: 'user:another' }, { ...assistant, machine: 'other' },
    { ...assistant, status: 'deleting' }];
  const port = setup({ 'agent.list': () => ({ ok: true, agents: rows, agentsWithoutRoutine: [] }) });
  const picker = await open(port);
  expect(await picker.findByText(assistant.displayName)).toBeVisible();
  expect(picker.getByText(/研发/)).toBeInTheDocument();
  expect(picker.getByText(/test@example.invalid/)).toBeInTheDocument();
  expect(picker.getByText(new RegExp(agentId))).toBeInTheDocument();
  expect(port.calls.filter(call => call.method === 'agent.org.list').map(call => call.params)).toEqual([{ name }]);
  fireEvent.click(picker.getByText(assistant.displayName));
  fireEvent.click(picker.getByRole('button', { name: '取消' }));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByRole('button', { name: '添加 Agent' })).toHaveFocus();
  expect(writes(port)).toEqual([]);
});

it('rechecks the target, sends a single conditional add, then reads back the original entry', async () => {
  const port = setup();
  const submit = await select(port);
  fireEvent.click(submit);
  fireEvent.click(submit);
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(writes(port)).toEqual([{ method: 'agent.org.add', params: {
    name, org: spaceId, management: { orgId: org, agentId, selectionRevision },
  } }]);
  expect(screen.getByRole('button', { name: '添加 Agent' })).toHaveFocus();
  const cut = port.calls.findIndex(call => call.method === 'agent.org.add');
  expect(port.calls.slice(0, cut).filter(call => call.method === 'agent.org.list')).toHaveLength(2);
  expect(port.calls.slice(0, cut).filter(call => call.method === 'org.list'
    && call.params.includeSelectionRevision === true)).toHaveLength(2);
  expect(port.calls.slice(cut + 1)).toContainEqual({ method: 'agent.org.list', params: { name } });
});

it.each(['away', 'away and back', 'missing revision'])('invalidates the original confirmation on %s', async change => {
  let changed = false;
  const port = setup({
    'org.list': () => ({
      ...orgList([{ ...target, current: !changed || change !== 'away' }]),
      selectionRevision: !changed ? selectionRevision : change === 'missing revision' ? undefined : nextRevision,
    }),
  });
  const submit = await select(port);
  changed = true;
  fireEvent.click(submit);
  await waitFor(() => expect(screen.queryByRole('button', { name: '确认添加' })).toBeNull());
  expect(writes(port)).toEqual([]);
  expect(await screen.findByText(/重新核对/)).toBeInTheDocument();
});

it('does not read candidates without a selection revision', async () => {
  const port = setup({ 'org.list': () => orgList([target]) });
  const api = createOrgLiveSourceForPort(port).managedAgents!;
  await expect(api.candidates({ id: org, spaceId, owner }, new AbortController().signal)).rejects.toThrow();
  expect(port.calls.map(call => call.method)).toEqual(['org.list']);
  expect(writes(port)).toEqual([]);
});

it('carries the original revision through a switch during the final candidate read', async () => {
  let checked = false;
  let revision = selectionRevision;
  const port = setup({
    'org.list': () => ({ ...orgList([{ ...target, current: false }]), selectionRevision: revision }),
    'agent.org.list': () => {
      if (checked) revision = nextRevision;
      return { agentId, orgs: [listing(false)] };
    },
    'agent.org.add': () => { throw new Error('confirmation expired'); },
  });
  const submit = await select(port);
  checked = true;
  fireEvent.click(submit);
  expect(await screen.findByText(/未收到确认/)).toBeInTheDocument();
  expect(revision).toBe(nextRevision);
  expect(writes(port)).toEqual([{ method: 'agent.org.add', params: {
    name, org: spaceId, management: { orgId: org, agentId, selectionRevision },
  } }]);
});

it('does not offer an owner operation to a member', async () => {
  const port = setup({ 'org.list': () => orgList([{ ...target, role: 'member' }]) });
  await manage(port);
  expect(screen.queryByRole('tab', { name: 'Agent' })).toBeNull();
  expect(writes(port)).toEqual([]);
});

it('cancels the open dialog upon loss of ownership', async () => {
  let owns = true;
  const port = setup({ 'org.list': () => ({ ...orgList([{ ...target, role: owns ? 'owner' : 'member' }]), selectionRevision }) });
  await select(port);
  owns = false;
  await act(async () => { await refreshOrgList(); });
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.queryByRole('tab', { name: 'Agent' })).toBeNull();
  expect(writes(port)).toEqual([]);
});

it('distinguishes an empty list from a failed lookup', async () => {
  let failed = true;
  const port = setup({ 'agent.org.list': () => {
    if (failed) throw new Error('unavailable');
    return { agentId, orgs: [listing(true)] };
  } });
  const picker = await open(port);
  expect(await picker.findByText(/未能读取/)).toBeInTheDocument();
  expect(picker.queryByText(/暂无可添加/)).toBeNull();
  failed = false;
  fireEvent.click(picker.getByRole('button', { name: '重新读取' }));
  expect(await picker.findByText(/暂无可添加/)).toBeInTheDocument();
  expect(writes(port)).toEqual([]);
});

it('does not repeat an add when another window listed the original Agent first', async () => {
  let listed = false;
  const port = setup({ 'agent.org.list': () => ({ agentId, orgs: [listing(listed)] }) });
  const submit = await select(port);
  listed = true;
  fireEvent.click(submit);
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(writes(port)).toEqual([]);
});

it.each(['owner', 'space', 'device', 'identity', 'ambiguous', 'deleting'])('stops a stale confirmation after a change to %s', async kind => {
  let changed = false;
  const port = setup({
    'org.list': () => ({ selectionRevision, ...orgList([{ ...target, role: changed && kind === 'owner' ? 'member' : 'owner',
      spaceId: changed && kind === 'space' ? 'other' : spaceId }]) }),
    'org.network': () => ({ orgs: [org], unavailableOrgs: [], dataProblems: [], directory: { [org]: [] }, self: {
      deviceId: changed && kind === 'device' ? 'other' : machine, owner,
    } }),
    'agent.list': () => ({ ok: true, agents: [{ ...assistant,
      status: changed && kind === 'deleting' ? 'deleting' : assistant.status }], agentsWithoutRoutine: [] }),
    'agent.org.list': () => ({ agentId: changed && kind === 'identity' ? 'recreated' : agentId,
      orgs: changed && kind === 'ambiguous' ? [listing(true), listing(false)] : [listing(false)] }),
  });
  const submit = await select(port);
  changed = true;
  fireEvent.click(submit);
  expect(await screen.findByText(/重新核对/)).toBeInTheDocument();
  expect(writes(port)).toEqual([]);
});

it.each([true, false])('after a lost response reads the original listing (%s) without replaying the write', async listed => {
  let attempted = false;
  const port = setup({
    'agent.org.add': () => { attempted = true; throw new Error('lost'); },
    'agent.org.list': () => ({ agentId, orgs: [listing(attempted && listed)] }),
  });
  fireEvent.click(await select(port));
  expect(await screen.findByText(/未收到确认/)).toBeInTheDocument();
  expect(screen.queryByRole('button', { name: '确认添加' })).toBeNull();
  expect(screen.queryByText(/添加成功/)).toBeNull();
  expect(screen.getByText(/添加结果待核实/)).toBeInTheDocument();
  if (listed) expect(screen.getByText(/已在目标名录/)).toBeInTheDocument();
  const cut = port.calls.findIndex(call => call.method === 'agent.org.add');
  expect(port.calls.slice(cut + 1)).toContainEqual({ method: 'agent.org.list', params: { name } });
  expect(writes(port)).toHaveLength(1);
});

it('opens the existing create flow for an empty directory, tied to the original organization', async () => {
  const port = setup({ 'agent.org.list': () => ({ agentId, orgs: [listing(true)] }) });
  await renderOrgShell(port, { extraModules: [{
    id: 'agents', pages: { 'agent-create': () => <h1>创建表单</h1> }, available: { 'agent-create': () => true },
  }] });
  act(() => harnessShell().navigate({ page: 'org-manage', orgId: org }));
  fireEvent.click(await screen.findByRole('tab', { name: 'Agent' }));
  fireEvent.click(await screen.findByRole('button', { name: '添加 Agent' }));
  const picker = within(await screen.findByRole('dialog'));
  fireEvent.click(picker.getByRole('button', { name: '创建 Agent' }));
  await screen.findByRole('heading', { name: '创建表单' });
  expect(harnessRoute()).toEqual({ page: 'agent-create', directory: { id: org, spaceId, owner: 'test@example.invalid' } });
  expect(writes(port)).toEqual([]);
});

it.each(['listed', 'not-listed', 'different-agent', 'different-space', 'unavailable'])('only reads the created Agent in its original directory (%s)', async variant => {
  const port = setup({ 'agent.org.list': () => {
    if (variant === 'unavailable') throw new Error('lost');
    return { agentId: variant === 'different-agent' ? 'wrong' : agentId, orgs: [{
      ...listing(variant !== 'not-listed'), spaceId: variant === 'different-space' ? 'recreated' : spaceId,
    }] };
  } });
  const api = createOrgLiveSourceForPort(port).managedAgents!;
  expect(await api.verifyCreated({ id: org, spaceId, owner }, agentId, name)).toBe(variant === 'listed');
  expect(writes(port)).toEqual([]);
  expect(port.calls.filter(call => call.method === 'agent.org.list').map(call => call.params)).toEqual([{ name }]);
});

it('distinguishes two matching names by provider and shows actual directory availability', async () => {
  const other = 'a.' + 'b'.repeat(26);
  const port = setup({
    targets: () => ({
      orgDirectoryStatus: { [org]: 'ok' },
      targets: [
        { ...agentTarget(agentId, [org]), displayName: '同名助手', status: 'online' },
        { ...agentTarget(other, [org]), targetUri: 'agent:lee:desk:' + other, displayName: '同名助手', status: 'offline' },
      ],
    }),
  });
  await manage(port);
  fireEvent.click(screen.getByRole('tab', { name: 'Agent' }));
  const panel = within(await screen.findByRole('tabpanel', { name: 'Agent' }));
  expect(panel.getAllByText('同名助手')).toHaveLength(2);
  expect(panel.getByText('user:me · ' + agentId).closest('li')).toHaveTextContent('在线');
  expect(panel.getByText('user:lee · ' + other).closest('li')).toHaveTextContent('离线');
  expect(writes(port)).toEqual([]);
});

it.each(['owner', 'account', 'network', 'cancelled'])('stops before reading local agents when the target changes (%s)', async kind => {
  const controller = new AbortController();
  const port = setup({
    'org.list': () => {
      if (kind === 'cancelled') controller.abort();
      return { ...orgList([{ ...target, role: kind === 'owner' ? 'member' : 'owner' }]), selectionRevision };
    },
    'org.network': () => ({
      orgs: kind === 'network' ? ['another'] : [org], dataProblems: [], unavailableOrgs: [],
      directory: { [org]: [] }, self: { deviceId: machine, owner: kind === 'account' ? 'user:another' : owner },
    }),
  });
  const api = createOrgLiveSourceForPort(port).managedAgents!;
  await expect(api.candidates({ id: org, spaceId, owner }, controller.signal)).rejects.toThrow();
  expect(port.calls.map(call => call.method)).toEqual(kind === 'owner' || kind === 'cancelled'
    ? ['org.list'] : ['org.list', 'org.network']);
});
