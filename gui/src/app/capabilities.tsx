/**
 * Decision record (M1 same-origin host, 2026-11-05)
- Ordinary product composition receives one already-authorized backend
  connection and uses its single GeneratedClient for agents, user settings,
  chat reads and org. No page or adapter constructs a transport or credential.
- Connected App composition derives these adapters from that connection even
  when a caller supplies no capabilities object. Explicit capabilities only
  override individual entries; they do not select another client.
- Reference and native test compositions may still inject narrow capabilities,
  but an absent provider is an absent port, never an implicit network path.
- Device cards (2026-11-14): a read port is handed down only when the served
  catalog admits the read its card issues (daemon.status, autoupdate.status,
  top.snapshot, log.page; the migration records also need upgrade.steps.status).
  A card without a port is not rendered. A dispatched 404 stays an ordinary
  failed read of a rendered card.
- Agent directory (2026-11-14, verification): `agents` is supplied only when the
  injected client has the agent.list handler and the served catalog does not
  refuse agent.list. Otherwise the composition has no agent source, the shell
  hides the Agent destination, and no failure card whose retry cannot succeed
  is rendered; a list read that was dispatched and failed keeps its card.
- Retired surfaces (GUI rework F-d1, 2026-12-08; owner ruling 2026-12-08: what
  the new prototype does not show is deleted, not switched off): the first-run
  wizard, the model-key save adapter, the shared-credential and native-Auth
  readers and the provider login-file ports are gone from this composition.
  `account` carries the sign-in, logout and status actions the settings account
  section uses. `localManagement`, `upgradeStatus`, `logs` and `diagnostic`
  stay until the device page is rebuilt.
- Decision record (GUI rework F, critic-486 M2, 2026-12-09): the shell hands a route module the connection's
  `beginTransition` so a page can enter the reconnecting state before it restarts the daemon (P4-R7). It is
  given only when the connection has one, and it always reports a reconnect: the sign-out transition stays with
  the account logout, which calls the connection itself.
 */

import { createContext, useContext, type ReactNode } from 'react';
import { accessRefusal, type MethodAccess } from '../client';
import type { GeneratedClient } from '../client/generated';
import {
  createDiagnosticApiFromClient,
  createSettingsReadApis,
  type DiagnosticApi,
  type LocalManagementApi,
  type LogsApi,
  type UpgradeStatusApi,
} from '../features/settings';
import {
  createChatChannelsDaemonApi,
  createChatSendApi,
  createGroupAdminApiFromClient,
  createGroupChatReadApiFromClient,
  createGroupPostApiFromClient,
  type ChatSendApi,
  type GroupAdminApi,
  type GroupChatReadApi,
  type GroupPostApi,
  type MessageReadApi,
} from '../features/chat-channels';
import { createAgentsApi, type AgentsApi, type AgentMutationGateway } from '../features/agents';
import type { AccountActions } from '../features/account';
import { AccountSessionProvider, createConnectedAccountPort } from '../features/account';
import { createOrgLiveSource, type OrgDomainSource } from '../features/org';
import { createPlatformIntegrationsApiFromClient, type PlatformIntegrationsApi } from '../features/connections';
import { createAgentAdapterBindingsFromClient, type AgentAdapterBindingsApi } from '../features/agents';
import type { BackendConnection } from './backend';

/** App composition only. Pages never select a process, endpoint or credential store. */
export interface GuiCapabilities {
  readonly account: AccountActions;
  readonly localManagement?: LocalManagementApi;
  readonly logs?: LogsApi;
  readonly diagnostic?: DiagnosticApi;
  readonly upgradeStatus?: UpgradeStatusApi;
  readonly platformIntegrations?: PlatformIntegrationsApi;
  readonly agentAdapterBindings?: AgentAdapterBindingsApi;
  readonly messageRead?: MessageReadApi;
  readonly groupChatRead?: GroupChatReadApi;
  readonly groupAdmin?: GroupAdminApi;
  readonly groupPost?: GroupPostApi;
  readonly chatSend?: ChatSendApi;
  readonly chatSession?: { readonly actor: string; readonly generation: string };
  readonly chatTargets?: (kind: 'agent') => Promise<readonly {
    readonly targetUri: string; readonly targetKind: string;
    readonly deliverable: boolean; readonly actor: string | null;
    readonly agentId?: string | null;
  }[]>;
  readonly orgSource?: OrgDomainSource;
  /** Distinguishes an authoritative host source from an isolated fixture source. */
  readonly orgSourceKind?: 'host' | 'isolated';
  readonly agents?: AgentsApi;
  readonly agentDelete?: AgentMutationGateway['delete'];
  /** Composition-level action availability from the served catalog. */
  readonly methodAccess?: MethodAccess;
  readonly client?: GeneratedClient;
  /** Asks the connection to enter its reconnecting state; absent where the connection has none (Contract Mock). */
  readonly beginTransition?: () => void;
}

