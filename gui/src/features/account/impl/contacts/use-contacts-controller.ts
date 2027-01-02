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
import { agentDirectoryOf, useAgentDirectory, useWaitingAgents, mergeOrganizationAgents, type AgentsApi } from '../../../agents';
import { useAvatars, type AvatarKey, type AvatarPorts, type ResolvedAvatar } from '../../../avatar';
import { resolveViewedOrgId, useJoinOrCreate, useMemberChat, useOrgDomain, useViewedOrgDetail, type OrgEntryShell } from '../../../org';
import type { GuiRoute, ObjectPanelSubject } from '../../../../state/routes';
import { memberDisplayNames, type AddLocalUser, type ContactUsersPort, type LocalUser } from './contact-users';
import { contactsModel, type ContactRow, type ContactsModel } from './contacts-view-model';
import {
  agentAddress, contactOrg, currentLocalAgent, localAgentViews, memberAddresses, uniqueAgentTargets, verifiedSelf,
  type AgentTarget, type AgentTargets,
} from './contact-targets';

export interface ContactsShell extends OrgEntryShell {
  readonly navigate: (route: GuiRoute) => void;
  readonly openPanel: (subject: ObjectPanelSubject | null) => void;
}

export type ChatTargetsRead = (kind: 'agent') => Promise<readonly AgentTarget[]>;

export interface ContactsAccess {
  readonly chat: boolean;
  readonly owner: string | null;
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
  readonly onRetryDirectory: () => void;
  readonly onRetryMembers: () => void;
  readonly memberRetryState: ReturnType<typeof useViewedOrgDetail>['retryState'];
  readonly memberIssue?: string;
  readonly localUsers: LocalUsersRead;
  readonly onReloadUsers: () => void;
  readonly addLocalUser?: AddLocalUser;
}

type OnTargetsRead = (targets: AgentTargets) => void;

