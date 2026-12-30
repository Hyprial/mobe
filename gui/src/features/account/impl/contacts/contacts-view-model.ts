/**
 * Decision record (GUI rework P3 layer D, 2026-12-09; P3-plan §1.5, §2.3, §3):
 * - Contacts is a directory with two groups, Agent and 成员. Each group has its own status, so one source failing
 *   never hides or empties the other. With no Agent source the Agent group is not drawn; with no organisation
 *   source the member group is not drawn.
 * - Agents are the local `agent.list` rows merged with every organisation's Agent directory (the agents
 *   feature's `mergeOrganizationAgents`). The subtitle is 「Agent · <role> · 运行中 / 已停用 / 状态未确认」; an empty
 *   role is left out. An Agent being deleted shows 正在删除 instead of its run label. While the program waits for the
 *   user, the notice under the row says so in full and the run label is left out; a starting one reads 正在启动 (#2907).
 * - Members are the viewed organisation's people (the same organisation the pill shows). A member's name is the
 *   `identity.users.list` display name for its owner when there is one, else the owner segment unless that is an account id. A detail whose
 *   member list could not be settled is 状态未确认, not an empty list.
 * - A row opens the object panel: an Agent by its `a.<id>`, a person by owner. 发消息 needs a chat target; the
 *   user's own row has none. An Agent without one says so, and says the address is unconfirmed while the targets
 *   are not read (#3025). Avatar keys are built with `avatarKey`, never by hand.
 */
import { readableName, unnamedPerson } from '../../../../lib/user-address';
import { avatarKey, type AvatarKey } from '../../../avatar';
import type { WaitingAgent } from '../../../agents';
import type { OrgDetail, OrgSummary } from '../../../org';
import { agentStatusLabel, type ManagedAgentView } from '../../../../state/agent-selectors';
import type { ObjectPanelSubject } from '../../../../state/routes';

export type ContactsGroupStatus = 'loading' | 'ready' | 'error' | 'no-org' | 'unavailable';

export interface ContactRow {
  readonly id: string;
  readonly kind: 'agent' | 'person';
  readonly name: string;
  readonly subtitle: string;
  readonly avatarKey: AvatarKey;
  readonly panel: ObjectPanelSubject;
  readonly remote?: { readonly owner: string; readonly device: string };
  /** null: there is no address to write to; undefined: the address is not confirmed. */
  readonly messageTarget: string | null | undefined;
  readonly waiting?: WaitingAgent;
}

export interface ContactsGroup {
  readonly status: ContactsGroupStatus;
  readonly error: string | null;
  readonly rows: readonly ContactRow[];
}

export interface ContactsModel {
  readonly agents: ContactsGroup;
  readonly members: ContactsGroup & { readonly orgName: string | null };
}

export interface ContactsAgentsInput {
  readonly status: 'unwired' | 'loading' | 'ready' | 'error';
  readonly error: string | null;
  readonly views: readonly ManagedAgentView[];
  /** `a.<id>` → deliverable chat target; null when the targets have not been read. */
  readonly targets: ReadonlyMap<string, string> | null;
  readonly waiting?: readonly WaitingAgent[];
}

export interface ContactsOrgInput {
  readonly status: 'unwired' | 'loading' | 'ready' | 'error';
  readonly readError: string | null;
  readonly orgs: readonly OrgSummary[] | null;
  readonly viewedId: string | null;
  readonly detail: OrgDetail | undefined;
  readonly detailError: string | null;
}

export interface ContactsModelInput {
  readonly agents: ContactsAgentsInput;
  readonly org: ContactsOrgInput;
  /** Owner → display name; null when the names could not be read. */
  readonly names: ReadonlyMap<string, string> | null;
}

export const CONTACTS_UNKNOWN = '状态未确认';

const RUN_LABELS: Record<ManagedAgentView['availability'], string> = {
  available: '运行中',
  'needs-connection': '已停用',
  disabled: '已停用',
  unknown: CONTACTS_UNKNOWN,
};

