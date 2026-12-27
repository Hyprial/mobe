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
  section uses. Inside the desktop shell it also carries `openAuthorization`
  from the shell's injected system-browser opener (#1301); a plain browser
  composes the same actions without it. `localManagement`, `upgradeStatus`, `logs` and `diagnostic`
  were removed when P4 rebuilt the device page: its route module builds its
  own ports from the client (GUI rework P4, 2026-12-09).
- Decision record (GUI rework F, critic-486 M2, 2026-12-09): the shell hands a route module the connection's
  `beginTransition` so a page can enter the reconnecting state before it restarts the daemon (P4-R7). It is
  given only when the connection has one, and it always reports a reconnect: the sign-out transition stays with
  the account logout, which calls the connection itself.
- Decision record (#569 mobile guard, 2026-12-09): `beginTransition` precedes one action only, the daemon restart,
  so it is handed down only while the served catalog admits `daemon.restart`. A catalog without it (the mobile
  whitelist) gets no transition, and the mobile boundary gate sees the capability gated by a PC-only method.
- `watchGroupList` (#1892, 2026-12-24) follows the same rule through `conversations.create`: a computer older than
  #2429 sends a phone no groups notices and does not serve that method, so its phone gets no watch.
- Decision record (#2429, 2026-12-24; owner: a paired phone is its user): the phone uses this same assembly. It hands
  in the account its handshake named (`pairedAccount`) and its `hostLink`, nothing else; every other capability
  follows the served catalog, as on the computer.
 */

import { createContext, useContext, type ReactNode } from 'react';
import { accessRefusal, type MethodAccess } from '../client';
import type { GeneratedClient } from '../client/generated';
import {
  createChatChannelsDaemonApi,
  createChatSendApi,
  createGroupAdminApiFromClient,
  createGroupChatReadApiFromClient,
  createGroupPostApiFromClient,
  type ChatSendApi,
  type ConnectedChatPort,
  type GroupAdminApi,
  type GroupChatReadApi,
  type TabDrafts,
  type GroupPostApi,
  type MessageReadApi,
} from '../features/chat-channels';
import { createAgentsApi, followAgentDirectory, type AgentsApi, type AgentMutationGateway } from '../features/agents';
import type { AccountActions, LoginLanding, PairedAccount } from '../features/account';
import { AccountSessionProvider, createConnectedAccountPort, createPairedAccountActions, withNativeAuthorization } from '../features/account';
import { nativeAuthorizationOpener } from '../platform/auth';
import { createOrgLiveSource, type OrgDomainSource } from '../features/org';
import { createPlatformIntegrationsApiFromClient, type PlatformIntegrationsApi } from '../features/connections';
import { createAgentAdapterBindingsFromClient, type AgentAdapterBindingsApi } from '../features/agents';
import type { HostLinkPort } from '../features/settings';
import type { BackendConnection } from './backend';
import { agentChanges, groupListChanges } from './backend/connection';

/** App composition only. Pages never select a process, endpoint or credential store. */
export interface GuiCapabilities {
  readonly account: AccountActions;
  readonly platformIntegrations?: PlatformIntegrationsApi;
  readonly agentAdapterBindings?: AgentAdapterBindingsApi;
  readonly messageRead?: MessageReadApi;
  readonly groupChatRead?: GroupChatReadApi;
  readonly watchHistory?: (documentOrPeer: string, notify: (kind: 'history' | 'reset' | 'interrupted') => void) => () => void;
  /** Calls back when the group list, or the caller's place in a group, may have changed: reread it (#1892). */
  readonly watchGroupList?: (notify: () => void) => () => void;
  readonly groupAdmin?: GroupAdminApi;
  readonly groupPost?: GroupPostApi;
  readonly chatSend?: ChatSendApi;
  readonly chatDrafts?: { readonly owner: string; readonly store: TabDrafts };
  readonly chatSession?: { readonly actor: string; readonly generation: string };
  readonly chatTargets?: ConnectedChatPort['targets'];
  readonly chatLogin?: ConnectedChatPort['login'];
  readonly orgSource?: OrgDomainSource;
  /** Distinguishes an authoritative host source from an isolated fixture source. */
  readonly orgSourceKind?: 'host' | 'isolated';
  readonly agents?: AgentsApi;
  readonly agentDelete?: AgentMutationGateway['delete'];
  /** Composition-level action availability from the served catalog. */
  readonly methodAccess?: MethodAccess;
  readonly client?: GeneratedClient;
  /** The paired computer this composition reaches its daemon through, with switch, add and disconnect (the phone). */
  readonly hostLink?: HostLinkPort;
  /** The account the handshake with that computer named; present only on the phone. */
  readonly pairedAccount?: PairedAccount;
  /** Asks the connection to enter its reconnecting state; absent where the connection has none (Contract Mock). */
  readonly beginTransition?: () => void;
}

const unavailableCapabilities: GuiCapabilities = Object.freeze({
  account: Object.freeze({}),
});

export function createConnectedGuiCapabilities(connection: BackendConnection, pairedAccount?: PairedAccount): GuiCapabilities {
  const client = connection.client;
  const methodAccess: MethodAccess = connection.methodAccess;
  const chat = createChatChannelsDaemonApi(client, methodAccess);
  const accountPort = createConnectedAccountPort(client, methodAccess, () => connection.beginTransition?.('reconnect'));
  const served = (method: string) => accessRefusal(methodAccess, method) === null;
  const targetsReadable = accessRefusal(methodAccess, 'targets', { kind: 'agent' }) === null;
  const messagesReadable = ['message.query', 'conversations.list']
    .some(method => accessRefusal(methodAccess, method) === null);
  const groupReadable = served('conversations.list') && served('conversations.get') && served('conversations.history');
  const groupAdminAvailable = groupReadable || served('conversations.create')
    || served('conversations.members.add') || served('conversations.members.remove')
    || served('conversations.members.publish.set');
  const chatSendable = served('message.send') && served('message.send.key_lookup')
    && (targetsReadable || (served('conversations.list') && served('conversations.history')));
  const groupPostable = served('conversations.post');
  const directory = followAgentDirectory(createAgentsApi(client, methodAccess), agentChanges(connection));
  const watchGroupList = groupReadable ? groupListChanges(connection) : undefined;
  const agents = directory.list !== undefined && accessRefusal(methodAccess, 'agent.list') === null
    ? directory : undefined;
  const logout = accountPort.actions.logoutAccount;
  const nativeOpen = nativeAuthorizationOpener();
  const connectedAccount: AccountActions = Object.freeze({
    ...(nativeOpen ? withNativeAuthorization(accountPort.actions, nativeOpen) : accountPort.actions),
    ...(logout ? {
      logoutAccount: async () => {
        const result = await logout.call(accountPort.actions);
        if (result.status === 'logged-out') connection.beginTransition?.('logout');
        return result;
      },
    } : {}),
  });
  const account = pairedAccount
    ? createPairedAccountActions(connectedAccount, pairedAccount, served('onboarding.status')) : connectedAccount;
  const chatSession = connection.descriptor.principalActor ? Object.freeze({
    actor: connection.descriptor.principalActor,
    generation: connection.descriptor.generation,
  }) : undefined;
  const chatSend = chatSendable ? createChatSendApi({
    send: ({ tags, ...rest }) => client.message.send({
      ...rest,
      to: [...rest.to],
      ...(tags === undefined ? {} : { tags: [...tags] }),
    }),
    keyLookup: params => client.message.send.keyLookup(params),
  }, {
    access: methodAccess,
    session: chatSession,
    storage: {
      getItem: name => globalThis.sessionStorage.getItem(name),
      setItem: (name, value) => globalThis.sessionStorage.setItem(name, value),
      removeItem: name => globalThis.sessionStorage.removeItem(name),
    },
  }) : undefined;

  return Object.freeze({
    account,
    client,
    methodAccess,
    ...(served('daemon.subscribe') && connection.watchHistory ? { watchHistory: connection.watchHistory } : {}),
    ...(watchGroupList && served('conversations.create') ? { watchGroupList } : {}),
    ...(agents === undefined ? {} : { agents }),
    ...(accessRefusal(methodAccess, 'adapter.list') === null
      ? { platformIntegrations: createPlatformIntegrationsApiFromClient({ adapter: client.adapter, management: client.management }, methodAccess) } : {}),
    ...(served('adapter.list') ? { agentAdapterBindings: createAgentAdapterBindingsFromClient(client, methodAccess) } : {}),
    ...(messagesReadable ? { messageRead: chat.messageRead } : {}),
    ...(groupReadable ? { groupChatRead: createGroupChatReadApiFromClient(client, methodAccess) } : {}),
    ...(groupAdminAvailable ? { groupAdmin: createGroupAdminApiFromClient(client, methodAccess) } : {}),
    ...(groupPostable ? { groupPost: createGroupPostApiFromClient(client, { access: methodAccess }) } : {}),
    ...(chatSend === undefined ? {} : { chatSend }),
    ...(targetsReadable
      ? { chatTargets: async (kind: 'agent' | 'user') => (await client.targets({ kind })).targets } : {}),
    ...(connection.beginTransition && served('daemon.restart')
      ? { beginTransition: () => connection.beginTransition?.('reconnect') } : {}),
    ...(chatSession ? { chatSession } : {}),
    ...(!targetsReadable && chatSendable && chatSession && served('onboarding.status')
      ? { chatLogin: () => client.onboarding.status({}) } : {}),
    ...(accessRefusal(methodAccess, 'org.list') === null
      ? { orgSource: createOrgLiveSource(client, methodAccess), orgSourceKind: 'host' as const }
      : {}),
  });
}

export function createWebGuiCapabilities(): GuiCapabilities {
  return unavailableCapabilities;
}

const Capabilities = createContext<GuiCapabilities>(unavailableCapabilities);
export function GuiCapabilitiesProvider({ value, landing, children }: {
  readonly landing?: LoginLanding;
  readonly value?: GuiCapabilities;
  readonly children: ReactNode;
}) {
  const effective = value ?? unavailableCapabilities;
  return <Capabilities.Provider value={effective}>
    <AccountSessionProvider actions={effective.account} landing={landing}>{children}</AccountSessionProvider>
  </Capabilities.Provider>;
}
export function useGuiCapabilities(): GuiCapabilities {
  return useContext(Capabilities);
}