function useAgentTargets(read: ChatTargetsRead | undefined, viewedId: string | null, owner: string | null) {
  const [targets, setTargets] = useState<AgentTargets>(null);
  const [failed, setFailed] = useState(false);
  const refresh = useRef<((onRead?: OnTargetsRead) => void) | null>(null);

  useLayoutEffect(() => {
    setTargets(null);
    setFailed(false);
    if (!read) return;
    let active = true;
    let revision = 0;
    const load = async (onRead?: OnTargetsRead) => {
      const current = ++revision;
      let targets: AgentTargets;
      try {
        targets = uniqueAgentTargets(await read('agent'));
      } catch {
        targets = null;
      }
      if (!active || current !== revision) return;
      setFailed(!targets);
      setTargets(targets);
      onRead?.(targets);
    };
    refresh.current = (onRead) => { void load(onRead); };
    void load();
    return () => {
      active = false;
      refresh.current = null;
    };
  }, [read, viewedId, owner]);

  return { targets, failed, refresh: (onRead?: OnTargetsRead) => refresh.current?.(onRead) };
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
  const { snapshot, currentSnapshot, gateway } = useOrgDomain();
  const viewed = useViewedOrgDetail(shell, undefined, 'contacts');
  const { viewedId } = viewed;
  const openMemberChat = useMemberChat(shell, viewed, access.chat);
  const agentTargets = useAgentTargets(access.chat ? sources.chatTargets : undefined, viewedId, access.owner);
  const localUsers = useLocalUsers(sources.users);
  const names = localUsers.result.status === 'ready' ? memberDisplayNames(localUsers.result.rows) : null;
  const joinOrCreate = useJoinOrCreate(shell);
  const unavailable = useNotifyUnavailable();

  const memberIssue = viewedId ? snapshot.details[viewedId]?.identityIssue : undefined;
  const blocked = !!memberIssue || !!viewed.detailError || snapshot.status === 'error'
    || (viewedId !== null && snapshot.status === 'ready' && !contactOrg(snapshot, viewedId));
  const orgAgents = !blocked && viewedId ? snapshot.orgAgentDirectory?.[viewedId] : undefined;
  const directoryStatus = viewedId ? snapshot.orgAgentDirectoryStatus?.[viewedId] : undefined;
  const views = useMemo(() => {
    if (agentStatus === 'loading') return [];
    const local = localAgentViews(directory.rows).filter(row => {
      const orgs = row.agentId && snapshot.agentOrgs?.[row.agentId];
      return !orgs?.length || (!blocked && viewedId && orgs.includes(viewedId));
    });
    return !viewedId || !orgAgents ? local : mergeOrganizationAgents(local, { [viewedId]: orgAgents });
  }, [agentStatus, directory.rows, snapshot.agentOrgs, orgAgents, viewedId, blocked]);

  const revision = useRef(0);
  useLayoutEffect(() => () => { revision.current++; },
    [gateway, viewedId, shell.currentOrgId, sources.agents, sources.chatTargets, access.chat, access.owner]);

  const waiting = useWaitingAgents(sources.agents, directory.rows);

  function message(row: ContactRow, targetUri: string | undefined) {
    if (!access.chat || !targetUri || targetUri !== row.messageTarget) return;
    const attempt = ++revision.current;
    const readToken = viewed.readToken;
    const org = contactOrg(snapshot, viewedId);
    const detail = viewedId ? snapshot.details[viewedId] : undefined;
    const account = verifiedSelf(detail, access.owner);
    const sameOrg = () => {
      if (!org || !account) return false;
      const fresh = currentSnapshot();
      const current = contactOrg(fresh, resolveViewedOrgId(shell.currentOrgId, fresh));
      const member = verifiedSelf(fresh.details[org.id], access.owner);
      return current?.id === org.id && current.spaceId === org.spaceId
        && member?.deviceId === account.deviceId && member.chatTargetId === account.chatTargetId;
    };
    if (row.kind === 'person') {
      if (!org || !detail) return;
      void gateway.refresh(org.id, { requireApplied: true }).then(result => {
        if (attempt !== revision.current) return;
        const next = currentSnapshot().details[org.id];
        if (result.kind === 'ok' && sameOrg() && next && next !== detail && memberAddresses(next, access.owner).get(row.id) === targetUri) {
          openMemberChat(targetUri, readToken);
        } else unavailable('成员私聊');
      }, () => { if (attempt === revision.current) unavailable('成员私聊'); });
      return;
    }
    const selected = views.find(agent => (agent.agentId ?? agent.id) === row.id);
    if (!selected) return;
    const finish = (confirmed: boolean) => {
      if (attempt !== revision.current) return;
      if (!viewed.isCurrentRead(readToken)) return;
      if (viewedId && gateway.isDetailReadPending?.(viewedId)) return;
      if (confirmed) shell.navigate({ page: 'chat', targetUri });
      else unavailable('向此 Agent 发消息');
    };
    const matches = (targets: AgentTargets, orgId: string | null) => {
      const view = selected.remote ? selected : currentLocalAgent(sources.agents, selected);
      return !!view && agentAddress(view, targets, orgId, access.owner) === targetUri;
    };
    const recheck = async (targets: AgentTargets) => {
      if (!selected.remote) await agentDirectoryOf(sources.agents)?.refresh();
      if (attempt !== revision.current) return;
      if (!matches(targets, sameOrg() ? viewedId : null)) return finish(false);
      const shared = selected.remote || snapshot.agentOrgs?.[row.id]?.length || targets?.get(row.id)?.orgs?.length;
      if (!shared) return finish(true);
      if (!org || !sameOrg() || (await gateway.refresh(org.id, { requireApplied: true })).kind !== 'ok' || !sameOrg()) return finish(false);
      if (attempt !== revision.current) return;
      const fresh = currentSnapshot();
      const records = fresh.orgAgentDirectory?.[org.id]?.filter(agent => agent.id === row.id);
      if (fresh.details[org.id] === detail || records?.length !== 1 || records[0].chatTargetId !== targetUri
        || records[0].runState === 'stopped') return finish(false);
      agentTargets.refresh(latest => finish(sameOrg() && currentSnapshot().details[org.id] === fresh.details[org.id]
        && latest?.get(row.id)?.orgs?.includes(org.id) === true && matches(latest, org.id)));
    };
    agentTargets.refresh((targets) => {
      if (attempt === revision.current) void recheck(targets).catch(() => finish(false));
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
      owner: access.owner,
      snapshot,
      viewedId,
      detailError: viewed.detailError,
    },
    names,
  });
  const avatars = useAvatars(sources.avatarPorts, [
    ...model.agents.rows.map((row) => row.avatarKey),
    ...model.members.rows.map((row) => row.avatarKey),
  ]);
  const openedMember = useRef<{ orgId: string; account: string } | null>(null);
  useLayoutEffect(() => {
    const selected = openedMember.current;
    if (!selected || (selected.orgId === viewedId && model.members.rows.some(row => row.account === selected.account))) return;
    openedMember.current = null;
    shell.openPanel(null);
  }, [model.members.rows, shell, viewedId]);

  return {
    model,
    avatars,
    onOpen: (subject) => {
      openedMember.current = subject.kind === 'person' && viewedId ? { orgId: viewedId, account: subject.userId } : null;
      shell.openPanel(subject);
    },
    ...(access.chat ? { onMessage: message } : {}),
    ...(access.agentCreate ? { onCreateAgent: () => shell.navigate({ page: 'agent-create' }) } : {}),
    ...(access.agentEdit ? {
      onChooseModel: (agentId: string) => shell.navigate({ page: 'agent-edit', agentId, tab: 'members', chooseModel: true }),
    } : {}),
    ...(joinOrCreate ? { onJoinOrCreate: joinOrCreate } : {}),
    onRetryAgents: directory.reload,
    retryingAgents: directory.retrying === true,
    orgDirectoryPartial: agentStatus !== 'loading' && (blocked || agentTargets.failed
      || (directoryStatus !== undefined && directoryStatus !== 'ok')),
    onRetryDirectory: () => {
      agentTargets.refresh();
      if (viewedId) void gateway.refresh(viewedId);
    },
    onRetryMembers: viewed.retry,
    memberRetryState: viewed.retryState,
    memberIssue,
    localUsers: localUsers.result,
    onReloadUsers: localUsers.reload,
    addLocalUser: sources.users?.add,
  };
}
