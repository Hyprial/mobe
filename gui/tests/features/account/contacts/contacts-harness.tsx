import { ShellLayoutContext } from '../../../../src/components/shell';
import { renderWithNotifications } from '../../../support/notify-harness';
import { waitFor } from '@testing-library/react';
import { expect } from 'vitest';
import { ContactsScreen, createContactUsersPort, type ContactsShell } from '../../../../src/features/account';
import type { AgentDirectoryRow, AgentsApi } from '../../../../src/features/agents';
import { createAvatarPorts } from '../../../../src/features/avatar';
import { createOrgLiveSource, OrgDomainProvider, useOrgDomain } from '../../../../src/features/org';
import type { MethodAccess } from '../../../../src/client';
import { createGeneratedClient, type GeneratedClient } from '../../../../src/client/generated';
import type { GuiRoute, ObjectPanelSubject, ShellPopover } from '../../../../src/state/routes';
import { agentTarget, notServed, orgList, orgPortDouble, type OrgHandler } from '../../../support/org/shell-harness';

export function selfMember(space_id: unknown) {
  return { space_id, user: 'user:me', uidRef: 'u.ou_cccccccccccccccc', mode: 'rw', added_by: 'user:me', added_at: '1' };
}

export const WRITER = `a.${'w'.repeat(26)}`;
export const RESEARCH = `a.${'r'.repeat(26)}`;

export function agentRow(agentId: string, displayName: string, runtime: 'online' | 'offline'): AgentDirectoryRow {
  const actor = `agent:me:node-a:${agentId}`;
  return {
    actor,
    agentId,
    uri: actor,
    displayName,
    owner: 'me',
    host: 'node-a',
    provider: null,
    model: null,
    harness: null,
    preferredHarness: null,
    capabilities: [],
    runState: { runtime } as AgentDirectoryRow['runState'],
    cwd: null,
    homeMtimeMs: null,
    createdAtMs: null,
    hasLastSessionId: null,
    lastActiveAtMs: null,
  };
}

export const LOCAL_AGENTS = [agentRow(WRITER, 'Writer', 'online')];

export function backend(overrides: Partial<Record<string, OrgHandler>> = {}) {
  return orgPortDouble((method, params) => {
    const override = overrides[method];
    if (override) return override(method, params);
    switch (method) {
      case 'org.list':
        return orgList([{ org: 'group-acme', role: 'owner', current: true }]);
      case 'targets':
        return { targets: [agentTarget(WRITER), { ...agentTarget(RESEARCH, ['group-acme']), displayName: 'Research' }] };
      case 'org.network':
        return {
          orgs: [params.org],
          unavailableOrgs: [],
          dataProblems: [],
          paneStatus: { directory: { available: true }, mappedPeers: { available: false }, sidecar: { available: false } },
          directory: {
            [String(params.org)]: [
              { deviceId: 'dev-a', owner: 'user:me', presence: 'online', updatedAt: '2026-12-09T09:30:00Z' },
              { deviceId: 'dev-b', owner: 'user:bob', presence: 'offline', updatedAt: '2026-12-09T09:30:00Z' },
            ],
          },
          self: { deviceId: 'dev-a', owner: 'user:me' },
        };
      case 'hosts':
        return { hosts: [] };
      case 'orgfs.spaces':
        return {
          spaces: [{ space_id: 'space-group-acme', name: 'acme', owner: 'user:me', created_at: '2026-12-09T09:30:00Z' }],
        };
      case 'orgfs.members':
        return {
          members: [
            selfMember(params.spaceId),
            { space_id: params.spaceId, user: 'user:bob', mode: 'ro', added_by: 'user:me', added_at: '2026-12-09T09:31:00Z' },
          ],
        };
      case 'orgfs.status':
        return { space_id: params.spaceId };
      case 'orgfs.ls':
      case 'orgfs.trash':
        return { nodes: [] };
      case 'identity.users.list':
        return {
          users: [
            { owner: 'bob', userKey: 'uk-not-the-owner', displayName: 'Bob Chen', nickname: null, realName: null, kind: 'member', createdAtMs: 1, updatedAtMs: 1 },
            { owner: null, userKey: 'guest-1', displayName: 'Guest', nickname: null, realName: null, kind: 'guest', createdAtMs: 1, updatedAtMs: 1 },
          ],
        };
      case 'avatar.list':
        return { avatars: [] };
      default:
        return notServed(method);
    }
  });
}