function agentRows(input: ContactsAgentsInput): readonly ContactRow[] {
  return input.views.map((view) => {
    const agentId = view.agentId ?? view.id;
    const waiting = view.remote || view.deleting ? undefined : input.waiting?.find((item) => item.agentId === agentId);
    const runLabel = waiting ? waiting.text : agentStatusLabel(view, RUN_LABELS[view.availability] ?? CONTACTS_UNKNOWN);
    return {
      id: agentId,
      kind: 'agent',
      name: view.displayName,
      subtitle: ['Agent', view.role.trim() || null, waiting?.needsUser ? null : runLabel]
        .filter((part): part is string => part !== null)
        .join(' · '),
      avatarKey: avatarKey({ kind: 'agent', agentId }),
      panel: { kind: 'agent', agentId },
      ...(view.remote ? { remote: {
        owner: view.ownerLabel.replace(/^user:/, '') || CONTACTS_UNKNOWN,
        device: view.host || CONTACTS_UNKNOWN,
      } } : {}),
      messageTarget: input.targets ? input.targets.get(agentId) ?? null : undefined,
      ...(waiting?.needsUser ? { waiting } : {}),
    };
  });
}

function agentsGroup(input: ContactsAgentsInput): ContactsGroup {
  switch (input.status) {
    case 'unwired':
      return { status: 'unavailable', error: null, rows: [] };
    case 'loading':
      return { status: 'loading', error: null, rows: [] };
    case 'error':
      return { status: 'error', error: input.error ?? CONTACTS_UNKNOWN, rows: agentRows(input) };
    case 'ready':
      return { status: 'ready', error: null, rows: agentRows(input) };
  }
}

function presence(detail: OrgDetail, machineIds: readonly string[]): string | null {
  if (detail.machines === null) return null;
  const mine = detail.machines.filter((machine) => machineIds.includes(machine.id));
  if (mine.length === 0) return null;
  return mine.some((machine) => machine.status === 'online') ? '在线' : '离线';
}

function memberRows(detail: OrgDetail, names: ReadonlyMap<string, string> | null): readonly ContactRow[] {
  return (detail.people ?? []).map((person) => {
    const owner = person.account;
    const parts = ['成员', person.role === 'owner' ? '所有者' : null, presence(detail, person.machineIds), person.isMe ? '我' : null];
    return {
      id: person.id,
      kind: 'person',
      name: names?.get(owner) ?? readableName(person.displayName) ?? unnamedPerson(person.id),
      subtitle: parts.filter((part): part is string => part !== null).join(' · '),
      avatarKey: avatarKey({ kind: 'user', owner }),
      panel: { kind: 'person', userId: owner },
      messageTarget: person.isMe ? null : person.chatTargetId,
    };
  });
}

function membersGroup(input: ContactsOrgInput, names: ReadonlyMap<string, string> | null): ContactsModel['members'] {
  const orgName = input.orgs?.find((org) => org.id === input.viewedId)?.name ?? null;
  const group = (status: ContactsGroupStatus, error: string | null = null, rows: readonly ContactRow[] = []) => ({
    status,
    error,
    rows,
    orgName,
  });
  if (input.status === 'unwired') return group('unavailable');
  if (orgName === null && input.status === 'error') return group('error', input.readError ?? CONTACTS_UNKNOWN);
  if (input.orgs === null) return group('loading');
  if (input.orgs.length === 0 || input.viewedId === null) return group('no-org');
  if (input.detailError !== null) return group('error', input.detailError);
  if (input.detail === undefined) return group('loading');
  if (input.detail.people === null) return group('error', input.detail.identityIssue ?? CONTACTS_UNKNOWN);
  return group('ready', null, memberRows(input.detail, names));
}

export function contactsModel(input: ContactsModelInput): ContactsModel {
  return { agents: agentsGroup(input.agents), members: membersGroup(input.org, input.names) };
}
