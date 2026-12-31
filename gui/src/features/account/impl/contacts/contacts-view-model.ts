/**
 * Decision record (GUI rework P3 layer D, 2026-12-09; P3-plan §1.5, §2.3, §3):
 * - Contacts is a directory with two groups, Agent and 成员. Each group has its own status, so one source failing
 *   never hides or empties the other. With no Agent source the Agent group is not drawn; with no organisation
 *   source the member group is not drawn.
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
import type { OrgDetail, OrgDomainSnapshot } from '../../../org';
import { agentStatusLabel, type ManagedAgentView } from '../../../../state/agent-selectors';
import type { ObjectPanelSubject } from '../../../../state/routes';
import { agentAddress, contactOrg, memberAddresses, verifiedSelf, type AgentTargets } from './contact-targets';

export type ContactsGroupStatus = 'loading' | 'ready' | 'error' | 'no-org' | 'unavailable';

export interface ContactRow {
  readonly id: string;
  readonly kind: 'agent' | 'person';
  readonly name: string;
  readonly account: string;
  readonly subtitle: string;
  readonly avatarKey: AvatarKey;
  readonly panel: ObjectPanelSubject;
  readonly remote?: { readonly orgId: string; readonly orgName: string; readonly device: string; readonly role: string };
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
  readonly targets: AgentTargets;
  readonly waiting?: readonly WaitingAgent[];
}

export interface ContactsOrgInput {
  readonly owner: string | null;
  readonly snapshot: OrgDomainSnapshot;
  readonly viewedId: string | null;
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

function agentRows(input: ContactsAgentsInput, { snapshot, viewedId, owner }: ContactsOrgInput): readonly ContactRow[] {
  const org = contactOrg(snapshot, viewedId);
  const availableOrg = org && verifiedSelf(snapshot.details[org.id], owner) ? org.id : null;
  const orgName = snapshot.orgs?.find(row => row.id === viewedId)?.name;
  return input.views.map((view) => {
    const agentId = view.agentId ?? view.id;
    const account = view.ownerLabel.replace(/^user:/, '');
    const shared = viewedId && snapshot.agentOrgs?.[agentId]?.includes(viewedId);
    const waiting = view.remote || view.deleting ? undefined : input.waiting?.find((item) => item.agentId === agentId);
    const runLabel = waiting ? waiting.text : agentStatusLabel(view, RUN_LABELS[view.availability] ?? CONTACTS_UNKNOWN);
    const messageTarget = agentAddress(view, input.targets, availableOrg, owner);
    return {
      id: agentId,
      kind: 'agent',
      name: view.displayName,
      account,
      subtitle: ['Agent', view.remote || shared ? account && `@${account}` : null,
        view.remote || shared ? orgName : null, view.role.trim(), waiting?.needsUser ? null : runLabel]
        .filter(Boolean)
        .join(' · '),
      avatarKey: avatarKey({ kind: 'agent', agentId }),
      panel: { kind: 'agent', agentId },
      ...(view.remote ? { remote: {
        orgId: viewedId!,
        orgName: orgName ?? CONTACTS_UNKNOWN,
        device: view.host || CONTACTS_UNKNOWN,
        role: view.role.trim(),
      } } : {}),
      messageTarget: !view.remote && (input.status !== 'ready' || snapshot.status === 'loading') ? undefined : messageTarget,
      ...(waiting?.needsUser ? { waiting } : {}),
    };
  });
}

function agentsGroup(input: ContactsAgentsInput, org: ContactsOrgInput): ContactsGroup {
  switch (input.status) {
    case 'unwired':
      return { status: 'unavailable', error: null, rows: [] };
    case 'loading':
      return { status: 'loading', error: null, rows: [] };
    case 'error':
      return { status: 'error', error: input.error ?? CONTACTS_UNKNOWN, rows: agentRows(input, org) };
    case 'ready':
      return { status: 'ready', error: null, rows: agentRows(input, org) };
  }
}

function presence(detail: OrgDetail, machineIds: readonly string[]): string | null {
  if (detail.machines === null) return null;
  const mine = detail.machines.filter((machine) => machineIds.includes(machine.id));
  if (mine.length === 0) return null;
  return mine.some((machine) => machine.status === 'online') ? '在线' : '离线';
}

function memberRows(detail: OrgDetail, names: ReadonlyMap<string, string> | null, orgName: string, self: string | null): readonly ContactRow[] {
  const targets = self ? memberAddresses(detail, self) : null;
  return (detail.people ?? []).map((person) => {
    const owner = person.account;
    const account = readableName(owner);
    const parts = ['成员', account ? `@${account}` : unnamedPerson(person.id), orgName,
      person.role === 'owner' ? '所有者' : null, presence(detail, person.machineIds), person.isMe ? '我' : null];
    return {
      id: person.id,
      account: owner,
      kind: 'person',
      name: names?.get(owner) ?? readableName(person.displayName) ?? unnamedPerson(person.id),
      subtitle: parts.filter((part): part is string => part !== null).join(' · '),
      avatarKey: avatarKey({ kind: 'user', owner }),
      panel: { kind: 'person', userId: owner },
      messageTarget: person.isMe ? null : targets?.get(person.id),
    };
  });
}

function membersGroup(input: ContactsOrgInput, names: ReadonlyMap<string, string> | null): ContactsModel['members'] {
  const { snapshot, viewedId } = input;
  const orgName = snapshot.orgs?.find(org => org.id === viewedId)?.name ?? null;
  const group = (status: ContactsGroupStatus, error: string | null = null, rows: readonly ContactRow[] = []) => ({
    status,
    error,
    rows,
    orgName,
  });
  if (snapshot.status === 'unwired') return group('unavailable');
  if (snapshot.status === 'error') return group('error', snapshot.readError ?? CONTACTS_UNKNOWN);
  if (snapshot.orgs === null) return group('loading');
  if (viewedId === null || orgName === null) return group('no-org');
  if (input.detailError !== null) return group('error', input.detailError);
  const detail = snapshot.details[viewedId];
  if (!detail) return group('loading');
  if (detail.identityIssue || detail.people === null) return group('error', detail.identityIssue ?? CONTACTS_UNKNOWN);
  if (snapshot.status === 'ready' && !contactOrg(snapshot, viewedId)) return group('error', '当前组织的成员资格尚未确认。');
  return group('ready', null, memberRows(detail, names, orgName, contactOrg(snapshot, viewedId) ? input.owner : null));
}

export function contactsModel(input: ContactsModelInput): ContactsModel {
  return { agents: agentsGroup(input.agents, input.org), members: membersGroup(input.org, input.names) };
}

export function searchContacts<T extends ContactsGroup>(group: T, query: string): T {
  const text = query.trim().toLowerCase();
  if (!text) return group;
  const account = text.replace(/^@|^user:/, '');
  return {
    ...group,
    rows: group.rows.filter(row => row.name.toLowerCase().includes(text)
      || (account && row.account.toLowerCase().includes(account))),
  };
}
