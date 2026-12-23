/**
 * The two places that show the Agent's organization listing (#2344), each through the real AppShell and the
 * product route module: the object panel of a local Agent, and the Contacts card of a remote Agent. Contacts
 * shows it only for Agents of the signed-in account.
 */
import { useReducer } from 'react';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { AppShell } from '../../../src/app/AppShell';
import { createBackendConnection } from '../../../src/app/backend';
import { createConnectedGuiCapabilities, GuiCapabilitiesProvider, type GuiCapabilities } from '../../../src/app/capabilities';
import { createRouteRegistry } from '../../../src/app/routes';
import { agentsModule } from '../../../src/app/routes/agents';
import { orgModule } from '../../../src/app/routes/org';
import { connectContractMock, contractExamples } from '../../../src/dev/contract-mock';
import { appReducer, createEmptyState } from '../../../src/state/appReducer';
import { AUTHENTICATED_TEST_CAPABILITIES } from '../../support/demo-baseline';
import { agentTarget, domainError, harnessShell, notServed, orgList, orgPortDouble, renderOrgShell } from '../../support/org/shell-harness';

const SAVED = '已保存。其他成员的设备同步后更新。';
const OWN = `a.${'o'.repeat(26)}`;
const FOREIGN = `a.${'f'.repeat(26)}`;

const registry = createRouteRegistry([agentsModule, orgModule]);

async function openAgentPanel(capabilities: GuiCapabilities, agentId = 'worker') {
  function Harness() {
    const [state, dispatch] = useReducer(appReducer, undefined, () => appReducer(
      appReducer(createEmptyState(), { type: 'navigate', page: 'chat' }),
      { type: 'shell-panel', subject: { kind: 'agent', agentId } },
    ));
    return <AppShell state={state} dispatch={dispatch} registry={registry} />;
  }
  render(<GuiCapabilitiesProvider value={capabilities}><Harness /></GuiCapabilitiesProvider>);
  return within(await screen.findByRole('complementary', { name: 'worker' }, { timeout: 5000 }));
}

function olderConnection(hasOrganizations: boolean) {
  const examples: Record<string, string> = {
    'onboarding.status': 'first-run-recorded',
    'agent.list': 'with-main-agent',
    'agent.cell.get': 'active-cell-by-agent-id',
    ...(hasOrganizations ? { 'org.list': 'work-org-owner', targets: 'multi-org-directory' } : {}),
  };
  const calls: string[] = [];
  const connection = createBackendConnection({
    async invoke<TResult>(method: string): Promise<TResult> {
      calls.push(method);
      const result = contractExamples(method).find(({ name }) => name === examples[method])?.result;
      if (!result) throw new Error(`Unexpected request: ${method}`);
      return result as TResult;
    },
  }, {
    interfaceVersion: 1,
    driver: 'daemon',
    phase: 'ready',
    generation: 'test-generation',
    catalogDigest: 'sha256:test-catalog',
    methods: Object.keys(examples).map((name) => ({ name, callable: true, state: 'available', mutates: false })),
  });
  return { capabilities: createConnectedGuiCapabilities(connection), calls };
}

it('lists memberships read-only when the connected catalogue has no listing methods', async () => {
  const { capabilities, calls } = olderConnection(true);
  expect(capabilities.orgSource).toBeDefined();
  expect(capabilities.orgSource?.agentListing).toBeUndefined();
  const panel = await openAgentPanel(capabilities, 'a.workeraaaaaaaaaaaaaaaaaaaa');
  const section = within(await panel.findByRole('region', { name: '所属组织' }));
  expect(within(section.getByRole('list', { name: '所属组织列表' })).getByText('mobe dev')).toBeVisible();
  expect(section.queryByRole('button', { name: /移出清单|放回清单/ })).toBeNull();
  expect(panel.queryByRole('region', { name: /^(通信|迁移)$/ })).toBeNull();
  expect(calls).toContain('org.list');
  expect(calls.filter((method) => method.startsWith('agent.org.'))).toEqual([]);
});

it('omits the section when the connected catalogue has no organization source', async () => {
  const { capabilities, calls } = olderConnection(false);
  expect(capabilities.orgSource).toBeUndefined();
  const panel = await openAgentPanel(capabilities, 'a.workeraaaaaaaaaaaaaaaaaaaa');
  expect(panel.queryByRole('region', { name: '所属组织' })).toBeNull();
  expect(calls.filter((method) => /^(org\.|agent\.org\.)/.test(method))).toEqual([]);
});

it('lists and removes a local Agent in the object panel', async () => {
  const { connection } = await connectContractMock({ scenario: 'success' });
  const panel = await openAgentPanel(createConnectedGuiCapabilities(connection));
  const section = within(await panel.findByRole('region', { name: '所属组织' }));
  fireEvent.click(await section.findByRole('button', { name: '移出清单：Build team' }));
  fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '移出' }));
  expect(await section.findByRole('button', { name: '放回清单：Build team' })).toBeEnabled();
  expect(screen.getByText(SAVED)).toBeVisible();
});

it('shows the listing on the Contacts card of an own remote Agent and hides it for another account', async () => {
  const remote = (agentId: string, owner: string, displayName: string) => {
    const uri = `agent:${owner}:node-b:${agentId}`;
    return { ...agentTarget(agentId, ['group-acme']), targetUri: uri, actor: uri, displayName };
  };
  const port = orgPortDouble((method) => {
    switch (method) {
      case 'org.list':
        return orgList([{ org: 'group-acme', role: 'owner', current: true }]);
      case 'targets':
        return { targets: [remote(OWN, 'me', 'Own agent'), remote(FOREIGN, 'bob', 'Foreign agent')] };
      case 'agent.org.list':
        throw domainError('AGENT_NOT_ON_THIS_DEVICE', method, 'dispatched');
      default:
        return notServed(method);
    }
  });
  await renderOrgShell(port, {
    capabilities: {
      account: {
        ...AUTHENTICATED_TEST_CAPABILITIES.account!,
        getAccountState: async () => ({ account: { status: 'authenticated', owner: 'user:me' }, device: { status: 'ready' } }),
      },
      agents: { list: async () => [] },
    },
  });
  act(() => harnessShell().navigate({ page: 'contacts' }));
  const listed = () => port.calls.filter((call) => call.method === 'agent.org.list').map((call) => call.params);

  fireEvent.click(await screen.findByRole('button', { name: /^Foreign agent/ }));
  const foreign = screen.getByRole('dialog', { name: 'Foreign agent' });
  await act(async () => {});
  expect(within(foreign).queryByRole('region', { name: '所属组织' })).toBeNull();
  expect(listed()).toEqual([]);
  fireEvent.click(within(foreign).getByRole('button', { name: '关闭对话框' }));

  fireEvent.click(screen.getByRole('button', { name: /^Own agent/ }));
  const section = await within(screen.getByRole('dialog', { name: 'Own agent' })).findByRole('region', { name: '所属组织' });
  await waitFor(() => expect(within(section).getByText('请在运行它的设备上操作')).toBeVisible());
  expect(within(section).getByRole('button', { name: '移出清单' })).toBeDisabled();
  expect(listed()).toEqual([{ name: OWN }]);
});
