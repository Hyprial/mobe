/**
 * Decision record (GUI rework P3 layer D, 2026-12-09; P3-plan §1.5, §2.3):
 * - The controller reads three sources on its own: the Agent directory (`useAgentDirectory`, through the API the
 *   route hands over), the organisation domain the shell provides, and display names through the route's users
 *   port. The feature never imports `app/`; the route passes the shell, the APIs and which pages exist.
 * - Chat targets for local Agents come from `targets {kind:'agent'}` (deliverable, canonical `agent:` URIs only);
 *   organisation Agents carry their own. Targets are read only while the chat page exists.
 * - The members group follows the organisation the shell is viewing (`useViewedOrgDetail`, shared with the
 *   organisation pages), so contacts and the pill never disagree.
 * - Contacts makes no Agent write: 创建 Agent only navigates to the create page when that page exists.
 * - Avatars come from the shared loader through the route's ports; nothing here calls `avatar.*`.
 * - Sequencing (2026-12-09): the contacts route keeps the old page until the P2 Agent pages and panel are in the
 *   integration branch, because Agent management still lives there. Until then this screen is exported and tested
 *   on its own; the route switch, with the old page and its tests, comes in a later layer or a small follow-up PR.
 */
import { useEffect, useMemo, useState } from 'react';
import { useAgentDirectory, directoryRowToView, mergeOrganizationAgents, type AgentsApi } from '../../../agents';
import { useAvatars, type AvatarKey, type AvatarPorts, type ResolvedAvatar } from '../../../avatar';
import { isCanonicalAgentUri } from '../../../chat-channels';
import { useJoinOrCreate, useOrgDomain, useViewedOrgDetail, type OrgEntryShell } from '../../../org';
import type { GuiRoute, ObjectPanelSubject } from '../../../../state/routes';
import type { ContactUsersPort } from './contact-users';
import { contactsModel, type ContactsModel } from './contacts-view-model';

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
  readonly onMessage?: (targetUri: string) => void;
  readonly onCreateAgent?: () => void;
  readonly onJoinOrCreate?: () => void;
  readonly onRetryAgents: () => void;
  readonly onRetryMembers: () => void;
}

function useLocalAgentTargets(read: ChatTargetsRead | undefined): ReadonlyMap<string, string> {
  const [targets, setTargets] = useState<ReadonlyMap<string, string>>(new Map());
  useEffect(() => {
    if (!read) {
      setTargets(new Map());
      return;
    }
    let active = true;
    read('agent')
      .then((rows) => {
        if (!active) return;
        const next = new Map<string, string>();
        for (const row of rows) {
          if (!row.deliverable || !isCanonicalAgentUri(row.targetUri)) continue;
          next.set(row.agentId ?? row.targetUri.split(':').at(-1)!, row.targetUri);
        }
        setTargets(next);
      })
      .catch(() => {
        if (active) setTargets(new Map());
      });
    return () => {
      active = false;
    };
  }, [read]);
  return targets;
}

function useDisplayNames(port: ContactUsersPort | undefined): ReadonlyMap<string, string> | null {
  const [names, setNames] = useState<ReadonlyMap<string, string> | null>(null);
  useEffect(() => {
    setNames(null);
    if (!port) return;
    let active = true;
    port.displayNames()
      .then((value) => {
        if (active) setNames(value);
      })
      .catch(() => {
        if (active) setNames(null);
      });
    return () => {
      active = false;
    };
  }, [port]);
  return names;
}

export function useContactsController(
  shell: ContactsShell,
  sources: ContactsSources,
  access: ContactsAccess,
): ContactsController {
  const directory = useAgentDirectory(sources.agents?.list ? sources.agents : undefined);
  const { snapshot } = useOrgDomain();
  const viewed = useViewedOrgDetail(shell, undefined);
  const localTargets = useLocalAgentTargets(access.chat ? sources.chatTargets : undefined);
  const names = useDisplayNames(sources.users);
  const joinOrCreate = useJoinOrCreate(shell);

  const orgAgents = snapshot.orgAgentDirectory;
  const views = useMemo(() => {
    const local = directory.rows.map(directoryRowToView);
    return orgAgents === undefined ? local : mergeOrganizationAgents(local, orgAgents);
  }, [directory.rows, orgAgents]);
  const targets = useMemo(() => {
    const merged = new Map(localTargets);
    for (const records of Object.values(orgAgents ?? {})) {
      for (const record of records ?? []) {
        if (record.chatTargetId && !merged.has(record.id)) merged.set(record.id, record.chatTargetId);
      }
    }
    return merged;
  }, [localTargets, orgAgents]);

  const model = contactsModel({
    agents: { status: directory.status, error: directory.error ?? null, views, targets },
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
    ...(access.chat ? { onMessage: (targetUri: string) => shell.navigate({ page: 'chat', targetUri }) } : {}),
    ...(access.agentCreate ? { onCreateAgent: () => shell.navigate({ page: 'agent-create' }) } : {}),
    ...(joinOrCreate ? { onJoinOrCreate: joinOrCreate } : {}),
    onRetryAgents: directory.reload,
    onRetryMembers: viewed.retry,
  };
}