const unavailableCapabilities: GuiCapabilities = Object.freeze({
  account: Object.freeze({}),
});

export function createConnectedGuiCapabilities(connection: BackendConnection): GuiCapabilities {
  const client = connection.client;
  const methodAccess: MethodAccess = connection.methodAccess;
  const chat = createChatChannelsDaemonApi(client, methodAccess);
  const accountPort = createConnectedAccountPort(client, methodAccess);
  const reads = createSettingsReadApis(client);
  const served = (method: string) => accessRefusal(methodAccess, method) === null;
  const targetsReadable = accessRefusal(methodAccess, 'targets', { kind: 'agent' }) === null;
  const messagesReadable = ['message.query', 'conversations.list']
    .some(method => accessRefusal(methodAccess, method) === null);
  const groupReadable = served('conversations.list') && served('conversations.get');
  const groupAdminAvailable = groupReadable || served('conversations.create')
    || served('conversations.members.add') || served('conversations.members.remove');
  const directory = createAgentsApi(client, methodAccess);
  const agents = directory.list !== undefined && accessRefusal(methodAccess, 'agent.list') === null
    ? directory : undefined;
  const logout = accountPort.actions.logoutAccount;
  const account: AccountActions = Object.freeze({
    ...accountPort.actions,
    ...(logout ? {
      logoutAccount: async () => {
        const result = await logout.call(accountPort.actions);
        if (result.status === 'logged-out') connection.beginTransition?.('logout');
        return result;
      },
    } : {}),
  });
  const chatSend = createChatSendApi({
    send: params => client.message.send({ ...params, to: [...params.to] }),
    keyLookup: params => client.message.send.keyLookup(params),
  }, {
    access: methodAccess,
    storage: {
      getItem: name => globalThis.sessionStorage.getItem(name),
      setItem: (name, value) => globalThis.sessionStorage.setItem(name, value),
      removeItem: name => globalThis.sessionStorage.removeItem(name),
    },
  });

  return Object.freeze({
    account,
    client,
    methodAccess,
    ...(agents === undefined ? {} : { agents }),
    ...(served('daemon.status') ? { localManagement: reads.localManagement } : {}),
    ...(served('autoupdate.status') ? {
      upgradeStatus: served('upgrade.steps.status') ? reads.upgradeStatus : { status: reads.upgradeStatus.status },
    } : {}),
    ...(served('log.page') ? { logs: reads.logs } : {}),
    ...(served('top.snapshot') ? { diagnostic: createDiagnosticApiFromClient(client) } : {}),
    ...(accessRefusal(methodAccess, 'adapter.list') === null
      ? { platformIntegrations: createPlatformIntegrationsApiFromClient({ adapter: client.adapter, management: client.management }, methodAccess) } : {}),
    agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess),
    ...(messagesReadable ? { messageRead: chat.messageRead } : {}),
    ...(groupReadable ? { groupChatRead: createGroupChatReadApiFromClient(client, methodAccess) } : {}),
    ...(groupAdminAvailable ? { groupAdmin: createGroupAdminApiFromClient(client, methodAccess) } : {}),
    groupPost: createGroupPostApiFromClient(client, { access: methodAccess }),
    chatSend,
    ...(targetsReadable
      ? { chatTargets: async (kind: 'agent') => (await client.targets({ kind })).targets } : {}),
    ...(connection.beginTransition ? { beginTransition: () => connection.beginTransition?.('reconnect') } : {}),
    ...(connection.descriptor.principalActor ? { chatSession: Object.freeze({
      actor: connection.descriptor.principalActor,
      generation: connection.descriptor.generation,
    }) } : {}),
    ...(accessRefusal(methodAccess, 'org.list') === null
      ? { orgSource: createOrgLiveSource(client, methodAccess), orgSourceKind: 'host' as const }
      : {}),
  });
}

export function createWebGuiCapabilities(): GuiCapabilities {
  return unavailableCapabilities;
}

const Capabilities = createContext<GuiCapabilities>(unavailableCapabilities);
export function GuiCapabilitiesProvider({ value, children }: {
  readonly value?: GuiCapabilities;
  readonly children: ReactNode;
}) {
  const effective = value ?? unavailableCapabilities;
  return <Capabilities.Provider value={effective}>
    <AccountSessionProvider actions={effective.account}>{children}</AccountSessionProvider>
  </Capabilities.Provider>;
}
export function useGuiCapabilities(): GuiCapabilities {
  return useContext(Capabilities);
}
