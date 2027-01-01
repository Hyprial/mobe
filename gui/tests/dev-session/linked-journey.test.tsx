import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { App } from '../../src/App';
import { createBackendConnection } from '../../src/app/backend';
import type { AgentCreateResult, AgentListResult } from '../../src/client/generated/types';
import { contractExamples } from '../../src/dev/contract-mock';
import { AUTHENTICATED_TEST_CAPABILITIES } from '../support/demo-baseline';
import { LinkedPreviewComposition } from '../support/linked-composition';
import { acmeOwnerRead, agentTarget, orgList, orgPortDouble } from '../support/org/shell-harness';
import { openContacts } from '../support/shell-navigation';

const ORIGINAL_AGENT = `a.${'s'.repeat(26)}`;
const CREATED_AGENT = `a.${'r'.repeat(26)}`;

function example(method: string, name: string) {
  const value = contractExamples(method).find((entry) => entry.name === name);
  if (value?.kind !== 'success') throw new Error(`Missing success example for ${method}: ${name}`);
  return value.result;
}

function connectedDirectory(readable = true) {
  const reads = readable ? ['org.network', 'orgfs.spaces', 'orgfs.members'] : [];
  const exampleList = example('agent.list', 'one-agent') as unknown as AgentListResult;
  const exampleCreate = example('agent.create', 'new-agent') as unknown as AgentCreateResult;
  const existing = { ...exampleList.agents[0], actor: 'squire', agentId: ORIGINAL_AGENT, displayName: 'Squire' };
  const agents: AgentListResult['agents'] = [existing];
  const port = orgPortDouble((method, params) => {
    switch (method) {
      case 'agent.list': return { ...exampleList, agents: [...agents] };
      case 'agent.create': {
        const name = String(params.name);
        const agent = { ...exampleCreate.agent, actor: name, agentId: CREATED_AGENT, displayName: name };
        agents.push({
          ...agent,
          activityHints: { agentHomeMtimeMs: null, createdAtMs: agent.createdAtMs, hasLastSessionId: false },
          lastActiveAtMs: null,
        });
        return { ...exampleCreate, agent };
      }
      case 'agent.cell.get': return example(method, 'active-cell');
      case 'org.list': return orgList([{ org: 'group-acme', role: 'owner', current: true }]);
      case 'targets': return { targets: params.kind === 'agent' ? [agentTarget(ORIGINAL_AGENT, ['group-acme'])] : [] };
      default: return acmeOwnerRead(method, params);
    }
  });
  const connection = createBackendConnection({
    async invoke<TResult>(method: string, params: object = {}): Promise<TResult> {
      return (await port.request(method, params as Record<string, unknown>)) as TResult;
    },
  }, {
    interfaceVersion: 1,
    driver: 'contract-mock',
    phase: 'ready',
    generation: 'linked-directory',
    catalogDigest: 'sha256:linked-directory',
    methods: ['agent.list', 'agent.create', 'agent.cell.get', 'org.list', 'targets', ...reads].map((name) => ({
      name, state: 'available', callable: true, mutates: name === 'agent.create',
    })),
  });
  return { connection, calls: port.calls };
}

describe('linked development session', () => {
  it('creates and edits an Agent, then reads both Agents in contacts in the same session', async () => {
    const user = userEvent.setup({ delay: null });
    const { connection, calls } = connectedDirectory();
    render(<App backend={{ status: 'connected', connection }} capabilities={AUTHENTICATED_TEST_CAPABILITIES} />);

    await openContacts(user);
    await screen.findByRole('button', { name: /^SquireAgent/ });
    expect(screen.queryByRole('button', { name: /^OrganiserAgent/ })).toBeNull();

    await user.click(screen.getByRole('button', { name: '创建 Agent' }));
    await user.type(await screen.findByLabelText(/^名字/), 'Organiser');
    await user.click(screen.getByRole('button', { name: /^创建$/ }));
    expect(await screen.findByRole('heading', { level: 1, name: /^编辑 Organiser/ })).toHaveFocus();
    expect(calls.filter(({ method }) => method === 'agent.create')).toEqual([
      { method: 'agent.create', params: { name: 'Organiser' } },
    ]);
    expect(calls).toContainEqual({ method: 'agent.cell.get', params: { name: CREATED_AGENT } });

    const readCount = calls.filter(({ method }) => method === 'agent.list').length;
    await openContacts(user);
    await screen.findByRole('button', { name: /^OrganiserAgent/ });
    const directory = screen.getByRole('region', { name: /^Agent$/ });
    const rows = within(directory).getAllByRole('listitem');
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent('Squire');
    expect(rows[1]).toHaveTextContent('Organiser');
    expect(calls.filter(({ method }) => method === 'agent.list').length).toBeGreaterThan(readCount);

    await user.click(within(directory).getByRole('button', { name: /^OrganiserAgent/ }));
    const panel = await screen.findByRole('complementary', { name: 'Organiser' });
    expect(within(panel).queryByRole('button', { name: '组织 acme' })).toBeNull();
    const orgMethods = calls.filter(({ method }) => /^(org|orgfs)\./.test(method)).map(({ method }) => method);
    expect(new Set(orgMethods)).toEqual(new Set(['org.list', 'org.network', 'orgfs.spaces', 'orgfs.members']));
    expect(calls).toContainEqual({ method: 'orgfs.members', params: { spaceId: 'space-group-acme' } });
  }, 20_000);

  it('keeps a shared Agent out of contacts when only the organization list can be read', async () => {
    const { connection, calls } = connectedDirectory(false);
    render(<App backend={{ status: 'connected', connection }} capabilities={AUTHENTICATED_TEST_CAPABILITIES} />);
    await openContacts(userEvent.setup({ delay: null }));
    expect(await screen.findByText('没有已确认的 Agent')).toBeVisible();
    expect(screen.queryByRole('button', { name: /^SquireAgent/ })).toBeNull();
    const orgMethods = calls.filter(({ method }) => /^(org|orgfs)\./.test(method)).map(({ method }) => method);
    expect(new Set(orgMethods)).toEqual(new Set(['org.list']));
  });

  it('V-05 offers the account menu with settings only and mounts no Agent settings page', async () => {
    const user = userEvent.setup({ delay: null });
    render(<LinkedPreviewComposition />);

    await user.click(
      screen.getByRole('button', { name: '我的账号' }),
    );
    expect(screen.getByRole('button', { name: '用户设置' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Agent 设置' })).toBeNull();
    expect(document.querySelector('[data-page="connections"]')).toBeNull();
    expect(document.querySelector('[data-module]')).toBeNull();
  }, 20_000);
});