type Port = ReturnType<typeof backend>;

function clientFor(port: Port): GeneratedClient {
  return createGeneratedClient({
    async invoke<TResult>(method: string, params: object = {}): Promise<TResult> {
      return (await port.request(method, params as Record<string, unknown>)) as TResult;
    },
  });
}

interface OpenOptions {
  readonly agents?: AgentsApi | null;
  readonly refuse?: readonly string[];
  readonly agentCreate?: boolean;
  readonly agentEdit?: boolean;
  readonly compact?: boolean;
  readonly renderRemoteAgentDetails?: Parameters<typeof ContactsScreen>[0]['renderRemoteAgentDetails'];
}

interface ShellRecord {
  readonly routes: GuiRoute[];
  readonly panels: (ObjectPanelSubject | null)[];
  readonly popovers: ShellPopover[];
  readonly toasts: string[];
}

export let shellRecord: ShellRecord;

function recordingShell(): ContactsShell {
  shellRecord = { routes: [], panels: [], popovers: [], toasts: [] };
  return {
    currentOrgId: null,
    setCurrentOrgId: () => undefined,
    popover: null,
    openPopover: (popover) => shellRecord.popovers.push(popover),
    closePopover: () => undefined,
    navigate: (route) => shellRecord.routes.push(route),
    openPanel: (subject) => shellRecord.panels.push(subject),
    toast: (message) => shellRecord.toasts.push(message),
  };
}

function RefreshOrganisations() {
  const { gateway, snapshot } = useOrgDomain();
  return <>
    <button type="button" onClick={() => void gateway.refresh(null)}>重读组织列表</button>
    <button type="button" onClick={() => snapshot.currentOrgId && void gateway.loadOrgDetail(snapshot.currentOrgId)}>重读组织详情</button>
  </>;
}

export async function openContacts(port: Port, options: OpenOptions = {}): Promise<HTMLElement> {
  const client = clientFor(port);
  const refused = new Set(options.refuse ?? []);
  const methodAccess: MethodAccess = (method) => (refused.has(method) ? { available: false, code: 'METHOD_NOT_FOUND' } : { available: true });
  const agents: AgentsApi | undefined = options.agents === null
    ? undefined
    : (options.agents ?? ({ list: async () => LOCAL_AGENTS } as AgentsApi));
  const users = createContactUsersPort(client, methodAccess);
  renderWithNotifications(
    <OrgDomainProvider source={createOrgLiveSource(client, methodAccess)}>
      <RefreshOrganisations />
      <ShellLayoutContext.Provider value={{ compact: options.compact ?? false, back: null, backLabel: '返回对话' }}><ContactsScreen
        shell={recordingShell()}
        access={{ chat: true, owner: 'me', agentCreate: options.agentCreate ?? true, agentEdit: options.agentEdit ?? true }}
        agents={agents}
        chatTargets={async (kind) => (await client.targets({ kind })).targets}
        {...(users ? { users } : {})}
        avatarPorts={createAvatarPorts({ client, methodAccess })}
        renderRemoteAgentDetails={options.renderRemoteAgentDetails}
      /></ShellLayoutContext.Provider>
    </OrgDomainProvider>,
  );
  const body = await waitFor(() => {
    const root = document.querySelector<HTMLElement>('[data-page="contacts"]');
    expect(root).not.toBeNull();
    return root!;
  });
  return body.closest<HTMLElement>('.ui-shell-page')!;
}

export function group(page: HTMLElement, name: 'agents' | 'members'): HTMLElement {
  const node = page.querySelector<HTMLElement>(`[data-contacts-group="${name}"]`);
  if (!node) throw new Error(`no ${name} group`);
  return node;
}

export function lastPanel(): ObjectPanelSubject | null | undefined {
  return shellRecord.panels.at(-1);
}
