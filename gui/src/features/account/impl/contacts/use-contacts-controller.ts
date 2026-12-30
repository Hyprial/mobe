/**
 * Decision record (GUI rework P3 layer D, 2026-12-09; P3-plan §1.5, §2.3):
 * - The controller reads three sources on its own: the Agent directory (`useAgentDirectory`, through the API the
 *   route hands over), the organisation domain the shell provides, and display names through the route's users
 *   port. The feature never imports `app/`; the route passes the shell, the APIs and which pages exist.
 * - Wait for the first local Agent read before merging organisation rows. A first failure permits the organisation
 *   fallback, and a manual reload preserves the settled state and rows for the current source.
 * - Agent chat targets come from `targets {kind:'agent'}` (deliverable, canonical `agent:` URIs only).
 *   Targets are read only while the chat page exists. Clicking a remote Agent checks the target again.
 * - The members group follows the organisation the shell is viewing (`useViewedOrgDetail`, shared with the
 *   organisation pages), so contacts and the pill never disagree.
 * - Contacts makes no Agent write: 创建 Agent only navigates to the create page when that page exists.
 * - Avatars come from the shared loader through the route's ports; nothing here calls `avatar.*`.
 * - The local user directory supplies presentation names and its own read state. A write triggers a fresh read.
 */
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useNotifyUnavailable } from '../../../../components/notifications';
import { useAgentDirectory, useWaitingAgents, directoryRowToView, mergeOrganizationAgents, type AgentsApi } from '../../../agents';
import { useAvatars, type AvatarKey, type AvatarPorts, type ResolvedAvatar } from '../../../avatar';
import { isCanonicalAgentUri } from '../../../chat-channels';
import { useJoinOrCreate, useMemberChat, useOrgDomain, useViewedOrgDetail, type OrgEntryShell } from '../../../org';
import type { GuiRoute, ObjectPanelSubject } from '../../../../state/routes';
import { memberDisplayNames, type AddLocalUser, type ContactUsersPort, type LocalUser } from './contact-users';
import { contactsModel, type ContactRow, type ContactsModel } from './contacts-view-model';

export interface ContactsShell extends OrgEntryShell {
  readonly navigate: (route: GuiRoute) => void;
  readonly openPanel: (subject: ObjectPanelSubject | null) => void;
}

export type ChatTargetsRead = (kind: 'agent') => Promise<readonly {
  readonly targetUri: string;
  readonly deliverable: boolean;
  readonly agentId?: string | null;
}[]>;

export interface ContactsAccess {
  readonly chat: boolean;
  readonly agentCreate: boolean;
  readonly agentEdit: boolean;
}

export interface ContactsSources {
  readonly agents?: AgentsApi;
  readonly chatTargets?: ChatTargetsRead;
  readonly users?: ContactUsersPort;
  readonly avatarPorts?: AvatarPorts;
}

export interface ContactsController {
  readonly model: ContactsModel;
  readonly avatars: ReadonlyMap<AvatarKey, ResolvedAvatar>;
  readonly onOpen: (subject: ObjectPanelSubject) => void;
  readonly onMessage?: (row: ContactRow, targetUri: string | undefined) => void;
  readonly onCreateAgent?: () => void;
  readonly onChooseModel?: (agentId: string) => void;
  readonly onJoinOrCreate?: () => void;
  readonly onRetryAgents: () => void;
  readonly retryingAgents: boolean;
  readonly orgDirectoryPartial: boolean;
  readonly onRetryMembers: () => void;
  readonly memberRetryState: ReturnType<typeof useViewedOrgDetail>['retryState'];
  readonly memberIssue?: string;
  readonly localUsers: LocalUsersRead;
  readonly onReloadUsers: () => void;
  readonly addLocalUser?: AddLocalUser;
}

type AgentTargets = ReadonlyMap<string, string> | null;
type OnTargetsRead = (targets: AgentTargets) => void;

function useAgentTargets(read: ChatTargetsRead | undefined) {
  const [targets, setTargets] = useState<AgentTargets>(null);
  const refresh = useRef<((onRead?: OnTargetsRead) => void) | null>(null);

  useLayoutEffect(() => {
    setTargets(null);
    if (!read) return;
    let active = true;
    let revision = 0;
    const load = async (onRead?: OnTargetsRead) => {
      const current = ++revision;
      let targets: Map<string, string> | null = new Map();
      try {
        for (const row of await read('agent')) {
          if (!row.deliverable || !isCanonicalAgentUri(row.targetUri)) continue;
          targets.set(row.agentId ?? row.targetUri.split(':').at(-1)!, row.targetUri);
        }
      } catch {
        targets = null;
      }
      if (!active || current !== revision) return;
      setTargets(targets);
      onRead?.(targets);
    };
    refresh.current = (onRead) => { void load(onRead); };
    void load();
    return () => {
      active = false;
      refresh.current = null;
    };
  }, [read]);

  return { targets, refresh: (onRead: OnTargetsRead) => refresh.current?.(onRead) };
}

export type LocalUsersRead =
  | { readonly status: 'unavailable' | 'loading' | 'error' }
  | { readonly status: 'ready'; readonly rows: readonly LocalUser[] };

function useLocalUsers(port: ContactUsersPort | undefined) {
  const [revision, setRevision] = useState(0);
  const [read, setRead] = useState<{
    port: ContactUsersPort;
    revision: number;
    result: LocalUsersRead;
  }>();
  useEffect(() => {
    if (!port) return;
    let active = true;
    port.list().then((rows) => {
      if (active) setRead({ port, revision, result: { status: 'ready', rows } });
    }).catch(() => {
      if (active) setRead({ port, revision, result: { status: 'error' } });
    });
    return () => { active = false; };
  }, [port, revision]);
  const result: LocalUsersRead = !port ? { status: 'unavailable' }
    : read?.port === port && read.revision === revision ? read.result : { status: 'loading' };
  return { result, reload: () => setRevision((value) => value + 1) };
}

export function useContactsController(
  shell: ContactsShell,
  sources: ContactsSources,
  access: ContactsAccess,
): ContactsController {
  const directory = useAgentDirectory(sources.agents);
  const agentStatus = directory.status === 'unwired' ? 'unwired'
    : !directory.hasCompletedRead ? 'loading'
      : directory.retrying || directory.error !== undefined ? 'error' : 'ready';
  const { snapshot } = useOrgDomain();
  const viewed = useViewedOrgDetail(shell, undefined);
  const openMemberChat = useMemberChat(shell, viewed, access.chat);
  const agentTargets = useAgentTargets(access.chat ? sources.chatTargets : undefined);
  const localUsers = useLocalUsers(sources.users);
  const names = localUsers.result.status === 'ready' ? memberDisplayNames(localUsers.result.rows) : null;
  const joinOrCreate = useJoinOrCreate(shell);
  const unavailable = useNotifyUnavailable();

  const orgAgents = snapshot.orgAgentDirectory;
  const views = useMemo(() => {
    if (agentStatus === 'loading') return [];
    const local = directory.rows.map(directoryRowToView);
    return orgAgents === undefined ? local : mergeOrganizationAgents(local, orgAgents);
  }, [agentStatus, directory.rows, orgAgents]);

  const waiting = useWaitingAgents(sources.agents, directory.rows);

  function message(row: ContactRow, targetUri: string | undefined) {
    if (row.kind === 'person') {
      openMemberChat(targetUri);
      return;
    }
    if (!targetUri) return;
    const openChat = () => shell.navigate({ page: 'chat', targetUri });
    if (!views.some((view) => view.remote && (view.agentId ?? view.id) === row.id)) {
      openChat();
      return;
    }
    agentTargets.refresh((targets) => {
      if (targets?.get(row.id) === targetUri) openChat();
      else unavailable('向此 Agent 发消息');
    });
  }

  const model = contactsModel({
    agents: {
      status: agentStatus,
      error: agentStatus === 'error' ? '请重新读取本机 Agent。' : null,
      views,
      targets: agentTargets.targets,
      waiting,
    },
    org: {
      status: snapshot.status,
      readError: snapshot.readError,
      orgs: snapshot.orgs,
      viewedId: viewed.viewedId,
      detail: viewed.viewedId === null ? undefined : snapshot.details[viewed.viewedId],
      detailError: viewed.detailError,
    },
    names,
  });
  const avatars = useAvatars(sources.avatarPorts, [
    ...model.agents.rows.map((row) => row.avatarKey),
    ...model.members.rows.map((row) => row.avatarKey),
  ]);

  return {
    model,
    avatars,
    onOpen: (subject) => shell.openPanel(subject),
    ...(access.chat ? { onMessage: message } : {}),
    ...(access.agentCreate ? { onCreateAgent: () => shell.navigate({ page: 'agent-create' }) } : {}),
    ...(access.agentEdit ? {
      onChooseModel: (agentId: string) => shell.navigate({ page: 'agent-edit', agentId, tab: 'members', chooseModel: true }),
    } : {}),
    ...(joinOrCreate ? { onJoinOrCreate: joinOrCreate } : {}),
    onRetryAgents: directory.reload,
    retryingAgents: directory.retrying === true,
    orgDirectoryPartial: agentStatus !== 'loading'
      && Object.values(snapshot.orgAgentDirectoryStatus ?? {}).some((status) => status !== 'ok'),
    onRetryMembers: viewed.retry,
    memberRetryState: viewed.retryState,
    memberIssue: viewed.viewedId ? snapshot.details[viewed.viewedId]?.identityIssue : undefined,
    localUsers: localUsers.result,
    onReloadUsers: localUsers.reload,
    addLocalUser: sources.users?.add,
  };
}
